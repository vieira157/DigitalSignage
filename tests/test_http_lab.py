"""Explicit HTTP lab policy and panel routing; no external server or device."""
import html
import re

import pytest
from fastapi.testclient import TestClient
from deploy.lab_transport import server_policy, device_base
from test_security_hardening import ds, login, csrf
from test_provisioning_candidate import provision_page


@pytest.mark.parametrize("env", [
    {}, {"DS_ENVIRONMENT":"lab"}, {"DS_ENVIRONMENT":"production", "DS_LAB_ALLOW_HTTP":"0"},
])
def test_http_never_automatically_enabled(env):
    assert server_policy(env)[1] is False


@pytest.mark.parametrize("env", [
    {"DS_LAB_ALLOW_HTTP":"1"},
    {"DS_ENVIRONMENT":"production","DS_LAB_ALLOW_HTTP":"1"},
    {"DS_ENVIRONMENT":"prod","DS_LAB_ALLOW_HTTP":"1"},
    {"DS_ENVIRONMENT":"lab","DS_LAB_ALLOW_HTTP":"true"},
    {"DS_ENVIRONMENT":"lab","DS_LAB_ALLOW_HTTP":"1"},
    {"DS_PLAYER_SERVER_BASE":"http://lab.invalid:18082"},
])
def test_invalid_or_production_configuration_refused(env):
    with pytest.raises(ValueError):
        server_policy(env)


@pytest.mark.parametrize("base", ["http://127.0.0.1:28082", "http://localhost:28082", "http://0.0.0.0:18082",
    "http://127.1.2.3:18082", "http://user:password@lab.invalid", "http://lab.invalid/path", "http://lab.invalid/?token=x"])
def test_tunnel_and_unsafe_device_addresses_refused(base):
    with pytest.raises(ValueError):
        device_base(base)


def enable_lab(ds, monkeypatch):
    monkeypatch.setattr(ds,"LAB_HTTP_ENABLED",True)
    monkeypatch.setattr(ds,"DEPLOYMENT_ENVIRONMENT","lab")
    monkeypatch.setattr(ds,"PLAYER_SERVER_BASE","http://192.0.2.20:18082")
    monkeypatch.setitem(ds.templates.env.globals,"lab_environment",True)
    monkeypatch.setitem(ds.templates.env.globals,"lab_http_enabled",True)


def test_lab_command_uses_device_address_not_browser_tunnel(ds, monkeypatch):
    assert server_policy({"DS_ENVIRONMENT":"lab","DS_LAB_ALLOW_HTTP":"1","DS_PLAYER_SERVER_BASE":"http://192.0.2.20:18082"}) == ("lab",True,"http://192.0.2.20:18082")
    enable_lab(ds,monkeypatch)
    response, code = provision_page(TestClient(ds.app,base_url="http://127.0.0.1:28082"),ds)
    command=html.unescape(re.search(r'id="installCommand">([^<]+)</div>',response.text).group(1))
    assert "LABORATÓRIO" in response.text
    assert "--server http://192.0.2.20:18082" in command and "--lab-http" in command
    assert "127.0.0.1:28082" not in response.text
    assert code not in command and "--code" not in command and "curl" not in command
    assert "DS_ENVIRONMENT=lab" in response.text
    assert TestClient(ds.app).get("/health").json()["lab_http_enabled"] is True


def test_tunnel_without_device_address_never_advertised(ds,monkeypatch):
    monkeypatch.setattr(ds,"PLAYER_SERVER_BASE","")
    response,_=provision_page(TestClient(ds.app,base_url="http://127.0.0.1:28082"),ds)
    assert 'id="installCommand"' not in response.text
    assert "127.0.0.1:28082" not in response.text
    assert "DS_PLAYER_SERVER_BASE" in response.text


@pytest.mark.parametrize("enabled,flag,allowed", [(False,False,False),(False,True,False),(True,False,False),(True,"true",False),(True,True,True)])
def test_provision_requires_both_authorizations_without_consuming_rejected_code(ds,monkeypatch,enabled,flag,allowed):
    monkeypatch.setattr(ds,"LAB_HTTP_ENABLED",enabled)
    if enabled:
        enable_lab(ds,monkeypatch)
    if allowed: __import__("release_fixtures").seed_release(ds)
    client=TestClient(ds.app,base_url="https://testserver")
    _,code=provision_page(client,ds)
    response=client.post("http://testserver/api/player/provision",json={"tv_id":"TV-A","code":code,"lab_http":flag,"architecture":"x86_64","python_version":"3.11"})
    assert response.status_code == (200 if allowed else 403)
    with ds.get_db() as conn:
        row=conn.execute("SELECT provision_code_hash,device_token_hash FROM tvs WHERE tv_id='TV-A'").fetchone()
        if not allowed:
            assert row[0] == ds.hash_token(code) and row[1] == ds.hash_token("token-a")
        else:
            assert row[0] is None and row[1] == ds.hash_token(response.json()["device_token"])
    if allowed:
        assert client.post("/api/player/provision",json={"tv_id":"TV-A","code":code,"lab_http":True,"architecture":"x86_64","python_version":"3.11"}).status_code==401


