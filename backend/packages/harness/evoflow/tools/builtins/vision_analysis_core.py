"""Shared vision-model resolution and image analysis for view_image."""

from __future__ import annotations

import base64
import json
import logging
import mimetypes
import time
import urllib.request
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

logger = logging.getLogger(__name__)

_VISION_TIMEOUT = 120.0
_VISION_MAX_OUTPUT_TOKENS = 2000
_DEFAULT_USER_PROMPT = "请详细描述这张图片的内容。"
_VISION_MAX_DOWNLOAD_BYTES = 50 * 1024 * 1024  # 50 MB
_NATIVE_MAX_EDGE = 1600  # align with EvoPanel composer compress
_NATIVE_MAX_BYTES = 4 * 1024 * 1024  # cap staged read before resize
# Budget for images injected into the main model context (aligned with ZCode's
# prepareForModel maxBase64Bytes): the data URL of an injected image must not
# exceed this many base64 characters.
MODEL_INJECT_MAX_BASE64_BYTES = 200 * 1024


def _vision_log(event: str, *, source: str = "core", level: int = logging.INFO, **fields: Any) -> None:
    """Structured Chinese log line for vision tool debugging."""
    extras = " ".join(f"{k}={v!r}" for k, v in fields.items() if v is not None and v != "")
    msg = f"[视觉识图:{source}] {event}"
    if extras:
        msg = f"{msg} | {extras}"
    logger.log(level, msg)


def is_http_image_ref(ref: str) -> bool:
    return str(ref or "").strip().lower().startswith(("http://", "https://"))


def is_safe_image_url(url: str) -> bool:
    """Basic URL safety check to prevent SSRF."""
    try:
        parsed = urlparse(url)
        if not parsed.netloc:
            return False
        hostname = parsed.hostname or ""
        if hostname in ("localhost", "127.0.0.1", "0.0.0.0", "::1"):
            return False
        parts = hostname.split(".")
        if len(parts) == 4 and all(p.isdigit() for p in parts):
            first = int(parts[0])
            if first in (10, 127, 169) or (first == 172 and 16 <= int(parts[1]) <= 31) or (first == 192 and int(parts[1]) == 168):
                return False
        return True
    except Exception:
        return False


def download_image_from_url(url: str) -> tuple[bytes, str] | str:
    """Download image from URL, return (bytes, mime_type) or error string."""
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        resp = urllib.request.urlopen(req, timeout=30)
        data = resp.read()
        if len(data) > _VISION_MAX_DOWNLOAD_BYTES:
            return f"Error: Image too large ({len(data) / 1024 / 1024:.1f} MB, max 50 MB)"
        mime = resp.headers.get("Content-Type", "") or "image/jpeg"
        return data, mime
    except Exception as e:
        return f"Error: Failed to download image: {e}"


def resolve_model_name_from_runtime(runtime: Any | None) -> str | None:
    """Extract session model_name from tool/runtime context."""
    if runtime is None:
        return None
    ctx = getattr(runtime, "context", None)
    if ctx is not None:
        try:
            name = ctx.get("model_name") if hasattr(ctx, "get") else None
            if name:
                return str(name).strip() or None
        except Exception:
            pass
    try:
        from langgraph.config import get_config

        name = get_config().get("configurable", {}).get("model_name")
        if name:
            return str(name).strip() or None
    except Exception:
        pass
    try:
        _tid = ctx.get("thread_id") if ctx is not None and hasattr(ctx, "get") else None
        if not _tid:
            from langgraph.config import get_config

            _tid = get_config().get("configurable", {}).get("thread_id")
        if _tid:
            from evoflow.persistence.session_repositories import get_model_name_for_thread

            _name = get_model_name_for_thread(str(_tid).strip())
            if _name:
                return str(_name).strip() or None
    except Exception:
        pass
    return None


def model_supports_vision(model_name: str | None) -> bool:
    from evoflow.config import get_app_config

    name = str(model_name or "").strip()
    if not name:
        logger.info("[Vision] model_supports_vision: empty model name -> False")
        return False
    mc = get_app_config().get_model_config(name)
    result = bool(mc is not None and getattr(mc, "supports_vision", False))
    logger.info(
        "[Vision] model_supports_vision name=%r config=%s supports_vision_attr=%s -> %s",
        name,
        mc,
        getattr(mc, "supports_vision", "MISSING"),
        result,
    )
    return result


def main_model_supports_vision(runtime: Any | None) -> bool:
    return model_supports_vision(resolve_model_name_from_runtime(runtime))


