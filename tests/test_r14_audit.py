"""R14: every editorial/operational mutation leaves an audit_log row with who,
when, what and on which resource. Synthetic isolated database (``ds`` fixture)."""
import time

from fastapi.testclient import TestClient

from test_security_hardening import ds, login, csrf  # noqa: F401  (fixture re-export)

DEVICE = {"Authorization": "Bearer token-a"}


def admin(ds):
    client = TestClient(ds.app)
    assert login(client, ds, "admin", "synthetic-admin-password").status_code == 303
    return client


def audit(ds, since):
    conn = ds.get_db()
    try:
        return [dict(r) for r in conn.execute(
            "SELECT created_at, username, action, target_type, target_id, detail FROM audit_log "
            "WHERE created_at >= ? ORDER BY id", (since,))]
    finally:
        conn.close()


def post(client, ds, url, data=None):
    response = client.post(url, data=data or {}, headers=csrf(client, ds), follow_redirects=False)
    assert response.status_code in {200, 303}, (url, response.status_code, response.text[:300])
    return response


def test_editorial_mutations_are_audited(ds):
    client = admin(ds)
    since = time.time() - 1
    post(client, ds, "/admin/tv", {"tv_id": "TV-AUD", "name": "Auditoria", "location": "LAB"})
    post(client, ds, "/admin/playlist", {"name": "Playlist auditada"})
    conn = ds.get_db()
    pid = conn.execute("SELECT id FROM playlists WHERE name='Playlist auditada'").fetchone()[0]
    conn.close()
    active = ds._test_ids["active"]
    post(client, ds, f"/admin/playlist/{pid}/item", {"content_id": active, "duration_sec": 12})
    post(client, ds, f"/admin/playlist/{pid}/publish")
    post(client, ds, "/admin/tv/TV-AUD/playlist", {"playlist_id": pid})
    post(client, ds, "/admin/schedule", {"tv_id": "TV-AUD", "playlist_id": pid, "day_of_week": 2,
                                         "start_time": "08:00", "end_time": "09:00"})
    conn = ds.get_db()
    schedule_id = conn.execute("SELECT id FROM schedules WHERE tv_id='TV-AUD'").fetchone()[0]
    conn.close()
    post(client, ds, f"/admin/schedule/{schedule_id}/toggle")
    post(client, ds, f"/admin/schedule/{schedule_id}/delete")
    post(client, ds, f"/admin/content/{active}/rename", {"name": "Imagem renomeada"})

    rows = audit(ds, since)
    by_action = {}
    for row in rows:
        by_action.setdefault(row["action"], []).append(row)
    for action in ("tv.create", "playlist.create", "playlist.item_add", "playlist.publish", "tv.assign_playlist",
                   "schedule.create", "schedule.toggle", "schedule.delete", "content.rename"):
        assert action in by_action, (action, sorted(by_action))
        row = by_action[action][-1]
        assert row["username"] == "admin" and row["created_at"] >= since and row["target_id"], row
    assert by_action["playlist.publish"][-1]["target_id"] == str(pid)
    assert "versão=" in by_action["playlist.publish"][-1]["detail"]
    assert by_action["tv.assign_playlist"][-1]["target_id"] == "TV-AUD"
    assert by_action["schedule.toggle"][-1]["target_id"] == str(schedule_id)


def test_content_archive_is_audited(ds):
    client = admin(ds)
    since = time.time() - 1
    conn = ds.get_db()
    free = conn.execute("INSERT INTO contents(name,filename,content_type,created_at,owner_user_id) "
                        "VALUES('livre','uploads/active.png','image',1,1)").lastrowid
    conn.commit(); conn.close()
    post(client, ds, "/admin/content/delete", {"content_id": free})
    actions = [(r["action"], r["target_id"]) for r in audit(ds, since)]
    assert ("content.archive", str(free)) in actions


def test_device_command_result_and_sync_transitions_are_audited(ds):
    since = time.time() - 1
    conn = ds.get_db()
    command_id = conn.execute("INSERT INTO player_commands(tv_id, command, args_json, status, created_at) "
                              "VALUES('TV-A','update_player','{}','dispatched',?)", (time.time(),)).lastrowid
    conn.commit(); conn.close()
    device = TestClient(ds.app)
    ack = device.post(f"/api/player/TV-A/commands/{command_id}/ack", json={"status": "failed", "message": "ROLLED_BACK"},
                      headers=DEVICE)
    assert ack.status_code == 200, ack.text
    base = {"tv_id": "TV-A", "player_version": "3.4.0-test.1", "browser_running": True}
    for status, error in (("ok", ""), ("offline", "servidor indisponível"), ("offline", "servidor indisponível"), ("ok", "")):
        assert device.post("/api/tv/heartbeat", json={**base, "sync_status": status, "last_error": error},
                           headers=DEVICE).status_code == 200
    rows = audit(ds, since)
    actions = [r["action"] for r in rows]
    result = next(r for r in rows if r["action"] == "device.command_failed")
    assert result["target_id"] == "TV-A" and "update_player" in result["detail"] and "ROLLED_BACK" in result["detail"]
    assert actions.count("device.sync_error") == 1, "somente a transição é registrada, não cada heartbeat"
    assert actions.count("device.sync_recovered") == 1
    assert "device-token" not in " ".join(r["detail"] for r in rows) and "token-a" not in " ".join(r["detail"] for r in rows)