def test_explicit_lab_flag_refused_in_production_even_over_https(ds,monkeypatch):
    monkeypatch.setattr(ds,"LAB_HTTP_ENABLED",False)
    client=TestClient(ds.app,base_url="https://lab.invalid")
    _,code=provision_page(client,ds)
    assert client.post("/api/player/provision",json={"tv_id":"TV-A","code":code,"lab_http":True,"architecture":"x86_64","python_version":"3.11"}).status_code==403


def test_production_conflict_aborts_startup_before_database(tmp_path):
    import os
    from pathlib import Path
    import subprocess
    import sys
    root=Path(__file__).resolve().parents[1]
    env={k:v for k,v in os.environ.items() if not k.startswith("DS_")}
    env.update(DS_ENVIRONMENT="production",DS_LAB_ALLOW_HTTP="1",DS_DB_FILE=str(tmp_path/"unused/db.sqlite"))
    result=subprocess.run([sys.executable,"-c","import app"],cwd=root,env=env,capture_output=True,timeout=20)
    assert result.returncode != 0 and b"forbidden in production" in result.stderr
    assert not (tmp_path/"unused").exists()


def test_panel_http_install_update_and_rollback_authorization(ds,monkeypatch,tmp_path):
    """Real server routes, synthetic packages; device execution is a separate test."""
    import json
    from pathlib import Path
    import shutil
    from player.player_release import build,catalog
    enable_lab(ds,monkeypatch)
    client=TestClient(ds.app)
    login(client,ds,"admin","synthetic-admin-password")
    root=Path(__file__).resolve().parents[1]
    versions=("3.3.0-rc.2", "3.3.0-rc.3")
    releases={}
    for version in versions:
        source=tmp_path/version
        for entry in catalog(root/"player")["files"]:
            target=source/entry["path"]
            target.parent.mkdir(parents=True,exist_ok=True)
            shutil.copyfile(root/"player"/entry["path"],target)
        metadata=json.loads((source/"manifest.json").read_text(encoding="utf-8"))
        old=metadata["version"]
        metadata["version"]=version
        (source/"manifest.json").write_text(json.dumps(metadata),encoding="utf-8")
        player=source/"local_player.py"
        player.write_text(player.read_text(encoding="utf-8").replace(f'PLAYER_VERSION = "{old}"',f'PLAYER_VERSION = "{version}"'),encoding="utf-8")
        package=tmp_path/(version+".zip")
        build(source,package)
        response=client.post("/releases",data={"version":version,"channel":"lab"},
            files={"package":("release.zip",package.read_bytes(),"application/zip"),"signature":("release.sig",__import__("release_fixtures").sign_bytes(package.read_bytes()),"application/octet-stream")},
            headers=csrf(client,ds),follow_redirects=False)
        assert response.status_code==303
        with ds.get_db() as conn:
            releases[version]=dict(conn.execute("SELECT * FROM player_releases WHERE version=?",(version,)).fetchone())
    initial=releases[versions[0]]
    assert client.post(f"/releases/{initial['id']}/approve",headers=csrf(client,ds),follow_redirects=False).status_code==303
    assert client.post(f"/releases/{initial['id']}/promote",headers=csrf(client,ds),follow_redirects=False).status_code==303
    _,code=provision_page(client,ds)
    provision=client.post("/api/player/provision",json={"tv_id":"TV-A","code":code,"lab_http":True,"architecture":"x86_64","python_version":"3.11"}).json()
    assert provision["release"]["version"]==versions[0] and provision["release"]["signature_url"].endswith(".sig")
    auth={"Authorization":"Bearer "+provision["device_token"]}
    device=TestClient(ds.app)
    for url in (provision["release"]["url"], provision["release"]["signature_url"]):
        assert device.get(url,headers=auth).status_code==200
        assert device.get(url,headers={"Authorization":"Bearer token-b"}).status_code==401
    with ds.get_db() as conn:
        conn.execute("INSERT INTO tv_runtime_status(tv_id,updated_at,payload_json) VALUES('TV-A',1,?)",(json.dumps({"architecture":"x86_64","python_version":"3.11.2"}),))
    for version in (versions[1],versions[0]):
        release=releases[version]
        assert client.post(f"/releases/{release['id']}/approve",headers=csrf(client,ds),follow_redirects=False).status_code==303
        assert client.post(f"/releases/{release['id']}/deploy",data={"tv_ids":["TV-A"]},headers=csrf(client,ds),follow_redirects=False).status_code==303
        commands=device.get("/api/player/TV-A/commands",headers=auth).json()["commands"]
        assert len(commands)==1 and commands[0]["args"]["version"]==version
        assert commands[0]["args"]["signature_url"].endswith(".sig")
        assert device.post(f"/api/player/TV-A/commands/{commands[0]['id']}/ack",headers=auth,json={"status":"done","progress":100}).status_code==200
    with ds.get_db() as conn:
        assert [r[0] for r in conn.execute("SELECT status FROM player_update_jobs ORDER BY id")]==["completed","completed"]