def resolve_vision_model_name(*, preferred: str | None = None, source: str = "core") -> str:
    """Pick a vision-capable model name from app + panel settings."""
    from evoflow.config import get_app_config
    from evoflow.persistence.panel_settings import get_panel_settings

    config = get_app_config()
    vision_model = ""
    pick_reason = ""

    pref = str(preferred or "").strip()
    if pref and model_supports_vision(pref):
        _vision_log("选用指定视觉模型", source=source, model=pref, reason="preferred")
        return pref

    primary = (config.primary_model or "").strip()
    if primary and model_supports_vision(primary):
        vision_model = primary
        pick_reason = "主模型已开启视觉"

    if not vision_model:
        default_vision = str(get_panel_settings().get("defaultVisionModel") or "").strip()
        if default_vision:
            if model_supports_vision(default_vision):
                vision_model = default_vision
                pick_reason = "设置 → 通用 → 默认视觉模型"
            elif config.get_model_config(default_vision) is not None:
                _vision_log(
                    "默认视觉模型未开启「视觉」能力，已跳过",
                    source=source,
                    level=logging.WARNING,
                    model=default_vision,
                )

    if not vision_model:
        for m in config.models:
            if getattr(m, "supports_vision", False):
                vision_model = str(m.name or "").strip()
                pick_reason = "配置中首个 supports_vision=true 的模型"
                break

    if vision_model:
        _vision_log("已选定视觉模型", source=source, model=vision_model, reason=pick_reason)
    else:
        vision_names = [str(m.name or "") for m in config.models if getattr(m, "supports_vision", False)]
        _vision_log(
            "未找到可用视觉模型",
            source=source,
            level=logging.WARNING,
            primary=primary or None,
            default_vision=str(get_panel_settings().get("defaultVisionModel") or "").strip() or None,
            vision_models=vision_names or "（无）",
            hint="请在「设置 → 模型」开启视觉，或在「设置 → 通用」指定默认视觉模型",
        )

    return vision_model


def analyze_image_bytes(
    img_bytes: bytes,
    mime_type: str,
    *,
    user_prompt: str = _DEFAULT_USER_PROMPT,
    preferred_model: str | None = None,
    source: str = "core",
    image_ref: str | None = None,
    runtime: Any | None = None,
) -> dict[str, Any]:
    """Run vision analysis and return a structured result dict (``analysis`` or ``error``)."""
    main_model = resolve_model_name_from_runtime(runtime)
    size_kb = round(len(img_bytes or b"") / 1024, 1) if img_bytes else 0

    if not img_bytes:
        _vision_log("图片数据为空，无法分析", source=source, level=logging.WARNING, image_ref=image_ref)
        return {"error": "Empty image data"}

    _vision_log(
        "开始视觉分析",
        source=source,
        image_ref=image_ref,
        mime=mime_type,
        size_kb=size_kb,
        main_model=main_model or "（未知）",
        main_supports_vision=main_model_supports_vision(runtime) if runtime is not None else None,
        prompt_preview=(user_prompt[:80] + "…") if len(user_prompt) > 80 else user_prompt,
    )

    vision_model = resolve_vision_model_name(preferred=preferred_model, source=source)
    if not vision_model:
        return {"error": ("未配置支持视觉的模型。请在「设置 → 模型」为某个模型开启「视觉」，或在「设置 → 通用」设置「默认视觉模型」。")}

    started = time.perf_counter()
    try:
        from langchain_core.messages import HumanMessage

        from evoflow.models import create_chat_model

        b64 = base64.b64encode(img_bytes).decode("ascii")
        data_url = f"data:{mime_type};base64,{b64}"

        _vision_log("正在调用视觉模型", source=source, model=vision_model, timeout_s=_VISION_TIMEOUT)

        model = create_chat_model(
            name=vision_model,
            thinking_enabled=False,
            invocation_kind="vision",
            timeout=_VISION_TIMEOUT,
            max_tokens=_VISION_MAX_OUTPUT_TOKENS,
            temperature=0.1,
        )
        response = model.invoke(
            [
                HumanMessage(
                    content=[
                        {"type": "text", "text": user_prompt},
                        {"type": "image_url", "image_url": {"url": data_url}},
                    ]
                )
            ]
        )
        analysis = response.content if hasattr(response, "content") else str(response)
        if isinstance(analysis, list):
            parts: list[str] = []
            for block in analysis:
                if isinstance(block, str):
                    parts.append(block)
                elif isinstance(block, dict) and block.get("type") == "text":
                    parts.append(str(block.get("text") or ""))
            analysis = "\n".join(p for p in parts if p.strip())
        analysis_text = str(analysis or "").strip()
        elapsed_ms = round((time.perf_counter() - started) * 1000, 1)

        if not analysis_text:
            _vision_log(
                "视觉模型返回空内容",
                source=source,
                level=logging.WARNING,
                model=vision_model,
                elapsed_ms=elapsed_ms,
            )
            return {"error": "视觉模型返回空分析结果", "vision_model": vision_model}

        preview = analysis_text.replace("\n", " ")[:120]
        if len(analysis_text) > 120:
            preview += "…"
        _vision_log(
            "视觉分析完成",
            source=source,
            model=vision_model,
            elapsed_ms=elapsed_ms,
            chars=len(analysis_text),
            preview=preview,
        )

        return {
            "analysis": analysis_text,
            "vision_model": vision_model,
            "image_size_bytes": len(img_bytes),
        }
    except ImportError:
        _vision_log("缺少 langchain_openai 依赖", source=source, level=logging.ERROR)
        return {"error": "langchain_openai not installed. Install with: pip install langchain-openai"}
    except Exception as e:
        elapsed_ms = round((time.perf_counter() - started) * 1000, 1)
        _vision_log(
            "视觉分析失败",
            source=source,
            level=logging.WARNING,
            model=vision_model,
            elapsed_ms=elapsed_ms,
            error=str(e),
        )
        logger.debug("vision analysis traceback model=%s", vision_model, exc_info=True)
        return {"error": f"视觉分析失败: {e}", "vision_model": vision_model}


