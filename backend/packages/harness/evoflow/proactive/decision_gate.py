"""DecisionGate - routes risky initiatives through human approval.

Approval channels:
1. **Feishu** - interactive message card with [同意] [拒绝] buttons
2. **Desktop** - Tauri window notification with authorize/reject actions

Flow:
  Initiative.needs_approval() → create Approval (pending) → push to channels
  → wait for callback (POST /api/proactive/approval/{id})
  → on approve: engine.execute_initiative()
  → on reject: update initiative status = rejected
  → on timeout: escalate or auto-reject
"""

from __future__ import annotations

import asyncio
import logging

from evoflow.proactive.models import (
    Approval,
    ApprovalStatus,
    Initiative,
    InitiativeStatus,
    ProactiveRole,
)
from evoflow.proactive.repositories import ProactiveRepository
from evoflow.timeutil import utc_now_iso_z

logger = logging.getLogger(__name__)

# Escalation thresholds (minutes)
_ESCALATION_LEVEL1_MINUTES = 30  # After 30min, escalate notification
_ESCALATION_LEVEL2_MINUTES = 120  # After 2h, auto-reject


def _parse_iso_datetime(value: str | None):
    """Parse ISO timestamps used on approvals (``+08:00`` / ``Z`` / naive→UTC)."""
    from datetime import UTC, datetime

    s = str(value or "").strip()
    if not s:
        return None
    try:
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return dt.astimezone(UTC)
    except ValueError:
        return None


