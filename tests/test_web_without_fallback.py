"""Web/URL content without a fallback image on the A/B line: registration, edit,
publication, delivery and the ``web_direct`` capability gate.

Synthetic data only (isolated DB/media from the ``ds`` fixture). Player-side
rendering: tests/test_ab_web_playback.*; Player-side capability declaration:
tests/test_ab_capabilities.py.

The gate for URLs without fallback is the capability declared by the Player in
its authenticated heartbeat (and, for release deploys, in the signed package
manifest). Version numbers never grant it: 3.4.0-ab.2/ab.3 and any higher number
without the capability stay blocked.
"""
import ast
import json
from pathlib import Path
import time
import urllib.parse

import pytest
from fastapi.testclient import TestClient

from test_security_hardening import ds, login, csrf  # noqa: F401  (fixture re-export)

ORIGIN = "http://dashboard.invalid:82"
DEVICE = {"Authorization": "Bearer token-a"}
DEVICE_B = {"Authorization": "Bearer token-b"}
DIRECT_PLAYER = "3.4.0-test.1"      # any version; what matters is the capability
AB_WITHOUT_CAPABILITY = "3.4.0-ab.2"  # Player running on the LAB VM today
OLD_RC = "3.3.0-rc.4"
ROOT = Path(__file__).resolve().parents[1]


def report(ds, tv_id, version, capabilities=None, extra=None):
    """Record what an authenticated heartbeat stores (tvs + tv_runtime_status)."""
    payload = {"player_version": version, "architecture": "x86_64", "python_version": "3.11", **(extra or {})}
    if capabilities is not None:
        payload["capabilities"] = capabilities
    conn = ds.get_db()
    conn.execute("UPDATE tvs SET player_version=? WHERE tv_id=?", (version, tv_id))
    conn.execute("INSERT OR REPLACE INTO tv_runtime_status(tv_id,updated_at,payload_json) VALUES(?,?,?)",
                 (tv_id, time.time(), json.dumps(payload)))
    conn.commit(); conn.close()


@pytest.fixture
def web_ds(ds, monkeypatch):
    monkeypatch.setenv("DS_WEB_ALLOWED_ORIGINS", ORIGIN)
    # TV-A declares web_direct; TV-B is the current A/B Player (higher number, no capability).
    report(ds, "TV-A", DIRECT_PLAYER, ["web_direct"])
    report(ds, "TV-B", AB_WITHOUT_CAPABILITY)
    conn = ds.get_db()
    (ds.UPLOAD_DIR / "clip.mp4").write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 64)
    video_id = conn.execute(
        "INSERT INTO contents(name,filename,content_type,created_at,owner_user_id) VALUES('clip','uploads/clip.mp4','video',1,1)"
    ).lastrowid
    conn.commit(); conn.close()
    ds._test_ids["video"] = video_id
    return ds


def admin(ds):
    client = TestClient(ds.app)
    assert login(client, ds, "admin", "synthetic-admin-password").status_code == 303
    return client


def save_web(client, ds, **form):
    data = {"name": "Dashboard", "url": ORIGIN + "/", "timeout": 5, **form}
    return client.post("/admin/web", data=data, headers=csrf(client, ds), follow_redirects=False)


def web_row(ds, content_id=None):
    conn = ds.get_db()
    try:
        if content_id:
            return conn.execute("SELECT * FROM contents WHERE id=?", (content_id,)).fetchone()
        return conn.execute("SELECT * FROM contents WHERE content_type='web' ORDER BY id DESC").fetchone()
    finally:
        conn.close()


def playlist_id(ds):
    conn = ds.get_db()
    try:
        return conn.execute("SELECT id FROM playlists WHERE name='published'").fetchone()[0]
    finally:
        conn.close()


def add_items(ds, *content_ids, durations=None):
    pid = playlist_id(ds)
    conn = ds.get_db()
    conn.execute("DELETE FROM playlist_items WHERE playlist_id=?", (pid,))
    for position, cid in enumerate(content_ids, start=1):
        duration = (durations or {}).get(cid, 10)
        conn.execute("INSERT INTO playlist_items(playlist_id,content_id,position,duration_sec) VALUES(?,?,?,?)",
                     (pid, cid, position, duration))
    conn.commit(); conn.close()
    return pid


