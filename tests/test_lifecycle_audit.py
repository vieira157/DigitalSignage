"""Regression of observed lifecycle defects; real crypto, simulated systemd adapter."""
import json
from pathlib import Path
from types import SimpleNamespace
import pytest
from fastapi.testclient import TestClient
from test_security_hardening import ds, login, csrf
from test_provisioning_candidate import provision_page
from release_fixtures import sign_bytes, seed_release
from test_player_release import engine, lab, package, inventory


def admin(ds):
    client=TestClient(ds.app)
    login(client,ds,"admin","synthetic-admin-password")
    return client


@pytest.mark.parametrize("fault",["missing","wrong","zip-tamper","version","production-channel"])
def test_upload_rejects_invalid_release_before_registration(ds,tmp_path,fault):
    client=admin(ds)
    source=Path(__file__).resolve().parents[1]/"player"
    archive=tmp_path/"candidate.zip"
    engine.build(source,archive)
    data=archive.read_bytes(); signature=sign_bytes(data)
    version=json.loads((source/"manifest.json").read_text(encoding="utf-8"))["version"]
    if fault=="wrong": signature=sign_bytes(b"another ZIP")
    if fault=="zip-tamper": data+=b"tampered"
    files={"package":("release.zip",data,"application/zip")}
    if fault!="missing": files["signature"]=("release.sig",signature,"application/octet-stream")
    response=client.post("/releases",data={"version":"9.9.9" if fault=="version" else version,"channel":"production" if fault=="production-channel" else "lab"},files=files,headers=csrf(client,ds),follow_redirects=False)
    assert response.status_code==400
    with ds.get_db() as conn: assert conn.execute("SELECT COUNT(*) FROM player_releases").fetchone()[0]==0


def test_corruption_blocks_approval_recommendation_download_then_audited_repair(ds):
    identity=seed_release(ds)
    signature=ds.RELEASE_DIR/"seed.zip.sig"
    valid=signature.read_bytes(); signature.write_bytes(b"wrong")
    client=admin(ds)
    assert client.post(f"/releases/{identity}/approve",headers=csrf(client,ds)).status_code==409
    assert client.post(f"/releases/{identity}/promote",headers=csrf(client,ds)).status_code==409
    assert TestClient(ds.app).get("/api/player/TV-A/release/seed.zip",headers={"Authorization":"Bearer token-a"}).status_code==409
    bad=client.post(f"/releases/{identity}/signature",files={"signature":("bad.sig",b"invalid")},headers=csrf(client,ds))
    assert bad.status_code==400 and signature.read_bytes()==b"wrong"
    repaired=client.post(f"/releases/{identity}/signature",files={"signature":("good.sig",valid)},headers=csrf(client,ds),follow_redirects=False)
    assert repaired.status_code==303
    assert list(ds.RELEASE_DIR.glob("seed.zip.sig.evidence-*"))[0].read_bytes()==b"wrong"
    with ds.get_db() as conn:
        assert conn.execute("SELECT status FROM player_releases").fetchone()[0]=="draft"
        actions={r[0] for r in conn.execute("SELECT action FROM audit_log")}
        assert {"release.validation_rejected","release.repair_rejected","release.signature_repaired"}<=actions
    assert client.post(f"/releases/{identity}/promote",headers=csrf(client,ds)).status_code==409
    assert client.post(f"/releases/{identity}/approve",headers=csrf(client,ds),follow_redirects=False).status_code==303
    assert client.post(f"/releases/{identity}/promote",headers=csrf(client,ds),follow_redirects=False).status_code==303


@pytest.mark.parametrize("fault",["signature","architecture","no-release"])
def test_rejected_preprovision_preserves_code_and_old_token(ds,fault):
    if fault!="no-release": seed_release(ds)
    if fault=="signature": (ds.RELEASE_DIR/"seed.zip.sig").write_bytes(b"bad")
    client=admin(ds); _,code=provision_page(client,ds)
    response=client.post("/api/player/provision",json={"tv_id":"TV-A","code":code,"lab_http":True,"architecture":"sparc" if fault=="architecture" else "x86_64","python_version":"3.11"})
    assert response.status_code==409
    with ds.get_db() as conn:
        row=conn.execute("SELECT provision_code_hash,device_token_hash FROM tvs WHERE tv_id='TV-A'").fetchone()
        assert row[0]==ds.hash_token(code) and row[1]==ds.hash_token("token-a")