def analyze_images_bytes(
    images: list[tuple[bytes, str, str]],
    *,
    user_prompt: str | None = None,
    preferred_model: str | None = None,
    source: str = "core",
    runtime: Any | None = None,
) -> dict[str, Any]:
    """Run one vision call over multiple images.

    ``images`` items are ``(bytes, mime_type, image_ref)``. Empty list returns an error.
    A single-item list delegates to ``analyze_image_bytes``.
    """
    if not images:
        return {"error": "Empty image list"}
    if len(images) == 1:
        img_bytes, mime_type, image_ref = images[0]
        return analyze_image_bytes(
            img_bytes,
            mime_type,
            user_prompt=user_prompt or _DEFAULT_USER_PROMPT,
            preferred_model=preferred_model,
            source=source,
            image_ref=image_ref,
            runtime=runtime,
        )

    prompt = (user_prompt or "").strip() or (
        f"请依次描述这 {len(images)} 张图片的内容；若彼此相关请一并说明关系与差异。"
    )
    total_bytes = sum(len(b or b"") for b, _, _ in images)
    refs = [ref for _, _, ref in images]
    _vision_log(
        "开始多图视觉分析",
        source=source,
        count=len(images),
        image_refs=refs,
        size_kb=round(total_bytes / 1024, 1),
        main_model=resolve_model_name_from_runtime(runtime) or "（未知）",
        main_supports_vision=main_model_supports_vision(runtime) if runtime is not None else None,
    )

    vision_model = resolve_vision_model_name(preferred=preferred_model, source=source)
    if not vision_model:
        return {
            "error": (
                "未配置支持视觉的模型。请在「设置 → 模型」为某个模型开启「视觉」，"
                "或在「设置 → 通用」设置「默认视觉模型」。"
            )
        }

    started = time.perf_counter()
    try:
        from langchain_core.messages import HumanMessage

        from evoflow.models import create_chat_model

        content: list[dict[str, Any]] = [{"type": "text", "text": prompt}]
        for idx, (img_bytes, mime_type, image_ref) in enumerate(images, start=1):
            if not img_bytes:
                return {"error": f"Empty image data for {image_ref or f'#{idx}'}"}
            b64 = base64.b64encode(img_bytes).decode("ascii")
            data_url = f"data:{mime_type};base64,{b64}"
            content.append({"type": "text", "text": f"Image {idx}: {image_ref}"})
            content.append({"type": "image_url", "image_url": {"url": data_url}})

        _vision_log("正在调用视觉模型(多图)", source=source, model=vision_model, count=len(images))
        model = create_chat_model(
            name=vision_model,
            thinking_enabled=False,
            invocation_kind="vision",
            timeout=_VISION_TIMEOUT,
            max_tokens=_VISION_MAX_OUTPUT_TOKENS,
            temperature=0.1,
        )
        response = model.invoke([HumanMessage(content=content)])
        analysis = response.content if hasattr(response, "content") else str(response)
        if isinstance(analysis, list):
            parts: list[str] = []
            for block in analysis:
                if isinstance(block, str):
                    parts.append(block)
                elif isinstance(block, dict) and block.get("type") == "text":
                    parts.append(str(block.get("text") or ""))
            analysis = "\n".join(p for p in parts if p.strip())
        analysis_text = str(analysis or "").strip()
        elapsed_ms = round((time.perf_counter() - started) * 1000, 1)
        if not analysis_text:
            return {"error": "视觉模型返回空分析结果", "vision_model": vision_model}
        _vision_log(
            "多图视觉分析完成",
            source=source,
            model=vision_model,
            elapsed_ms=elapsed_ms,
            chars=len(analysis_text),
            count=len(images),
        )
        return {
            "analysis": analysis_text,
            "vision_model": vision_model,
            "image_size_bytes": total_bytes,
        }
    except ImportError:
        return {"error": "langchain_openai not installed. Install with: pip install langchain-openai"}
    except Exception as e:
        elapsed_ms = round((time.perf_counter() - started) * 1000, 1)
        _vision_log(
            "多图视觉分析失败",
            source=source,
            level=logging.WARNING,
            model=vision_model,
            elapsed_ms=elapsed_ms,
            error=str(e),
        )
        logger.debug("multi vision analysis traceback model=%s", vision_model, exc_info=True)
        return {"error": f"视觉分析失败: {e}", "vision_model": vision_model}