def assign(ds, tv_id, pid):
    conn = ds.get_db()
    conn.execute("INSERT OR REPLACE INTO tv_playlists(tv_id,playlist_id) VALUES(?,?)", (tv_id, pid))
    conn.commit(); conn.close()


def publish(client, ds, pid):
    return client.post(f"/admin/playlist/{pid}/publish", headers=csrf(client, ds), follow_redirects=False)


# ---------------------------------------------------------------- registration, edit, delivery

def test_register_url_without_fallback(web_ds):
    client = admin(web_ds)
    result = save_web(client, web_ds)                      # no fallback_id field at all
    assert result.status_code == 303, result.text
    row = web_row(web_ds)
    assert row["content_type"] == "web" and row["filename"] == "" and row["web_url"] == ORIGIN + "/"
    explicit = save_web(client, web_ds, name="Dashboard 2", fallback_id=0)  # "Sem imagem de contingência"
    assert explicit.status_code == 303, explicit.text
    assert web_row(web_ds)["filename"] == ""
    gallery = client.get("/gallery")
    assert gallery.status_code == 200
    assert 'name="fallback_id" required' not in gallery.text and "Sem imagem de contingência" in gallery.text
    assert 'src="/media/"' not in gallery.text, "nenhuma imagem quebrada para URL sem contingência"
    assert "Página externa sem contingência" in gallery.text and "web_direct" in gallery.text


def test_register_url_with_fallback_still_supported(web_ds):
    client = admin(web_ds)
    assert save_web(client, web_ds, fallback_id=web_ds._test_ids["active"]).status_code == 303
    row = web_row(web_ds)
    assert row["filename"].startswith("uploads/") and row["filename"] != "uploads/active.png"
    assert (web_ds.MEDIA_DIR / row["filename"]).is_file(), "cópia imutável da contingência"
    archived = save_web(client, web_ds, name="X", fallback_id=web_ds._test_ids["archived"])
    assert archived.status_code == 400, "contingência informada continua validada"


def test_edit_url_without_fallback(web_ds):
    client = admin(web_ds)
    assert save_web(client, web_ds, fallback_id=web_ds._test_ids["active"]).status_code == 303
    row = web_row(web_ds)
    old_fallback = row["filename"]
    edited = save_web(client, web_ds, content_id=row["id"], name="Editado", url=ORIGIN + "/v2", fallback_id=0)
    assert edited.status_code == 303, edited.text
    after = web_row(web_ds, row["id"])
    assert (after["name"], after["web_url"], after["filename"]) == ("Editado", ORIGIN + "/v2", "")
    assert (web_ds.MEDIA_DIR / old_fallback).is_file(), "contingência antiga preservada para versões publicadas"
    again = save_web(client, web_ds, content_id=row["id"], name="Editado sem campo")
    assert again.status_code == 303 and web_row(web_ds, row["id"])["filename"] == ""


def test_publish_and_deliver_url_without_fallback(web_ds):
    client = admin(web_ds)
    assert save_web(client, web_ds).status_code == 303
    web = web_row(web_ds)
    pid = add_items(web_ds, web["id"], durations={web["id"]: 12})
    summary = client.get(f"/api/playlist/{pid}/publish-summary")
    assert summary.status_code == 200, summary.text
    assert publish(client, web_ds, pid).status_code == 303
    device = TestClient(web_ds.app)
    payload = device.get("/api/player/TV-A", headers=DEVICE)
    assert payload.status_code == 200, payload.text
    item = payload.json()["playlist"][0]
    assert item["duration_sec"] == 12
    content = item["content"]
    assert content["content_type"] == "web" and content["web_url"] == ORIGIN + "/" and content["web_timeout"] == 5
    assert content["url"] is None, "sem contingência: nenhuma mídia local enviada ao Player"
    manifest = device.get("/api/player/TV-A/cache-manifest", headers=DEVICE)
    assert manifest.status_code == 200
    assert "/media/" not in json.dumps(manifest.json()).replace('"/media/uploads', ""), "manifesto sem recurso vazio"
    assert device.get("/media/", headers=DEVICE).status_code == 404
    conn = web_ds.get_db()
    assert web_ds.content_for_media_path(conn, "") is None
    conn.close()
    assert client.get("/playlists").status_code == 200
    preview = client.get(f"/playlist/{pid}/preview")
    assert preview.status_code == 200 and "exibida diretamente na TV" in preview.text


