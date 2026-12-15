"""Serve EvoPanel static assets from the Gateway when WebUI remote access is enabled."""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from starlette.responses import FileResponse, HTMLResponse, Response

from evoflow.webui.auth import is_webui_enabled

logger = logging.getLogger(__name__)

_STATIC_MOUNTED = False

_MISSING_DIST_HTML = """\
<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8"/>
  <meta name="viewport" content="width=device-width, initial-scale=1"/>
  <title>EvoPanel — WebUI 静态资源缺失</title>
  <style>
    body{font-family:system-ui,sans-serif;max-width:40rem;margin:3rem auto;padding:0 1.25rem;
      line-height:1.5;color:#1a1a1a;background:#f6f6f7}
    code{background:#eee;padding:0.1em 0.35em;border-radius:4px;font-size:0.92em}
    .box{background:#fff;border:1px solid #ddd;border-radius:10px;padding:1.25rem 1.4rem}
    h1{font-size:1.2rem;margin:0 0 0.75rem}
    ol{margin:0.5rem 0 0;padding-left:1.25rem}
  </style>
</head>
<body>
  <div class="box">
    <h1>远程访问端口正常，但前端产物未找到</h1>
    <p>Gateway 已在监听（桌面版访问地址里的端口就是 Gateway 端口，例如
      <code>:8382</code>），但本机没有可用的 EvoPanel <code>dist</code>，因此无法渲染页面。</p>
    <p>开发环境请在仓库根执行：</p>
    <ol>
      <li><code>cd evopanel &amp;&amp; npm run build</code></li>
      <li>重启 Gateway（设置里关掉再开「WebUI 远程访问」，或重启桌面端）</li>
    </ol>
    <p>也可设置环境变量 <code>EVOFLOW_EVOPANEL_DIST</code> 指向含
      <code>index.html</code> 的目录。安装包内置 <code>evopanel-dist</code>，一般无需手动构建。</p>
  </div>
</body>
</html>
"""


def _frozen_base_dir() -> Path | None:
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        return Path(meipass)
    return None


def resolve_evopanel_dist_dir() -> Path | None:
    """Locate the built EvoPanel ``dist`` directory.

    Search order:
    1. ``EVOFLOW_EVOPANEL_DIST`` environment variable
    2. PyInstaller bundle ``evopanel-dist/``
    3. Sibling ``evopanel-dist/`` next to the gateway executable
    4. Dev checkout ``evopanel/dist`` (relative to repo layout)
    """
    env = os.environ.get("EVOFLOW_EVOPANEL_DIST", "").strip()
    if env:
        p = Path(env).expanduser().resolve()
        if (p / "index.html").is_file():
            return p

    frozen = _frozen_base_dir()
    if frozen:
        bundled = frozen / "evopanel-dist"
        if (bundled / "index.html").is_file():
            return bundled

    exe = Path(getattr(sys, "executable", "") or "").resolve()
    if exe.is_file():
        sibling = exe.parent / "evopanel-dist"
        if (sibling / "index.html").is_file():
            return sibling
        # evopanel/src-tauri/binaries/evoflow-gateway/*.exe → evopanel/dist
        dev_dist = exe.parent.parent.parent / "dist"
        if (dev_dist / "index.html").is_file():
            return dev_dist

    # Repo dev: …/packages/harness/evoflow/webui/static.py → <repo>/evopanel/dist
    here = Path(__file__).resolve()
    for ancestor in here.parents:
        candidate = ancestor / "evopanel" / "dist"
        if (candidate / "index.html").is_file():
            return candidate
        # Stop at a real checkout root (has both trees). Do NOT stop on the
        # Python package dir ``…/harness/evoflow`` — that used to make WebUI
        # log "dist was not found" while ``<repo>/evopanel/dist`` existed,
        # so LAN ``http://<ip>:8382/`` returned 404.
        if (ancestor / "evopanel").is_dir() and (ancestor / "backend").is_dir():
            break
        if ancestor.name in {"EvoFlow", "github"}:
            break

    return None


def evopanel_static_ready() -> bool:
    """True when a usable EvoPanel ``index.html`` is on disk for remote WebUI."""
    return resolve_evopanel_dist_dir() is not None


def _spa_missing_response() -> HTMLResponse:
    return HTMLResponse(_MISSING_DIST_HTML, status_code=503)


async def _spa_index() -> Response:
    """Serve SPA entry; re-resolve dist each request so a late build is picked up."""
    dist = resolve_evopanel_dist_dir()
    if dist is None:
        return _spa_missing_response()
    index = dist / "index.html"
    if not index.is_file():
        return _spa_missing_response()
    return FileResponse(str(index))


def reset_evopanel_static_mount_state() -> None:
    """Test helper: allow ``mount_evopanel_static`` to run again."""
    global _STATIC_MOUNTED
    _STATIC_MOUNTED = False


def mount_evopanel_static(app: FastAPI) -> bool:
    """Mount EvoPanel SPA static files at ``/`` when WebUI is enabled.

    API routes registered earlier take precedence. Unmatched GET requests fall
    back to ``index.html`` for hash-router SPA navigation.

    When WebUI is enabled but ``dist`` is missing, still registers SPA entry
    routes that return a clear 503 HTML page (instead of FastAPI 500 from a
    stale FileResponse path).

    Returns:
        ``True`` if SPA entry routes were registered (``dist`` may still be absent).
    """
    global _STATIC_MOUNTED
    if _STATIC_MOUNTED:
        return True
    if not is_webui_enabled():
        logger.debug("Skip EvoPanel static mount — WebUI remote access is disabled")
        return False

    dist = resolve_evopanel_dist_dir()
    if dist is None:
        logger.warning(
            "WebUI is enabled but EvoPanel dist was not found — build evopanel "
            "(npm run build) or set EVOFLOW_EVOPANEL_DIST; SPA routes will return 503 until then"
        )
    else:
        dist_str = str(dist)
        logger.info("Mounting EvoPanel static files from %s", dist_str)

        # Assets with real files on disk (js/css/images).
        # Vite emits hashed bundles under dist/assets/, so the StaticFiles mount
        # root must be the "assets" subdirectory. Mounting dist/ itself would make
        # /assets/main-xxx.js resolve to <dist>/main-xxx.js (which doesn't exist),
        # causing every hashed chunk to 404 on remote WebUI access.
        assets_dir = dist / "assets"
        if assets_dir.is_dir():
            app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="evopanel-assets")
        else:
            logger.warning(
                "EvoPanel dist/assets not found under %s — hashed JS/CSS will 404",
                dist_str,
            )

        icons_dir = dist / "icons"
        if icons_dir.is_dir():
            app.mount("/icons", StaticFiles(directory=str(icons_dir)), name="evopanel-icons")

        images_dir = dist / "images"
        if images_dir.is_dir():
            app.mount("/images", StaticFiles(directory=str(images_dir)), name="evopanel-images")

    # Explicit SPA entry routes only — never ``/{full_path:path}``.
    # A catch-all registered during deferred WebUI load was matching
    # ``/api/webui/*`` first and breaking remote login/status.
    # Hash-router navigation stays on ``/`` / ``/login`` after first paint.
    # Resolve dist on each request so deleting/rebuilding dist cannot 500.
    for spa_path in ("/", "/login", "/qr-login", "/index.html"):
        app.add_api_route(
            spa_path,
            _spa_index,
            methods=["GET", "HEAD"],
            include_in_schema=False,
            name=f"evopanel_spa_{spa_path.strip('/') or 'root'}",
        )

    _STATIC_MOUNTED = True
    return True