def test_installation_error_and_new_admin_attempt_without_code_reuse(ds):
    seed_release(ds)
    client=admin(ds); _,code=provision_page(client,ds)
    body={"tv_id":"TV-A","code":code,"lab_http":True,"architecture":"x86_64","python_version":"3.11"}
    token=client.post("/api/player/provision",json=body).json()["device_token"]
    device=TestClient(ds.app); auth={"Authorization":"Bearer "+token}
    assert device.post("/api/player/TV-A/installation",headers=auth,json={"state":"failed","error":"INSTALL_DEPLOY"}).status_code==200
    page=client.get("/players/TV-A")
    assert "INSTALL_DEPLOY" in page.text and "failed" in page.text and token not in page.text
    assert client.post("/api/player/provision",json=body).status_code==401
    _,new_code=provision_page(client,ds)
    assert new_code!=code
    with ds.get_db() as conn:
        assert conn.execute("SELECT installation_state FROM tvs WHERE tv_id='TV-A'").fetchone()[0]=="code_ready"


def test_missing_unit_is_structured_absence_not_localized_stderr(monkeypatch):
    service=engine.SystemServices("lab",1000,"http://127.0.0.1:8765/health")
    calls=[]
    def command(scope,*args,**kwargs):
        calls.append(args)
        return SimpleNamespace(returncode=0,stdout="252\n",stderr="") if "--property=Version" in args else SimpleNamespace(returncode=1,stdout="LoadState=not-found\nActiveState=inactive\nUnitFileState=\n",stderr="Failed to get unit file state: No such file or directory")
    monkeypatch.setattr(service,"command",command)
    assert service.unit_state("user","digital-signage-player.service")==("not-found","inactive")
    service.stop([{"scope":"user","name":"digital-signage-player.service"}])
    assert not any("stop" in args or "is-enabled" in args for args in calls)


@pytest.mark.parametrize("scope",["user","system"])
def test_bus_missing_is_never_unit_absence(monkeypatch,scope):
    service=engine.SystemServices("lab",1000,"")
    monkeypatch.setattr(service,"command",lambda *a,**kw:SimpleNamespace(returncode=1,stdout="",stderr="Failed to connect to bus: No such file or directory"))
    with pytest.raises(RuntimeError,match="SYS_MANAGER"): service.unit_state(scope,"digital-signage-player.service")


def test_clean_transaction_failure_recovers_empty_state_and_can_retry(lab,tmp_path):
    source,env,layout,services=lab
    _,payload,_,_=package(source,tmp_path)
    services.failure="health"
    backup=tmp_path/"failed-install"
    with pytest.raises(RuntimeError,match="rollback complete"):
        engine.deployment(payload,layout,services,backup,env)
    journal=json.loads((backup/"transaction.json").read_text())
    assert journal["state"]=="rolled_back" and journal["previous_version"] is None
    engine.verify_restored(journal,layout)
    assert engine.resume_pending(tmp_path,layout,services) is False
    assert engine.deployment(payload,layout,services,tmp_path/"retry",env)


def test_clean_preapply_failure_aborts_before_creating_journal(lab,tmp_path,monkeypatch):
    source,env,layout,services=lab
    _,payload,_,_=package(source,tmp_path)
    monkeypatch.setattr(services,"snapshot",lambda units:(_ for _ in ()).throw(RuntimeError("SYS_MANAGER")))
    with pytest.raises(RuntimeError,match="SYS_MANAGER"):
        engine.deployment(payload,layout,services,tmp_path/"no-journal",env)
    assert not (tmp_path/"no-journal").exists() and not layout.player.exists()


def test_expired_code_never_emits_token_or_leaks_secret(ds):
    client=admin(ds); _,code=provision_page(client,ds)
    with ds.get_db() as conn:
        conn.execute("UPDATE tvs SET provision_code_expires_at=1 WHERE tv_id='TV-A'")
        conn.commit()
    response=client.post("/api/player/provision",json={"tv_id":"TV-A","code":code,"lab_http":True})
    assert response.status_code==401 and "PROV_CODE" in response.text
    assert code not in response.text and "device_token" not in response.text


def test_truncated_download_rejected_before_live_mutation(lab,tmp_path):
    source,env,layout,services=lab
    archive,payload,sha,version=package(source,tmp_path)
    archive.write_bytes(archive.read_bytes()[:512])
    with pytest.raises(ValueError,match="SHA-256"):
        engine.unpack(archive,tmp_path/"truncated",sha,version)
    assert not layout.player.exists() and not services.calls


def test_empty_recovered_install_is_not_claimed_bootable(lab,tmp_path):
    source,env,layout,services=lab
    _,payload,_,_=package(source,tmp_path)
    services.failure="health"
    root=tmp_path/"transactions"
    with pytest.raises(RuntimeError,match="rollback complete"):
        engine.deployment(payload,layout,services,root/"initial",env)
    with pytest.raises(engine.RollbackError,match="TX_EMPTY_RECOVERED"):
        engine.boot_recover(root,layout,services)
    assert engine.resume_pending(root,layout,services) is False