def prepare_image_bytes_for_native(
    img_bytes: bytes, mime_type: str, *, max_base64_bytes: int | None = None
) -> tuple[bytes, str]:
    """Resize/compress for main-model injection (runtime ResizeToFit-style).

    With ``max_base64_bytes`` set (budget path, aligned with ZCode's
    prepareForModel), the output is iteratively re-encoded (quality ladder,
    then geometric shrink) until its base64 size fits the budget; the budgeted
    result wins even when it is slightly larger than the raw input, but the
    raw input wins when both fit.
    """
    if not img_bytes:
        return img_bytes, mime_type or "application/octet-stream"
    mime = str(mime_type or "application/octet-stream").lower()
    if mime == "image/gif":
        return img_bytes, mime

    def _fits(data: bytes) -> bool:
        # 预算按 base64 字符数计（对齐 ZCode 的 inline base64 上限）；
        # 3/4 换算与 ZCode maxRawBytes = floor(maxBase64Bytes*3/4) 一致。
        return max_base64_bytes is None or (len(data) + 2) // 3 * 4 <= max_base64_bytes

    try:
        from io import BytesIO

        from PIL import Image

        img = Image.open(BytesIO(img_bytes))
        w, h = img.size
        if w and h:
            scale = min(1.0, _NATIVE_MAX_EDGE / max(w, h))
            if scale < 1.0:
                img = img.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.Resampling.LANCZOS)
        if img.mode not in ("RGB", "RGBA"):
            img = img.convert("RGB")
        out_mime = "image/jpeg"
        data: bytes | None = None
        for _ in range(8):
            for quality in (85, 70, 55, 40):
                out = BytesIO()
                img.save(out, format="JPEG", quality=quality, optimize=True)
                candidate = out.getvalue()
                if _fits(candidate):
                    data = candidate
                    break
            if data is not None:
                break
            shrink_w, shrink_h = img.size
            img = img.resize((max(1, int(shrink_w * 0.8)), max(1, int(shrink_h * 0.8))), Image.Resampling.LANCZOS)
        if data is not None and _fits(data) and (len(data) <= len(img_bytes) or not _fits(img_bytes)):
            return data, out_mime
    except Exception:
        pass
    if len(img_bytes) > _NATIVE_MAX_BYTES:
        return img_bytes[:_NATIVE_MAX_BYTES], mime
    return img_bytes, mime


def bytes_to_data_url(img_bytes: bytes, mime_type: str) -> str:
    b64 = base64.b64encode(img_bytes).decode("ascii")
    return f"data:{mime_type};base64,{b64}"


def load_image_bytes_for_native(*, local_path: str | None = None, remote_url: str | None = None) -> tuple[bytes, str] | str:
    """Read local file or download URL; return (bytes, mime) or error string."""
    if remote_url:
        dl = download_image_from_url(remote_url)
        if isinstance(dl, str):
            return dl
        return dl
    path = Path(str(local_path or "").strip())
    if not path.is_file():
        return f"Error: Image file not found: {local_path}"
    try:
        raw = path.read_bytes()
    except OSError as e:
        return f"Error reading image file: {e}"
    if len(raw) > _VISION_MAX_DOWNLOAD_BYTES:
        return f"Error: Image too large ({len(raw) / 1024 / 1024:.1f} MB, max 50 MB)"
    mime_type, _ = mimetypes.guess_type(str(path))
    if not mime_type:
        mime_type = "application/octet-stream"
    return raw, mime_type


