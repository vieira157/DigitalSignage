"""Isolated panel/provisioning regressions; no installer or remote device is used."""
import html
import re

from fastapi.testclient import TestClient
from test_security_hardening import ds, login, csrf


def provision_page(client, ds):
    login(client, ds, "admin", "synthetic-admin-password")
    response = client.post("/players/TV-A/provision-code", headers=csrf(client, ds))
    assert response.status_code == 200
    code = re.search(r'<div class="code">([^<]+)</div>', response.text).group(1)
    return response, code


def test_http_panel_does_not_offer_rejected_installer(ds,monkeypatch):
    monkeypatch.setattr(ds,"LAB_HTTP_ENABLED",False)
    client=TestClient(ds.app, base_url="http://testserver")
    login(client,ds,"admin","synthetic-admin-password")
    response=client.post("/api/player/provision",json={"tv_id":"TV-A","code":"synthetic","lab_http":True})
    assert response.status_code==403 and "TRANSPORT_TLS" in response.text


def test_https_panel_command_uses_interactive_code_and_verified_download(ds,monkeypatch):
    monkeypatch.setattr(ds,"PLAYER_SERVER_BASE","https://lab.invalid")
    response, code = provision_page(TestClient(ds.app, base_url="https://lab.invalid"), ds)
    command = html.unescape(re.search(r'id="installCommand">([^<]+)</div>', response.text).group(1))
    # A/B kit installer: local script, local signed package/key, fingerprint out of band.
    assert command.startswith("bash ./bootstrap/install_player.sh ")
    assert "--server https://lab.invalid" in command and "--tv-id TV-A" in command
    assert "--release-key-fingerprint FINGERPRINT_RECEBIDO_FORA_DE_BANDA" in command
    assert "--package PACOTE.zip --signature PACOTE.zip.sig" in command
    assert code not in command and "--code" not in command and "--http" not in command and "--lab-http" not in command
    assert "curl" not in command and "| bash" not in command and "--insecure" not in command and " -k" not in command


def queued_update(ds, tv="TV-A", status="pending"):
    with ds.get_db() as conn:
        release = conn.execute("INSERT INTO player_releases(version,channel,filename,sha256,size_bytes,status,created_at) VALUES('test','lab','test.zip','abc',1,'approved',1)").lastrowid
        command = ds.enqueue_player_command(conn, None, tv, "update_player", {})
        conn.execute("UPDATE player_commands SET status=? WHERE id=?", (status, command))
        conn.execute("INSERT INTO player_update_jobs(release_id,tv_id,command_id,status,created_at) VALUES(?,?,?,'queued',1)", (release,tv,command))
    return command


def test_ack_cannot_change_another_tv_update_job(ds):
    command = queued_update(ds, "TV-B")
    response = TestClient(ds.app).post(f"/api/player/TV-A/commands/{command}/ack",
        headers={"Authorization":"Bearer token-a"}, json={"status":"done"})
    assert response.status_code == 404
    with ds.get_db() as conn:
        assert conn.execute("SELECT status FROM player_update_jobs WHERE command_id=?", (command,)).fetchone()[0] == "queued"


def test_reprovision_invalidates_old_token_commands_and_late_ack(ds):
    __import__("release_fixtures").seed_release(ds)
    command = queued_update(ds, status="running")
    client = TestClient(ds.app, base_url="https://lab.invalid")
    _, code = provision_page(client, ds)
    response = client.post("/api/player/provision", json={"tv_id":"TV-A","code":code,"architecture":"x86_64","python_version":"3.11"})
    assert response.status_code == 200
    new_auth = {"Authorization":"Bearer " + response.json()["device_token"]}
    device = TestClient(ds.app)
    assert device.get("/api/player/TV-A/commands", headers={"Authorization":"Bearer token-a"}).status_code == 401
    assert device.get("/api/player/TV-A/commands", headers=new_auth).json()["commands"] == []
    assert device.post(f"/api/player/TV-A/commands/{command}/ack", headers=new_auth, json={"status":"done"}).status_code == 409
    assert client.post("/api/player/provision", json={"tv_id":"TV-A","code":code,"architecture":"x86_64","python_version":"3.11"}).status_code == 401
    with ds.get_db() as conn:
        assert conn.execute("SELECT status FROM player_commands WHERE id=?", (command,)).fetchone()[0] == "failed"
        assert conn.execute("SELECT status FROM player_update_jobs WHERE command_id=?", (command,)).fetchone()[0] == "failed"