class DecisionGate:
    """Manages the human-decision approval flow for initiatives."""

    # Default timeout by action_type (minutes), when role config has no override.
    # These are far more generous than the old flat 30min to avoid the 94%
    # timeout rate that made the approval channel useless.
    _DEFAULT_TIMEOUT_BY_TYPE: dict[str, int] = {
        "analysis": 120,  # 2h  - reports can wait
        "report": 120,  # 2h
        "code_change": 1440,  # 24h - needs careful review
        "optimization": 1440,  # 24h - needs impact assessment
        "alert": 60,  # 1h  - alerts need faster response
        "task_delegation": 240,  # 4h  - coordination needed
    }

    @staticmethod
    def _parse_iso(value: str | None):
        return _parse_iso_datetime(value)

    def __init__(self) -> None:
        self._pending_timeout_task: asyncio.Task | None = None

    def _resolve_timeout_minutes(self, role: ProactiveRole | None, initiative: Initiative | None) -> int:
        """Resolve the effective approval timeout for this initiative.

        Priority:
          1. role.config.approval_timeout_by_type[action_type]
          2. built-in default by action_type (generous; avoids 30min death spiral)
          3. role.config.approval_timeout_minutes (legacy flat)
          4. 120
        """
        action = initiative.action_type.value if initiative else "analysis"
        # 1. Role-level per-type override
        if role and role.config.approval_timeout_by_type:
            custom = role.config.approval_timeout_by_type.get(action)
            if custom and int(custom) > 0:
                return int(custom)
        # 2. Built-in default by type (preferred over legacy flat 30min)
        builtin = self._DEFAULT_TIMEOUT_BY_TYPE.get(action)
        if builtin and int(builtin) > 0:
            return int(builtin)
        # 3. Role-level flat override
        if role and role.config.approval_timeout_minutes > 0:
            return int(role.config.approval_timeout_minutes)
        return 120

    # ── Create approval ────────────────────────────────────────

    async def request_approval(
        self,
        role: ProactiveRole,
        initiative: Initiative,
    ) -> Approval:
        """Create a pending approval and push to configured channels.

        Called by the engine when an initiative needs human decision.
        """
        approval_id = ProactiveRepository.new_approval_id()
        channels = role.config.approval_channels or ["desktop"]
        channel_str = "both" if len(channels) > 1 else (channels[0] if channels else "desktop")

        approval = Approval(
            id=approval_id,
            initiative_id=initiative.id,
            task_id="",
            role_agent_code=role.agent_code,
            channel=channel_str,
            status=ApprovalStatus.PENDING,
            created_at=utc_now_iso_z(),
            updated_at=utc_now_iso_z(),
        )
        ProactiveRepository.save_approval(approval)

        # Update initiative to link approval + set effective timeout
        initiative.approval_id = approval_id
        initiative.status = InitiativeStatus.PENDING_APPROVAL
        initiative.approval_timeout_minutes = self._resolve_timeout_minutes(role, initiative)
        ProactiveRepository.save_initiative(initiative)

        # Push to channels
        await self._push_to_channels(role, initiative, approval)

        logger.info(
            "proactive.approval.requested initiative=%s role=%s channel=%s timeout=%dm",
            initiative.id,
            role.agent_code,
            channel_str,
            initiative.approval_timeout_minutes,
        )
        return approval

    async def request_approval_for_task(
        self,
        role: ProactiveRole,
        task: dict,
    ) -> Approval:
        """Create a pending approval hanging off a work-item Task."""
        from evoflow.proactive.work_items import (
            task_action_type,
            task_risk_level,
            task_to_bridge_initiative,
        )

        tid = str(task.get("id") or task.get("task_id") or "").strip()
        if not tid:
            raise ValueError("task id required for approval")

        existing = ProactiveRepository.get_approval_by_task(tid)
        if existing and existing.status == ApprovalStatus.PENDING:
            return existing

        approval_id = ProactiveRepository.new_approval_id()
        channels = role.config.approval_channels or ["desktop"]
        channel_str = "both" if len(channels) > 1 else (channels[0] if channels else "desktop")

        # Persist a bridge initiative so FK(initiative_id) and channel cards work.
        # Id is stable ``task:<tid>`` (see task_to_bridge_initiative).
        synthetic = task_to_bridge_initiative(task)
        if not str(synthetic.role_agent_code or "").strip():
            synthetic.role_agent_code = role.agent_code
        from evoflow.proactive.models import InitiativeStatus

        synthetic.status = InitiativeStatus.PENDING_APPROVAL
        synthetic.approval_timeout_minutes = self._resolve_timeout_minutes(role, synthetic)
        ProactiveRepository.save_initiative(synthetic)

        approval = Approval(
            id=approval_id,
            initiative_id=synthetic.id,
            task_id=tid,
            role_agent_code=role.agent_code,
            channel=channel_str,
            status=ApprovalStatus.PENDING,
            created_at=utc_now_iso_z(),
            updated_at=utc_now_iso_z(),
        )
        ProactiveRepository.save_approval(approval)

        synthetic.approval_id = approval_id
        ProactiveRepository.save_initiative(synthetic)

        await self._push_to_channels(role, synthetic, approval)

        logger.info(
            "proactive.approval.requested task=%s role=%s risk=%s type=%s timeout=%dm",
            tid,
            role.agent_code,
            task_risk_level(task).value,
            task_action_type(task).value,
            synthetic.approval_timeout_minutes,
        )
        return approval

    # ── Decision callback ──────────────────────────────────────

    async def process_decision(
        self,
        approval_id: str,
        *,
        decision: str,  # "approved" | "rejected"
        decided_by: str = "user",
        comment: str = "",
        rejection_reason: str = "",
    ) -> Initiative | None:
        """Process a human decision (from Feishu callback or desktop API)."""
        approval = ProactiveRepository.get_approval(approval_id)
        if not approval:
            logger.warning("proactive.approval not found: %s", approval_id)
            return None
        if approval.status != ApprovalStatus.PENDING:
            logger.warning(
                "proactive.approval already decided: %s status=%s",
                approval_id,
                approval.status.value,
            )
            return None

        # Update approval
        approval.status = ApprovalStatus(decision)
        approval.decided_by = decided_by
        approval.decided_at = utc_now_iso_z()
        approval.decision_comment = comment
        if decision == "rejected" and rejection_reason:
            approval.rejection_reason = rejection_reason
        elif decision == "rejected" and comment:
            approval.rejection_reason = comment
        ProactiveRepository.save_approval(approval)

        # Leave-a-trail: desktop/API inbound. Feishu card callbacks are logged in
        # FeishuChannel._process_proactive_card_decision (richer message_id/raw).
        try:
            by = str(decided_by or "").strip().lower()
            if not by.startswith("feishu"):
                from evoflow.persistence.channel_push_repositories import safe_record_push

                safe_record_push(
                    direction="inbound",
                    channel="desktop",
                    kind="approval_decision",
                    event="callback",
                    transport="api",
                    approval_id=approval.id,
                    task_id=str(approval.task_id or ""),
                    initiative_id=str(approval.initiative_id or ""),
                    role_agent_code=str(approval.role_agent_code or ""),
                    external_message_id=str(approval.feishu_message_id or ""),
                    title=str(decision),
                    content_summary=(rejection_reason or comment or f"decision={decision} by={decided_by}")[:400],
                    payload={
                        "decision": decision,
                        "decided_by": decided_by,
                        "comment": (comment or "")[:200],
                        "rejection_reason": (rejection_reason or "")[:200],
                    },
                    status="ok",
                    triggered_by="user_callback",
                )
        except Exception:
            logger.debug("proactive.approval: push_log inbound failed", exc_info=True)

        # Task-native work item
        task_id = str(approval.task_id or "").strip()
        if task_id:
            from evoflow.proactive.work_items import (
                load_work_item_task,
                set_work_item_status,
                task_to_bridge_initiative,
            )

            task = load_work_item_task(task_id)
            if not task:
                return None

            bridge_id = f"task:{task_id}"
            synthetic = ProactiveRepository.get_initiative(bridge_id)
            if synthetic is None:
                synthetic = task_to_bridge_initiative(task)
                if not str(synthetic.role_agent_code or "").strip():
                    synthetic.role_agent_code = approval.role_agent_code
            synthetic.approval_id = approval.id

            if decision == "approved":
                synthetic.status = InitiativeStatus.APPROVED
                synthetic.approved_by = decided_by
                synthetic.approved_at = utc_now_iso_z()
                ProactiveRepository.save_initiative(synthetic)
                cur = str(task.get("status") or "").strip().lower()
                # Handoff gate: parent already completed — approve → wake downstream.
                if cur in {"completed", "reviewed", "awaiting_close"}:
                    try:
                        from evoflow.admin.tasks import (
                            dispatch_handlers_after_approval,
                            task_has_pending_handoff_approval,
                        )

                        if task_has_pending_handoff_approval(task) or task.get("handlers_pending_approval"):
                            # Run create+wake off the event-loop thread so a
                            # legacy HTTP wake cannot deadlock Gateway.
                            import asyncio

                            await asyncio.to_thread(dispatch_handlers_after_approval, task_id)
                    except Exception:
                        logger.exception(
                            "proactive.approval: handoff dispatch failed task=%s",
                            task_id,
                        )
                elif cur in {"waiting_user", "pending", "proposed", ""}:
                    # Legacy start-of-work approval: release to pending (do not clobber).
                    set_work_item_status(task_id, "pending")
                logger.info(
                    "proactive.approval.approved task=%s by=%s",
                    task_id,
                    decided_by,
                )
                return synthetic

            cur = str(task.get("status") or "").strip().lower()
            # Rejected handoff on an already-completed parent: keep completed, clear gate.
            if cur in {"completed", "reviewed", "awaiting_close"}:
                try:
                    from evoflow.collab.storage import (
                        get_project_storage,
                        patch_collab_main_task_in_project_storage,
                    )

                    patch_collab_main_task_in_project_storage(
                        get_project_storage(),
                        task_id,
                        {"handlers_pending_approval": False},
                    )
                except Exception:
                    logger.debug(
                        "proactive.approval: clear handoff flag failed task=%s",
                        task_id,
                        exc_info=True,
                    )
                synthetic.status = InitiativeStatus.REJECTED
                ProactiveRepository.save_initiative(synthetic)
                reason = (approval.rejection_reason or approval.decision_comment or comment or "").strip()
                self._record_rejection_memory(synthetic, reason)
                logger.info(
                    "proactive.approval.rejected_handoff task=%s by=%s",
                    task_id,
                    decided_by,
                )
                return None

            set_work_item_status(task_id, "cancelled", result=rejection_reason or comment or "rejected")
            synthetic.status = InitiativeStatus.REJECTED
            ProactiveRepository.save_initiative(synthetic)
            reason = (approval.rejection_reason or approval.decision_comment or comment or "").strip()
            self._record_rejection_memory(synthetic, reason)
            logger.info(
                "proactive.approval.rejected task=%s by=%s",
                task_id,
                decided_by,
            )
            return None

        # Update initiative (legacy)
        initiative = ProactiveRepository.get_initiative(approval.initiative_id)
        if not initiative:
            return None

        if decision == "approved":
            initiative.status = InitiativeStatus.APPROVED
            initiative.approved_by = decided_by
            initiative.approved_at = utc_now_iso_z()
            ProactiveRepository.save_initiative(initiative)
            logger.info(
                "proactive.approval.approved initiative=%s by=%s",
                initiative.id,
                decided_by,
            )
        else:
            initiative.status = InitiativeStatus.REJECTED
            ProactiveRepository.save_initiative(initiative)
            reason = (approval.rejection_reason or approval.decision_comment or comment or "").strip()
            self._record_rejection_memory(initiative, reason)
            logger.info(
                "proactive.approval.rejected initiative=%s by=%s",
                initiative.id,
                decided_by,
            )

        return initiative

    def _record_rejection_memory(self, initiative: Initiative, reason: str) -> None:
        """Feed rejection into role memory so the next duty round avoids repeats.

        Write **once** into ``strategies`` (policy). Do not also append the same
        note to ``observations`` — work_log already carries the rejected item,
        and dual-listing made duty briefs read the same驳回 three times.
        """
        try:
            from evoflow.proactive.repositories import ProactiveMemoryRepository

            title = str(initiative.title or "").strip() or initiative.id
            note = f"用户驳回「{title[:80]}」"
            if reason:
                note += f"：{reason[:160]}"
            note += "。勿换皮重提同题；应改方案或 initiative_updates 推进旧事项。"
            mem = ProactiveMemoryRepository.get(initiative.role_agent_code)
            key = note[:40]
            mem.strategies = [s for s in (mem.strategies or []) if key not in str(s)]
            mem.strategies.append(note)
            if len(mem.strategies) > 40:
                mem.strategies = mem.strategies[-40:]
            # Drop prior duplicate copies accidentally stored as observations.
            mem.observations = [o for o in (mem.observations or []) if key not in str(o)]
            if len(mem.observations) > 100:
                mem.observations = mem.observations[-100:]
            ProactiveMemoryRepository.save(mem)
        except Exception:
            logger.debug(
                "proactive.approval: failed to record rejection memory initiative=%s",
                initiative.id,
                exc_info=True,
            )

    # ── Timeout / escalation ────────────────────────────────────

    def _on_handoff_timeout(self, task_id: str) -> bool:
        """Release a handoff gate whose approval timed out.

        The parent task of a handoff is already terminal (``completed`` /
        ``awaiting_close``).  ``set_work_item_status(task, "cancelled")``
        cannot move it — ``completed`` has **no** outgoing transitions — so
        the old timeout path silently failed and left
        ``handlers_pending_approval=True`` forever: the parent looked done,
        the downstream was never created, and nobody was told.

        On timeout we now:
        1. clear the gate flag (so the task is not re-blocked),
        2. keep the parent's terminal status (it *did* finish its own part),
        3. stamp an explicit reason so the board shows why downstream never ran,
        4. notify the role + desktop so the timeout is visible, not silent.

        Returns True when the gate was released.
        """
        from evoflow.collab.storage import (
            get_project_storage,
            patch_collab_main_task_in_project_storage,
        )
        from evoflow.collab.task_handlers import task_handlers_of
        from evoflow.proactive.work_items import load_work_item_task

        tid = str(task_id or "").strip()
        if not tid:
            return False

        task = load_work_item_task(tid)
        if not task:
            return False

        # Only handoff gates get this treatment.
        #   - the gate flag was set (waiting for a human ack), or
        #   - the parent is terminal AND still carries undispatched handlers
        #     (the flag may have been lost across a restart).
        # A task still running (pending / executing) has neither and must not
        # be cancelled by an approval timeout.
        gate_flag = bool(task.get("handlers_pending_approval"))
        terminal = str(task.get("status") or "").strip().lower() in {
            "completed",
            "reviewed",
            "awaiting_close",
        }
        undispatched = bool(task_handlers_of(task)) and not str(
            task.get("handlers_dispatched_at") or ""
        ).strip()
        if not (gate_flag or (terminal and undispatched)):
            return False

        reason = "交接审批超时未回复，下游未派发（本岗已完成，可重新交工或手动派发）"
        try:
            patch_collab_main_task_in_project_storage(
                get_project_storage(),
                tid,
                {
                    "handlers_pending_approval": False,
                    "handoff_timeout_at": utc_now_iso_z(),
                    "handoff_timeout_reason": reason,
                },
            )
        except Exception:
            logger.warning(
                "proactive.approval: clear handoff gate failed task=%s",
                tid,
                exc_info=True,
            )
            return False

        logger.warning(
            "proactive.approval.handoff_timeout task=%s reason=%s",
            tid,
            reason,
        )
        self._notify_handoff_timeout(task, reason)
        return True

    def _notify_handoff_timeout(self, task: dict, reason: str) -> None:
        """Tell the role + desktop that the handoff expired (best-effort)."""
        tid = str(task.get("id") or task.get("task_id") or "").strip()
        name = str(task.get("name") or task.get("title") or tid).strip()
        role = None
        try:
            from evoflow.proactive.repositories import ProactiveRepository

            assignee = str(task.get("assigned_to") or "").strip()
            if assignee:
                role = ProactiveRepository.get_role(assignee)
        except Exception:
            role = None

        try:
            from evoflow.collab.ws_notify import broadcast_to_channels

            asyncio.get_running_loop().create_task(
                broadcast_to_channels(
                    ["proactive"],
                    "proactive_handoff_timeout",
                    {
                        "task_id": tid,
                        "task_name": name,
                        "role_agent_code": str(getattr(role, "agent_code", "") or ""),
                        "role_name": str(getattr(role, "role_name", "") or ""),
                        "reason": reason,
                    },
                )
            )
        except Exception:
            logger.debug(
                "proactive.approval: handoff timeout desktop notify failed task=%s",
                tid,
                exc_info=True,
            )

        # Feishu: reuse the approval channel so the user sees it where they
        # would have answered the original approval.
        try:
            from evoflow.proactive.feishu_notify import _outbound_feishu_target

            if role is not None and _outbound_feishu_target(role):
                asyncio.get_running_loop().create_task(
                    self._push_handoff_timeout_feishu(role, task, reason)
                )
        except Exception:
            logger.debug(
                "proactive.approval: handoff timeout feishu notify failed task=%s",
                tid,
                exc_info=True,
            )

    async def _push_handoff_timeout_feishu(
        self,
        role: ProactiveRole,
        task: dict,
        reason: str,
    ) -> None:
        """Push a plain markdown notice that the handoff approval expired."""
        try:
            from evoflow.proactive.feishu_notify import (
                resolve_feishu_channel,
                resolve_role_feishu_target,
            )

            target = resolve_role_feishu_target(role)
            if not target:
                return
            target_id, receive_id_type = target
            channel = resolve_feishu_channel(str(role.agent_code or "").strip())
            if channel is None or not getattr(channel, "is_running", False):
                return
            tid = str(task.get("id") or task.get("task_id") or "").strip()
            name = str(task.get("name") or task.get("title") or tid).strip()
            text = (
                f"**交接审批超时** · {role.role_name}（`{role.agent_code}`）\n\n"
                f"任务「{name}」（`{tid}`）的交接审批超时未回复，已自动放行本岗结果，"
                f"**下游未派发**。\n\n原因：{reason}\n\n"
                "如需继续推进，请重新交工或手动派发下游。"
            )
            await channel.send_proactive_markdown(
                target_id,
                text,
                receive_id_type=receive_id_type,
                account_id=str(role.agent_code or "").strip(),
                kind="handoff_timeout",
                role_agent_code=str(role.agent_code or ""),
                task_id=tid,
                title="交接审批超时",
                triggered_by="system",
            )
        except Exception:
            logger.debug(
                "proactive.approval: push handoff timeout feishu failed",
                exc_info=True,
            )

    async def check_timeouts(self) -> list[Approval]:
        """Check all pending approvals for timeout / escalation.

        Returns the list of approvals that were escalated or timed out.

        Timeout logic (post-O1 fix):
        - The effective timeout comes from ``_resolve_timeout_minutes`` which
          honours per-action-type overrides (e.g. code_change=24h).
        - Escalation (re-notify) fires at 50% of the timeout.
        - Auto-reject fires at 100% of the timeout (no longer ``timeout*4``).
        """
        from datetime import UTC, datetime

        pending = ProactiveRepository.list_pending_approvals()
        acted: list[Approval] = []

        for approval in pending:
            created = self._parse_iso(approval.created_at)
            if not created:
                continue

            now = datetime.now(UTC)
            age_minutes = (now - created).total_seconds() / 60.0

            initiative = None
            if approval.initiative_id:
                initiative = ProactiveRepository.get_initiative(approval.initiative_id)
            elif approval.task_id:
                from evoflow.proactive.work_items import (
                    load_work_item_task,
                    task_to_bridge_initiative,
                )

                task = load_work_item_task(approval.task_id)
                if task:
                    initiative = task_to_bridge_initiative(task)
            role = ProactiveRepository.get_role(approval.role_agent_code)
            # If Feishu card never landed (channel down at create time), keep retrying
            # in background to avoid blocking the tick loop.
            if role and initiative and not str(approval.feishu_message_id or "").strip():
                from evoflow.proactive.feishu_notify import _outbound_feishu_target

                if _outbound_feishu_target(role):
                    asyncio.create_task(self._retry_push_feishu_background(role, initiative, approval))
            timeout_mins = self._resolve_timeout_minutes(role, initiative)
            escalate_mins = timeout_mins * 0.5

            if age_minutes >= timeout_mins:
                approval.status = ApprovalStatus.TIMEOUT
                approval.decided_at = utc_now_iso_z()
                ProactiveRepository.save_approval(approval)

                if approval.task_id:
                    # Handoff gate: the parent task is already terminal, so it
                    # cannot be "cancelled". Release the gate explicitly instead
                    # of leaving handlers_pending_approval stuck forever.
                    released = self._on_handoff_timeout(approval.task_id)
                    if not released:
                        from evoflow.proactive.work_items import set_work_item_status

                        set_work_item_status(
                            approval.task_id,
                            "cancelled",
                            result="approval timeout",
                        )
                elif initiative and not str(initiative.id or "").startswith("task:"):
                    initiative.status = InitiativeStatus.TIMEOUT_REJECTED
                    ProactiveRepository.save_initiative(initiative)

                acted.append(approval)
                logger.warning(
                    "proactive.approval.timeout initiative=%s (auto-rejected after %dm, limit=%dm)",
                    approval.initiative_id,
                    int(age_minutes),
                    timeout_mins,
                )

            elif age_minutes >= escalate_mins and approval.escalation_level == 0:
                approval.escalation_level = 1
                ProactiveRepository.save_approval(approval)

                if initiative and role:
                    await self._push_escalation(role, initiative, approval)

                acted.append(approval)
                logger.warning(
                    "proactive.approval.escalate initiative=%s (pending %dm)",
                    approval.initiative_id,
                    int(age_minutes),
                )

        return acted

    # ── Channel push ───────────────────────────────────────────

    async def _push_to_channels(
        self,
        role: ProactiveRole,
        initiative: Initiative,
        approval: Approval,
    ) -> None:
        """Push approval request to configured channels (Feishu / desktop).

        Desktop is always notified. Feishu is attempted only when this employee
        has a real push target. Channel-name defaults are not a binding, and
        unbound roles must not record ``feishu_not_running``.
        """
        from evoflow.proactive.feishu_notify import _outbound_feishu_target

        want_feishu = _outbound_feishu_target(role) is not None

        # Push desktop and feishu concurrently so one slow channel
        # does not block the other.
        tasks: list[asyncio.Task] = []
        tasks.append(asyncio.create_task(self._push_desktop_safe(role, initiative, approval)))
        if want_feishu:
            tasks.append(asyncio.create_task(self._push_feishu_safe(role, initiative, approval)))
        if tasks:
            await asyncio.gather(*tasks)

    async def _push_feishu(
        self,
        role: ProactiveRole,
        initiative: Initiative,
        approval: Approval,
        *,
        triggered_by: str = "system",
    ) -> None:
        """Push an interactive approval card with [同意] [拒绝] buttons to Feishu.

        Employee cards go only to that role's binding. No gateway-default chat
        fallback — that path was notifying people the employee was never bound to.
        """
        from evoflow.persistence.channel_push_repositories import safe_record_push
        from evoflow.proactive.feishu_notify import (
            resolve_feishu_channel,
            resolve_role_feishu_target,
        )

        target = resolve_role_feishu_target(role)
        if not target:
            logger.debug(
                "proactive.feishu.push: skip unbound role=%s",
                getattr(role, "agent_code", ""),
            )
            return

        try:
            from evoflow.runtime.ports import get_channel_service

            service = get_channel_service()
            if service is None:
                logger.warning("proactive.feishu.push: channel service unavailable")
                safe_record_push(
                    direction="outbound",
                    channel="feishu",
                    kind="approval_card",
                    event="send_failed",
                    transport="interactive_card",
                    approval_id=approval.id,
                    task_id=str(approval.task_id or ""),
                    initiative_id=str(initiative.id or ""),
                    role_agent_code=str(role.agent_code or ""),
                    title=str(initiative.title or ""),
                    content_summary="channel service unavailable",
                    status="error",
                    error="channel_service_unavailable",
                    triggered_by=triggered_by,
                )
                return

            # 1:1 — always send as the bound role's own bot. Do not borrow a
            # learned automation account (another employee) for this card.
            send_account = str(role.agent_code or "").strip()

            # Resolve by account: multi-bot installs register only
            # ``feishu:<agent_code>`` instances, so a bare ``feishu`` slot read
            # made every approval card log ``feishu_not_running``.
            channel = resolve_feishu_channel(send_account)
            if channel is None or not getattr(channel, "is_running", False):
                logger.warning("proactive.feishu.push: feishu channel not running")
                safe_record_push(
                    direction="outbound",
                    channel="feishu",
                    kind="approval_card",
                    event="send_failed",
                    transport="interactive_card",
                    approval_id=approval.id,
                    task_id=str(approval.task_id or ""),
                    initiative_id=str(initiative.id or ""),
                    role_agent_code=str(role.agent_code or ""),
                    title=str(initiative.title or ""),
                    content_summary="feishu channel not running",
                    status="error",
                    error="feishu_not_running",
                    triggered_by=triggered_by,
                )
                return

            target_id, receive_id_type = target

            card_ref = str(approval.task_id or "").strip() or initiative.id
            if card_ref.startswith("task:"):
                card_ref = card_ref[5:]

            summary = ""
            shareable: list[dict] = []
            card_kind = "approval"
            next_handlers: list[dict] = []
            task_row: dict | None = None
            tid = str(approval.task_id or "").strip()
            if tid:
                try:
                    from evoflow.admin.tasks import task_summary_of
                    from evoflow.collab.task_handlers import task_handlers_of
                    from evoflow.collab.task_outputs import (
                        shareable_approval_outputs,
                        task_outputs_of,
                    )
                    from evoflow.proactive.work_items import load_work_item_task

                    task_row = load_work_item_task(tid)
                    if task_row:
                        summary = task_summary_of(task_row)
                        shareable = shareable_approval_outputs(task_outputs_of(task_row))
                        next_handlers = task_handlers_of(task_row)
                        st = str(task_row.get("status") or "").strip().lower()
                        if st in {"completed", "reviewed", "awaiting_close"} or task_row.get("handlers_pending_approval"):
                            card_kind = "handoff"
                except Exception:
                    logger.debug(
                        "proactive.feishu.push: load task outputs failed task=%s",
                        tid,
                        exc_info=True,
                    )

            # Handoff: keep card lean (summary + next handlers). Skip dumping
            # initiative description / Task ids into Feishu body.
            if card_kind == "handoff":
                description = summary or str(initiative.title or "").strip()
            else:
                description = initiative.description
                if summary and summary not in description:
                    description = f"{description}\n\n交付摘要：{summary}".strip() if description else summary

            # Normalize Feishu id type (ou_ = user open_id).
            tid_s = str(target_id or "").strip()
            if tid_s.startswith("ou_"):
                receive_id_type = "open_id"

            msg_id = await channel.send_proactive_approval_card(
                target_id,
                approval_id=approval.id,
                initiative_id=card_ref,
                role_name=role.role_name,
                department=role.department,
                title=initiative.title,
                description=description,
                risk_level=initiative.risk_level.value,
                action_type=initiative.action_type.value,
                rationale=initiative.rationale,
                expected_outcome=initiative.expected_outcome,
                agent_code=role.agent_code,
                timeout_minutes=int(getattr(approval, "approval_timeout_minutes", None) or getattr(initiative, "approval_timeout_minutes", None) or 30),
                receive_id_type=receive_id_type,
                account_id=send_account,
                summary=summary,
                outputs=shareable,
                card_kind=card_kind,
                next_handlers=next_handlers,
            )

            # Delivery retry: empty primary only — never send as another employee
            # (e.g. xiaomi) into this role's 1:1 binding.
            if not msg_id and receive_id_type == "chat_id" and send_account:
                logger.info(
                    "proactive.feishu.push: retry approval card with primary account role=%s",
                    role.agent_code,
                )
                msg_id = await channel.send_proactive_approval_card(
                    target_id,
                    approval_id=approval.id,
                    initiative_id=card_ref,
                    role_name=role.role_name,
                    department=role.department,
                    title=initiative.title,
                    description=description,
                    risk_level=initiative.risk_level.value,
                    action_type=initiative.action_type.value,
                    rationale=initiative.rationale,
                    expected_outcome=initiative.expected_outcome,
                    agent_code=role.agent_code,
                    timeout_minutes=int(
                        getattr(approval, "approval_timeout_minutes", None)
                        or getattr(initiative, "approval_timeout_minutes", None)
                        or 30
                    ),
                    receive_id_type=receive_id_type,
                    account_id="",
                    summary=summary,
                    outputs=shareable,
                    card_kind=card_kind,
                    next_handlers=next_handlers,
                )
                if msg_id:
                    send_account = ""

            card_summary = (summary or description or initiative.title or "")[:400]
            if msg_id:
                approval.feishu_message_id = msg_id
                ProactiveRepository.save_approval(approval)
                logger.info(
                    "proactive.feishu.pushed interactive card initiative=%s msg_id=%s account=%s",
                    initiative.id,
                    msg_id,
                    send_account or "primary",
                )
                safe_record_push(
                    direction="outbound",
                    channel="feishu",
                    kind="approval_card",
                    event="sent",
                    transport="interactive_card",
                    approval_id=approval.id,
                    task_id=str(approval.task_id or ""),
                    initiative_id=str(initiative.id or ""),
                    role_agent_code=str(role.agent_code or ""),
                    receive_id=str(target_id or ""),
                    receive_id_type=str(receive_id_type or ""),
                    sender_account_id=str(send_account or ""),
                    external_message_id=str(msg_id),
                    title=str(initiative.title or ""),
                    content_summary=card_summary,
                    payload={
                        "card_kind": card_kind,
                        "handlers": [
                            {
                                "role": h.get("role") or h.get("role_name"),
                                "agent_code": h.get("agent_code"),
                                "content": str(h.get("content") or "")[:160],
                            }
                            for h in (next_handlers or [])[:6]
                            if isinstance(h, dict)
                        ],
                        "output_count": len(shareable),
                    },
                    status="ok",
                    triggered_by=triggered_by,
                )
                # Attach non-code file deliverables (docs/pdf/images…), never source code.
                if shareable:
                    try:
                        file_results = await channel.send_proactive_approval_output_files(
                            target_id,
                            outputs=shareable,
                            workspace_path=str(getattr(role.config, "workspace_path", "") or ""),
                            receive_id_type=receive_id_type,
                            account_id=send_account,
                        )
                        ok_n = 0
                        for fr in file_results or []:
                            if not isinstance(fr, dict):
                                continue
                            ok = bool(fr.get("ok"))
                            if ok:
                                ok_n += 1
                            safe_record_push(
                                direction="outbound",
                                channel="feishu",
                                kind="approval_file",
                                event="sent" if ok else "send_failed",
                                transport="file",
                                approval_id=approval.id,
                                task_id=str(approval.task_id or ""),
                                initiative_id=str(initiative.id or ""),
                                role_agent_code=str(role.agent_code or ""),
                                receive_id=str(target_id or ""),
                                receive_id_type=str(receive_id_type or ""),
                                sender_account_id=str(send_account or ""),
                                external_message_id=str(fr.get("message_id") or ""),
                                title=str(fr.get("filename") or "file"),
                                content_summary=str(fr.get("path") or fr.get("filename") or ""),
                                payload=fr,
                                status="ok" if ok else "error",
                                error=str(fr.get("error") or ""),
                                triggered_by=triggered_by,
                            )
                        if ok_n:
                            logger.info(
                                "proactive.feishu.pushed %d output file(s) for approval=%s",
                                ok_n,
                                approval.id,
                            )
                    except Exception as exc:
                        logger.debug(
                            "proactive.feishu.output files push failed",
                            exc_info=True,
                        )
                        safe_record_push(
                            direction="outbound",
                            channel="feishu",
                            kind="approval_file",
                            event="send_failed",
                            transport="file",
                            approval_id=approval.id,
                            task_id=str(approval.task_id or ""),
                            initiative_id=str(initiative.id or ""),
                            role_agent_code=str(role.agent_code or ""),
                            receive_id=str(target_id or ""),
                            receive_id_type=str(receive_id_type or ""),
                            sender_account_id=str(send_account or ""),
                            title="approval_outputs",
                            content_summary="batch send failed",
                            status="error",
                            error=str(exc)[:200],
                            triggered_by=triggered_by,
                        )
            else:
                logger.warning("proactive.feishu.push: card creation returned no msg_id")
                safe_record_push(
                    direction="outbound",
                    channel="feishu",
                    kind="approval_card",
                    event="send_failed",
                    transport="interactive_card",
                    approval_id=approval.id,
                    task_id=str(approval.task_id or ""),
                    initiative_id=str(initiative.id or ""),
                    role_agent_code=str(role.agent_code or ""),
                    receive_id=str(target_id or ""),
                    receive_id_type=str(receive_id_type or ""),
                    sender_account_id=str(send_account or ""),
                    title=str(initiative.title or ""),
                    content_summary=card_summary or "card creation returned no msg_id",
                    status="error",
                    error="no_msg_id",
                    triggered_by=triggered_by,
                )

        except Exception as exc:
            logger.error("proactive.feishu.push error", exc_info=True)
            safe_record_push(
                direction="outbound",
                channel="feishu",
                kind="approval_card",
                event="send_failed",
                transport="interactive_card",
                approval_id=getattr(approval, "id", "") or "",
                task_id=str(getattr(approval, "task_id", "") or ""),
                initiative_id=str(getattr(initiative, "id", "") or ""),
                role_agent_code=str(getattr(role, "agent_code", "") or ""),
                title=str(getattr(initiative, "title", "") or ""),
                content_summary="exception during feishu push",
                status="error",
                error=str(exc)[:200],
                triggered_by=triggered_by,
            )

    async def _push_desktop(
        self,
        role: ProactiveRole,
        initiative: Initiative,
        approval: Approval,
    ) -> None:
        """Push a desktop notification via SSE / WebSocket.

        The frontend (EvoPanel Tauri app) listens on the SSE stream and
        can show a native notification with authorize/reject buttons.
        """
        try:
            from evoflow.collab.ws_notify import broadcast_to_channels

            payload = {
                "approval_id": approval.id,
                "initiative_id": initiative.id,
                "task_id": str(approval.task_id or "").strip() or None,
                "role_name": role.role_name,
                "role_agent_code": role.agent_code,
                "title": initiative.title,
                "description": initiative.description,
                "risk_level": initiative.risk_level.value,
                "action_type": initiative.action_type.value,
            }
            await broadcast_to_channels(
                ["proactive"],
                "proactive_approval_request",
                payload,
            )
            logger.info("proactive.desktop.pushed initiative=%s", initiative.id)
        except Exception:
            logger.debug("proactive.desktop.push: broadcast failed (non-fatal)", exc_info=True)

    # ── Background-safe wrappers (fire-and-forget, timeout-protected) ──

    async def _retry_push_feishu_background(
        self,
        role: ProactiveRole,
        initiative: Initiative,
        approval: Approval,
    ) -> None:
        """Background retry of feishu push — never blocks the tick loop."""
        try:
            logger.info(
                "proactive.approval.feishu retry (background) approval=%s",
                approval.id,
            )
            await self._push_feishu(role, initiative, approval)
        except Exception:
            logger.debug(
                "proactive.approval.feishu retry failed approval=%s",
                approval.id,
                exc_info=True,
            )

    async def _push_desktop_safe(
        self,
        role: ProactiveRole,
        initiative: Initiative,
        approval: Approval,
    ) -> None:
        """Desktop push wrapper that never raises."""
        try:
            await self._push_desktop(role, initiative, approval)
        except Exception:
            logger.debug(
                "proactive.desktop.push failed (safe) initiative=%s",
                initiative.id,
                exc_info=True,
            )

    async def _push_feishu_safe(
        self,
        role: ProactiveRole,
        initiative: Initiative,
        approval: Approval,
    ) -> None:
        """Feishu push wrapper with 15s timeout — never blocks the caller."""
        try:
            await asyncio.wait_for(
                self._push_feishu(role, initiative, approval),
                timeout=15.0,
            )
        except TimeoutError:
            logger.warning(
                "proactive.feishu.push timeout (>15s) approval=%s initiative=%s",
                approval.id,
                initiative.id,
            )
        except Exception:
            logger.debug(
                "proactive.feishu.push failed (safe) approval=%s",
                approval.id,
                exc_info=True,
            )

    async def _push_escalation(
        self,
        role: ProactiveRole,
        initiative: Initiative,
        approval: Approval,
    ) -> None:
        """Re-notify with escalation urgency (resend interactive card)."""
        try:
            await self._push_feishu(role, initiative, approval, triggered_by="escalation")
            logger.info("proactive.escalation.pushed initiative=%s", initiative.id)
        except Exception:
            logger.debug("proactive.escalation.push failed", exc_info=True)
