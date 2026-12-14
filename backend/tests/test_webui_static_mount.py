"""EvoPanel static mount: missing dist must not 500."""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient


def test_spa_index_returns_503_html_when_dist_missing(monkeypatch, tmp_path: Path):
    from evoflow.webui import static as st

    st.reset_evopanel_static_mount_state()
    monkeypatch.setattr(st, "is_webui_enabled", lambda: True)
    monkeypatch.setattr(st, "resolve_evopanel_dist_dir", lambda: None)

    app = FastAPI()
    assert st.mount_evopanel_static(app) is True

    client = TestClient(app)
    resp = client.get("/")
    assert resp.status_code == 503
    assert "text/html" in resp.headers.get("content-type", "")
    assert "前端产物未找到" in resp.text or "dist" in resp.text.lower()


def test_spa_index_serves_index_html_when_dist_present(monkeypatch, tmp_path: Path):
    from evoflow.webui import static as st

    st.reset_evopanel_static_mount_state()
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("<!doctype html><title>ok</title>", encoding="utf-8")
    assets = dist / "assets"
    assets.mkdir()
    (assets / "app.js").write_text("console.log(1)", encoding="utf-8")

    monkeypatch.setattr(st, "is_webui_enabled", lambda: True)
    monkeypatch.setattr(st, "resolve_evopanel_dist_dir", lambda: dist)

    app = FastAPI()
    assert st.mount_evopanel_static(app) is True

    client = TestClient(app)
    resp = client.get("/")
    assert resp.status_code == 200
    assert "ok" in resp.text

    asset = client.get("/assets/app.js")
    assert asset.status_code == 200
    assert "console.log" in asset.text