def test_restore_version_with_url_without_fallback(web_ds):
    client = admin(web_ds)
    assert save_web(client, web_ds).status_code == 303
    web = web_row(web_ds)
    pid = add_items(web_ds, web["id"])
    assert publish(client, web_ds, pid).status_code == 303
    conn = web_ds.get_db()
    version = conn.execute("SELECT version FROM playlist_publications WHERE playlist_id=?", (pid,)).fetchone()[0]
    conn.close()
    assert save_web(client, web_ds, content_id=web["id"], name="Outra", url=ORIGIN + "/outra").status_code == 303
    restored = client.post(f"/admin/playlist/{pid}/restore/{version}", headers=csrf(client, web_ds), follow_redirects=False)
    assert restored.status_code == 303, restored.text
    conn = web_ds.get_db()
    snapshot = web_ds.build_playlist_snapshot(conn, pid)
    conn.close()
    assert snapshot["items"][0]["web_url"] == ORIGIN + "/" and snapshot["items"][0]["filename"] == ""


def test_mixed_playlist_url_image_video(web_ds):
    client = admin(web_ds)
    assert save_web(client, web_ds).status_code == 303
    web = web_row(web_ds)
    ids = web_ds._test_ids
    pid = add_items(web_ds, ids["active"], web["id"], ids["video"], durations={ids["active"]: 7, web["id"]: 9})
    assert publish(client, web_ds, pid).status_code == 303
    device = TestClient(web_ds.app)
    playlist = device.get("/api/player/TV-A", headers=DEVICE).json()["playlist"]
    assert [i["content"]["content_type"] for i in playlist] == ["image", "web", "video"]
    image, page, clip = (i["content"] for i in playlist)
    assert image["url"] == "/media/uploads/active.png" and image["pages"] == ["/media/uploads/active.png"]
    assert clip["url"] == "/media/uploads/clip.mp4" and clip["web_url"] is None
    assert page["url"] is None and page["web_url"] == ORIGIN + "/"
    assert [i["duration_sec"] for i in playlist][:2] == [7, 9]
    resources = device.get("/api/player/TV-A/cache-manifest", headers=DEVICE).json()
    flat = json.dumps(resources)
    assert "/media/uploads/active.png" in flat and "/media/uploads/clip.mp4" in flat
    for url in ("/media/uploads/active.png", "/media/uploads/clip.mp4"):
        assert device.get(url, headers=DEVICE).status_code == 200


def test_ab_runtime_cache_skips_url_without_fallback(monkeypatch):
    """A/B runtime keeps a web item with url None: nothing to download, URL preserved."""
    monkeypatch.setenv("DS_WEB_ALLOWED_ORIGINS", ORIGIN)
    tree = ast.parse((ROOT / "player/ab/release/local_player.py").read_text(encoding="utf-8"))
    nodes = [n for n in tree.body if isinstance(n, ast.FunctionDef)
             and n.name in {"collect_urls", "rewrite_urls_to_local", "web_origin"}]
    scope = {"json": json, "urllib": urllib, "local_browser_url": lambda u: "/cached" + u}
    exec(compile(ast.Module(body=nodes, type_ignores=[]), "synthetic-cache", "exec"), scope)
    state = {"playlist": [
        {"content": {"content_type": "web", "url": None, "web_url": ORIGIN + "/"}},
        {"content": {"content_type": "image", "url": "/media/uploads/a.png", "pages": []}},
    ]}
    assert scope["collect_urls"](state) == {"/media/uploads/a.png"}
    rewritten = scope["rewrite_urls_to_local"](state)["playlist"]
    assert rewritten[0]["content"]["url"] is None and rewritten[0]["content"]["web_url"] == ORIGIN + "/"
    assert rewritten[1]["content"]["url"] == "/cached/media/uploads/a.png"


