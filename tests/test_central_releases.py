"""Central authorization is explicit, authenticated, and limited to compatible TVs."""
import json
from pathlib import Path

from fastapi.testclient import TestClient
from test_security_hardening import ds, login, csrf
from player.player_release import build


def test_candidate_approval_group_pull_and_ack(ds):
    client = TestClient(ds.app)
    login(client, ds, "admin", "synthetic-admin-password")
    package = ds.UPLOAD_TEMP_DIR / "candidate.zip"
    source = Path(__file__).resolve().parents[1] / "player"
    version = json.loads((source / "manifest.json").read_text(encoding="utf-8"))["version"]
    build(source, package)
    response = client.post("/releases", data={"version":version,"channel":"lab"},
        files={"package":("candidate.zip",package.read_bytes(),"application/zip"),"signature":("release.sig",__import__("release_fixtures").sign_bytes(package.read_bytes()),"application/octet-stream")}, headers=csrf(client,ds), follow_redirects=False)
    assert response.status_code == 303, response.text
    conn = ds.get_db()
    release = conn.execute("SELECT * FROM player_releases WHERE version=?", (version,)).fetchone()
    assert release["status"] == "draft"
    assert conn.execute("SELECT COUNT(*) FROM player_commands").fetchone()[0] == 0
    for tv in ("TV-A","TV-B"):
        conn.execute("INSERT OR REPLACE INTO tv_runtime_status(tv_id,updated_at,payload_json) VALUES(?,1,?)",
            (tv,json.dumps({"architecture":"x86_64","python_version":"3.11.2"})))
    conn.commit();conn.close()
    endpoint = f"/releases/{release['id']}/deploy"
    assert client.post(endpoint,data={"tv_ids":["TV-A"]},headers=csrf(client,ds)).status_code == 409
    assert client.post(f"/releases/{release['id']}/approve",headers=csrf(client,ds),follow_redirects=False).status_code == 303
    assert client.post(endpoint,data={"tv_ids":["TV-A"]},headers=csrf(client,ds),follow_redirects=False).status_code == 303
    device = TestClient(ds.app)
    a = device.get("/api/player/TV-A/commands",headers={"Authorization":"Bearer token-a"})
    b = device.get("/api/player/TV-B/commands",headers={"Authorization":"Bearer token-b"})
    assert a.status_code == b.status_code == 200
    assert len(a.json()["commands"]) == 1
    assert b.json()["commands"] == []
    command = a.json()["commands"][0]
    result = device.post(f"/api/player/TV-A/commands/{command['id']}/ack",headers={"Authorization":"Bearer token-a"},
                         json={"status":"done","progress":100,"message":"synthetic verified deployment"})
    assert result.status_code == 200
    conn = ds.get_db()
    assert conn.execute("SELECT status FROM player_update_jobs").fetchone()[0] == "completed"
    conn.close()
