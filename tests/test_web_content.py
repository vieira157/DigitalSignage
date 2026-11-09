"""Synthetic backend, URL policy and cache regression. No external requests."""
import ast
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from test_security_hardening import ds, login, csrf
from player.web_content import validate_url, frame_policy


@pytest.mark.parametrize("url", ["file:///etc/passwd", "javascript:alert(1)", "http://user:secret@dashboard.invalid:82/",
    "http://dashboard.invalid:83/", "http://dashboard.invalid.evil:82/", "http://127.0.0.1/", "http://dashboard.invalid:82/\n"])
def test_reject_web_destinations(monkeypatch, url):
    monkeypatch.setenv("DS_WEB_ALLOWED_ORIGINS", "http://dashboard.invalid:82")
    with pytest.raises(ValueError):
        validate_url(url)


def test_policy_default_denies_all(monkeypatch):
    monkeypatch.delenv("DS_WEB_ALLOWED_ORIGINS", raising=False)
    assert "frame-src 'none'" in frame_policy()


def test_web_end_to_end_backend(ds, monkeypatch):
    monkeypatch.setenv("DS_WEB_ALLOWED_ORIGINS", "http://dashboard.invalid:82")
    client = TestClient(ds.app)
    login(client, ds, "admin", "synthetic-admin-password")
    result = client.post("/admin/web", data={"name": "Dashboard", "url": "http://dashboard.invalid:82/",
        "fallback_id": ds._test_ids["active"], "timeout": 10}, headers=csrf(client, ds), follow_redirects=False)
    assert result.status_code == 303, result.text
    assert client.get("/gallery").status_code == 200
    conn = ds.get_db()
    web = conn.execute("SELECT * FROM contents WHERE content_type='web'").fetchone()
    playlist = conn.execute("SELECT id FROM playlists LIMIT 1").fetchone()[0]
    conn.execute("INSERT INTO playlist_items(playlist_id,content_id,position,duration_sec) VALUES(?,?,2,12)", (playlist,web["id"]))
    conn.commit()
    snapshot = ds.build_playlist_snapshot(conn, playlist)
    assert snapshot["items"][-1]["web_url"] == "http://dashboard.invalid:82/"
    with pytest.raises(ds.HTTPException) as rejected:
        ds.require_web_compatibility(conn, snapshot, ["TV-A"])
    assert rejected.value.status_code == 409
    conn.execute("UPDATE tvs SET player_version='3.3.0-rc.1' WHERE tv_id='TV-A'")
    conn.commit()
    ds.require_web_compatibility(conn, snapshot, ["TV-A"])
    assert client.get(f"/api/playlist/{playlist}/publish-summary").status_code == 200
    payload = ds.snapshot_to_player_playlist(snapshot)[-1]
    assert payload["duration_sec"] == 12
    assert payload["content"]["url"].startswith("/media/")
    assert payload["content"]["web_url"].startswith("http://dashboard")
    # The independent fallback remains owned and authorized by the web content.
    assert ds.content_for_media_path(conn, web["filename"])["id"] == web["id"]
    conn.close()
    published = client.post(f"/admin/playlist/{playlist}/publish", headers=csrf(client, ds), follow_redirects=False)
    assert published.status_code == 303
    device = TestClient(ds.app)
    result = device.get("/api/player/TV-A", headers={"Authorization": "Bearer token-a"})
    assert result.status_code == 200, result.text
    fallback = device.get(payload["content"]["url"], headers={"Authorization": "Bearer token-a"})
    assert fallback.status_code == 200
    edited = client.post("/admin/web",data={"content_id":web["id"],"name":"Changed dashboard","url":"http://dashboard.invalid:82/v2",
        "fallback_id":ds._test_ids["active"],"timeout":10},headers=csrf(client,ds),follow_redirects=False)
    assert edited.status_code == 303
    assert device.get(payload["content"]["url"],headers={"Authorization":"Bearer token-a"}).status_code == 200
    assert device.get("/api/player/TV-A",headers={"Authorization":"Bearer token-a"}).json()["playlist"][-1]["content"]["web_url"] == "http://dashboard.invalid:82/"
    assert client.post(f"/admin/playlist/{playlist}/restore/2",headers=csrf(client,ds),follow_redirects=False).status_code == 303
    conn = ds.get_db()
    assert ds.build_playlist_snapshot(conn,playlist)["items"][-1]["web_url"] == "http://dashboard.invalid:82/"
    conn.execute("UPDATE tvs SET player_version='3.2.1-stable' WHERE tv_id='TV-A'"); conn.commit(); conn.close()
    assert device.get("/api/player/TV-A", headers={"Authorization": "Bearer token-a"}).status_code == 409


def test_cache_never_downloads_web_url(monkeypatch):
    import sys
    root = Path(__file__).resolve().parents[1]
    monkeypatch.syspath_prepend(str(root / "player"))
    monkeypatch.setenv("DS_WEB_ALLOWED_ORIGINS", "http://dashboard.invalid:82")
    tree = ast.parse((root / "player/local_player.py").read_text(encoding="utf-8"))
    nodes = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in {"collect_urls", "rewrite_urls_to_local"}]
    scope = {"json": json, "local_browser_url": lambda u: "/cached" + u}
    exec(compile(ast.Module(body=nodes,type_ignores=[]), "synthetic-cache", "exec"), scope)
    state = {"playlist": [{"content": {"content_type":"web", "url":"/media/fallback.png", "web_url":"http://dashboard.invalid:82/"}}]}
    assert scope["collect_urls"](state) == {"/media/fallback.png"}
    rewritten = scope["rewrite_urls_to_local"](state)["playlist"][0]["content"]
    assert rewritten["url"] == "/cached/media/fallback.png"
    assert rewritten["web_url"] == "http://dashboard.invalid:82/"