# ---------------------------------------------------------------- web_direct capability gate

def test_web_requirement_classification(web_ds):
    assert web_ds.WEB_MIN_PLAYER == "3.3.0-rc.1" and web_ds.WEB_DIRECT_CAPABILITY == "web_direct"
    assert not hasattr(web_ds, "WEB_DIRECT_MIN_PLAYER"), "nenhum limiar de versão para URL sem contingência"
    fallback = {"items": [{"content_type": "web", "filename": "uploads/f.png"}]}
    direct = {"items": [{"content_type": "web", "filename": ""}, {"content_type": "web", "filename": "uploads/f.png"}]}
    media = {"items": [{"content_type": "image", "filename": "uploads/a.png"}, {"content_type": "video", "filename": "uploads/v.mp4"}]}
    assert web_ds.web_requirement(fallback) == "fallback"
    assert web_ds.web_requirement(direct) == "direct"
    assert web_ds.web_requirement(media) is None and web_ds.web_requirement({}) is None


def test_heartbeat_endpoint_records_capability(web_ds):
    device = TestClient(web_ds.app)
    base = {"tv_id": "TV-B", "player_version": "3.4.0-test.2", "sync_status": "ok", "browser_running": True}
    assert device.post("/api/tv/heartbeat", json=base, headers=DEVICE_B).status_code == 200
    conn = web_ds.get_db()
    assert web_ds.tv_capabilities(conn, "TV-B") == set()
    conn.close()
    assert device.post("/api/tv/heartbeat", json={**base, "capabilities": ["web_direct"]}, headers=DEVICE_B).status_code == 200
    conn = web_ds.get_db()
    assert web_ds.tv_capabilities(conn, "TV-B") == {"web_direct"}
    conn.close()
    # A heartbeat with a wrong token is rejected and does not grant anything.
    other = {**base, "tv_id": "TV-A", "capabilities": ["web_direct"], "player_version": "x"}
    assert device.post("/api/tv/heartbeat", json=other, headers={"Authorization": "Bearer wrong"}).status_code == 401


def test_old_ab_player_with_fallback_allowed(web_ds):
    client = admin(web_ds)
    report(web_ds, "TV-A", AB_WITHOUT_CAPABILITY)
    assert save_web(client, web_ds, fallback_id=web_ds._test_ids["active"]).status_code == 303
    pid = add_items(web_ds, web_row(web_ds)["id"])
    assert client.get(f"/api/playlist/{pid}/publish-summary").status_code == 200
    assert publish(client, web_ds, pid).status_code == 303
    payload = TestClient(web_ds.app).get("/api/player/TV-A", headers=DEVICE)
    assert payload.status_code == 200, payload.text
    assert payload.json()["playlist"][0]["content"]["url"].startswith("/media/uploads/")


@pytest.mark.parametrize("version", [AB_WITHOUT_CAPABILITY, "3.4.0-ab.3", "3.4.0-ab.99", "9.9.9", "3.3.0-rc.6", OLD_RC])
def test_higher_version_without_capability_is_blocked(web_ds, version):
    """Regression: a version number (old A/B ab.2/ab.3, the old rc.6 package, any
    higher number) never grants URL-without-fallback playback."""
    client = admin(web_ds)
    report(web_ds, "TV-A", version)
    assert save_web(client, web_ds).status_code == 303
    pid = add_items(web_ds, web_row(web_ds)["id"])
    for response in (client.get(f"/api/playlist/{pid}/publish-summary"), publish(client, web_ds, pid)):
        assert response.status_code == 409, version
        detail = response.json()["detail"]
        assert "TV-A" in detail and version in detail and "web_direct" in detail
        assert "contingência" in detail and "atualize o Player" in detail
    conn = web_ds.get_db()
    assert conn.execute("SELECT snapshot_json FROM playlist_publications WHERE playlist_id=?", (pid,)).fetchone()[0].count('"web"') == 0, \
        "a publicação anterior (sem web) permanece"
    conn.close()