def format_native_tool_result(
    *,
    image_ref: str,
    mime_type: str,
    image_size_bytes: int,
    cached: bool = False,
) -> str:
    """Tool output persisted to obs/transcript — metadata only, never base64.

    ``pixels_status`` is always ``pending_inject`` here: staging alone does not
    mean the model has pixels yet (ViewImageMiddleware delivers them). Callers
    must not treat this JSON as proof of vision delivery.
    """
    body: dict[str, Any] = {
        "mode": "native",
        "ok": True,
        "staged": True,
        "pixels_status": "pending_inject",
        "pixels_delivered": False,
        "image_ref": image_ref,
        "mime_type": mime_type,
        "image_size_bytes": image_size_bytes,
        "cached": cached,
        # 【self-evolution-bot · 2026-12-08】给「人眼要看这张图」一条不需要起静态服务的路。
        # 为什么：平台本来就有产物预览（ui.show kind=file / kind=asset），但工具回执从不提，
        # 于是想看成品图时只能 `python -m http.server` 起个端口再开浏览器截图——多两个后台
        # 进程、多一轮等待，还要自己关。预览是平台能力，不该让模型凭记忆去猜。
        "preview_hint": (
            "Human-eyes preview needs no static server: platform ui.show "
            'kind=file data.path="<this image path>" (platform renders it inline). '
            "Only use a local http server if you specifically need a browser URL."
        ),
        "message": (
            "Image re-staged for inject (prior staging was recorded, but pixels are "
            "re-queued so the next model call can see them). Wait for the inject "
            "HumanMessage with image blocks before judging visual content."
            if cached
            else "Image staged for the main vision model; pixels_status=pending_inject. "
            "Pixels are delivered only in the next inject HumanMessage (name=view_image_inject). "
            "Do not assume you have seen the image from this tool JSON alone. "
            "If pixels never arrive, follow preview_hint / use platform openai.vision — "
            "do not re-read the same path hoping for an inject."
        ),
    }
    return json.dumps(body, ensure_ascii=False)


def format_native_batch_tool_result(*, images: list[dict[str, Any]]) -> str:
    """Batch native staging result — metadata only, never base64."""
    n = len(images)
    all_cached = bool(images) and all(bool(item.get("cached")) for item in images)
    if all_cached:
        message = (
            f"Re-staged all {n} images for inject (prior staging recorded). "
            "Wait for the inject HumanMessage with image blocks before judging visual content."
        )
    else:
        message = (
            f"Staged {n} images for the main vision model; pixels_status=pending_inject. "
            "Pixels are delivered only in the next inject HumanMessage (name=view_image_inject)."
        )
    body: dict[str, Any] = {
        "mode": "native",
        "ok": True,
        "staged": True,
        "pixels_status": "pending_inject",
        "pixels_delivered": False,
        "count": n,
        "images": images,
        "cached": all_cached,
        "message": message,
    }
    if n == 1:
        only = images[0]
        body["image_ref"] = only.get("image_ref")
        body["mime_type"] = only.get("mime_type")
        body["image_size_bytes"] = only.get("image_size_bytes")
    return json.dumps(body, ensure_ascii=False)


def format_vision_tool_result(payload: dict[str, Any], *, image_ref: str) -> str:
    """Serialize tool output for the main (possibly non-vision) agent."""
    if payload.get("error"):
        return json.dumps(
            {"mode": "text", "error": payload["error"], "image_ref": image_ref, "vision_model": payload.get("vision_model")},
            ensure_ascii=False,
        )
    return json.dumps(
        {
            "mode": "text",
            "analysis": payload.get("analysis"),
            "vision_model": payload.get("vision_model"),
            "image_ref": image_ref,
            "image_size_bytes": payload.get("image_size_bytes"),
        },
        ensure_ascii=False,
    )


def format_vision_batch_tool_result(
    payload: dict[str, Any],
    *,
    image_refs: list[str],
    load_errors: list[dict[str, str]] | None = None,
) -> str:
    """Serialize multi-image text-mode analysis (plus optional per-ref load errors)."""
    errors = [e for e in (load_errors or []) if e.get("image_ref") and e.get("error")]
    body: dict[str, Any] = {
        "mode": "text",
        "count": len(image_refs),
        "image_refs": image_refs,
        "vision_model": payload.get("vision_model"),
    }
    if payload.get("error"):
        body["error"] = payload["error"]
    else:
        body["analysis"] = payload.get("analysis")
        body["image_size_bytes"] = payload.get("image_size_bytes")
    if len(image_refs) == 1:
        body["image_ref"] = image_refs[0]
    if errors:
        body["load_errors"] = errors
    return json.dumps(body, ensure_ascii=False)