def test_capability_allows_direct_url_regardless_of_version(web_ds):
    client = admin(web_ds)
    assert save_web(client, web_ds).status_code == 303
    pid = add_items(web_ds, web_row(web_ds)["id"])
    assert publish(client, web_ds, pid).status_code == 303
    device = TestClient(web_ds.app)
    assert device.get("/api/player/TV-A", headers=DEVICE).status_code == 200
    report(web_ds, "TV-A", "3.4.0", ["web_direct"])            # final production version
    assert device.get("/api/player/TV-A", headers=DEVICE).status_code == 200


@pytest.mark.parametrize("telemetry", [
    None,                                                     # never sent a heartbeat
    {"capabilities": "web_direct"},                           # not a list
    {"capabilities": ["WEB_DIRECT"]},                         # malformed identifier
    {"capabilities": ["web_direct"], "player_version": "3.4.0-other"},  # stale/inconsistent heartbeat
])
def test_unknown_or_inconsistent_capability_is_incompatible(web_ds, telemetry):
    client = admin(web_ds)
    conn = web_ds.get_db()
    if telemetry is None:
        conn.execute("DELETE FROM tv_runtime_status WHERE tv_id='TV-A'")
        conn.execute("UPDATE tvs SET player_version=NULL WHERE tv_id='TV-A'")
    else:
        payload = {"player_version": DIRECT_PLAYER, **telemetry}
        conn.execute("UPDATE tv_runtime_status SET payload_json=? WHERE tv_id='TV-A'", (json.dumps(payload),))
    conn.commit(); conn.close()
    assert save_web(client, web_ds).status_code == 303
    pid = add_items(web_ds, web_row(web_ds)["id"])
    response = publish(client, web_ds, pid)
    assert response.status_code == 409
    if telemetry is None:
        assert "desconhecido, sem heartbeat" in response.json()["detail"]


def test_shared_playlist_blocked_by_player_without_capability(web_ds):
    client = admin(web_ds)
    assert save_web(client, web_ds).status_code == 303
    pid = add_items(web_ds, web_row(web_ds)["id"])
    assign(web_ds, "TV-B", pid)                     # TV-A (web_direct) and TV-B (ab.2) share the playlist
    response = publish(client, web_ds, pid)
    assert response.status_code == 409 and "TV-B" in response.json()["detail"] and "TV-A" not in response.json()["detail"]
    assert save_web(client, web_ds, content_id=web_row(web_ds)["id"], fallback_id=web_ds._test_ids["active"]).status_code == 303
    assert publish(client, web_ds, pid).status_code == 303
    for tv, headers in (("TV-A", DEVICE), ("TV-B", DEVICE_B)):
        assert TestClient(web_ds.app).get(f"/api/player/{tv}", headers=headers).status_code == 200


def test_assignment_and_schedule_require_capability(web_ds):
    client = admin(web_ds)
    assert save_web(client, web_ds).status_code == 303
    pid = add_items(web_ds, web_row(web_ds)["id"])
    assert publish(client, web_ds, pid).status_code == 303   # only TV-A (web_direct) uses it
    assigned = client.post("/admin/tv/TV-B/playlist", data={"playlist_id": pid}, headers=csrf(client, web_ds), follow_redirects=False)
    assert assigned.status_code == 409 and "TV-B" in assigned.json()["detail"]
    scheduled = client.post("/admin/schedule", data={"tv_id": "TV-B", "playlist_id": pid, "day_of_week": 0,
                            "start_time": "08:00", "end_time": "09:00"}, headers=csrf(client, web_ds), follow_redirects=False)
    assert scheduled.status_code == 409 and "web_direct" in scheduled.json()["detail"]
    conn = web_ds.get_db()
    schedule_id = conn.execute("INSERT INTO schedules(tv_id,playlist_id,day_of_week,start_time,end_time,enabled,created_at) "
                               "VALUES('TV-B',?,1,'10:00','11:00',0,1)", (pid,)).lastrowid
    conn.commit(); conn.close()
    toggled = client.post(f"/admin/schedule/{schedule_id}/toggle", headers=csrf(client, web_ds), follow_redirects=False)
    assert toggled.status_code == 409
    report(web_ds, "TV-B", "3.4.0-test.2", ["web_direct"])
    assert client.post("/admin/tv/TV-B/playlist", data={"playlist_id": pid}, headers=csrf(client, web_ds),
                       follow_redirects=False).status_code == 303


def test_delivery_refused_after_capability_lost(web_ds):
    client = admin(web_ds)
    assert save_web(client, web_ds).status_code == 303
    pid = add_items(web_ds, web_row(web_ds)["id"])
    assert publish(client, web_ds, pid).status_code == 303
    device = TestClient(web_ds.app)
    assert device.get("/api/player/TV-A", headers=DEVICE).status_code == 200
    report(web_ds, "TV-A", AB_WITHOUT_CAPABILITY)     # rollback to ab.2: heartbeat without capability
    refused = device.get("/api/player/TV-A", headers=DEVICE)
    assert refused.status_code == 409 and "web_direct" in refused.json()["detail"]
    report(web_ds, "TV-A", DIRECT_PLAYER, ["web_direct"])
    assert device.get("/api/player/TV-A", headers=DEVICE).status_code == 200


def register_ab_release(ds, tmp_path, version, *, with_capability):
    """Signed synthetic ab-1 release built from the real runtime source."""
    import ab_support as sup
    from player.ab import package as abpkg
    from release_fixtures import sign_bytes
    source = sup.release_source(tmp_path / f"src-{version}-{with_capability}", version)
    if not with_capability:
        player = source / "local_player.py"
        text = player.read_text(encoding="utf-8")
        player.write_text(text.replace('PLAYER_CAPABILITIES = ("web_direct",)', "PLAYER_CAPABILITIES = ()"), encoding="utf-8")
    filename = f"player-{version}.zip"
    package = ds.RELEASE_DIR / filename
    sha = abpkg.build_package(source, package, version)
    Path(str(package) + ".sig").write_bytes(sign_bytes(package.read_bytes()))
    conn = ds.get_db()
    release_id = conn.execute("INSERT INTO player_releases(version,channel,filename,sha256,size_bytes,status,created_at) "
                              "VALUES(?,'lab',?,?,?,'approved',1)", (version, filename, sha, package.stat().st_size)).lastrowid
    conn.commit(); conn.close()
    return release_id


def test_release_without_capability_blocked_for_url_without_fallback(web_ds, tmp_path):
    client = admin(web_ds)
    no_cap = register_ab_release(web_ds, tmp_path, "3.4.0-ab.90", with_capability=False)
    with_cap = register_ab_release(web_ds, tmp_path, "3.4.0-ab.91", with_capability=True)
    assert save_web(client, web_ds).status_code == 303
    web = web_row(web_ds)
    pid = add_items(web_ds, web["id"])
    assert publish(client, web_ds, pid).status_code == 303
    deploy = lambda rid: client.post(f"/releases/{rid}/deploy", data={"tv_ids": ["TV-A"]},
                                     headers=csrf(client, web_ds), follow_redirects=False)
    blocked = deploy(no_cap)
    assert blocked.status_code == 409, blocked.text
    detail = blocked.json()["detail"]
    assert "TV-A" in detail and "3.4.0-ab.90" in detail and "web_direct" in detail and "contingência" in detail
    single = client.post("/players/TV-A/command", data={"command": "update_player", "release_id": no_cap},
                         headers=csrf(client, web_ds), follow_redirects=False)
    assert single.status_code == 409, "o comando individual usa a mesma proteção"
    assert deploy(with_cap).status_code == 303, "release com web_direct no manifest assinado"
    # With a fallback, the release without the capability remains installable.
    assert save_web(client, web_ds, content_id=web["id"], fallback_id=web_ds._test_ids["active"]).status_code == 303
    assert publish(client, web_ds, pid).status_code == 303
    assert deploy(no_cap).status_code == 303
