"""Continuation audit: fail-closed contracts and crash recovery, synthetic only."""
import json
import copy
import ast
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import time
import zipfile
from types import SimpleNamespace
import threading

import pytest

from test_player_release import engine, lab, package, installed, inventory, Services


def test_manifest_requires_restart_policy(lab, tmp_path):
    source, _, _, _ = lab
    data = json.loads((source / "manifest.json").read_text())
    data.pop("restart_required")
    (source / "manifest.json").write_text(json.dumps(data))
    with pytest.raises(ValueError, match="restart_required"):
        engine.build(source, tmp_path / "bad.zip")


def test_update_cannot_replace_existing_identity(lab, tmp_path):
    source, env, layout, services = installed(lab, tmp_path)
    before = inventory(layout)
    env.write_text("DS_SERVER_BASE=http://different.invalid\nDS_TV_ID=OTHER\nDS_DEVICE_TOKEN=changed\n")
    _, payload, _, _ = package(source, tmp_path)
    with pytest.raises(ValueError, match="configuration"):
        engine.deployment(payload, layout, services, tmp_path / "backup", env)
    assert inventory(layout) == before


def test_low_space_prevents_mutation(lab, tmp_path, monkeypatch):
    source, env, layout, services = lab
    _, payload, _, _ = package(source, tmp_path)
    monkeypatch.setattr(engine.shutil, "disk_usage", lambda path: SimpleNamespace(free=0))
    with pytest.raises(OSError, match="space"):
        engine.deployment(payload, layout, services, tmp_path / "backup", env)
    assert inventory(layout) == {}


def test_build_rejects_unlisted_executable(lab, tmp_path):
    source, _, _, _ = lab
    (source / "unreviewed.py").write_text("raise RuntimeError('unreviewed')")
    with pytest.raises(ValueError, match="Uncatalogued"):
        engine.build(source, tmp_path / "bad.zip")


@pytest.mark.parametrize("field,value", [
    ("schema", 99), ("version", "invalid"), ("channel", "nightly"),
    ("status", "unknown"), ("min_server_version", "bad"),
    ("restart_required", False), ("restart_required", "true"), ("target", {}),
])
def test_invalid_manifest_fields_fail_build(lab, tmp_path, field, value):
    source, _, _, _ = lab
    data = json.loads((source / "manifest.json").read_text())
    data[field] = value
    (source / "manifest.json").write_text(json.dumps(data))
    with pytest.raises(ValueError):
        engine.build(source, tmp_path / "bad.zip")


@pytest.mark.parametrize("kind", ["missing", "invalid-json"])
def test_missing_or_invalid_manifest(lab, tmp_path, kind):
    source, _, _, _ = lab
    manifest = source / "manifest.json"
    manifest.unlink() if kind == "missing" else manifest.write_text("{broken")
    with pytest.raises((ValueError, FileNotFoundError)):
        engine.build(source, tmp_path / "bad.zip")


def test_corrupt_zip_is_not_a_package(tmp_path):
    archive = tmp_path / "corrupt.zip"
    archive.write_bytes(b"PK\x03\x04broken")
    with pytest.raises(zipfile.BadZipFile):
        engine.unpack(archive, tmp_path / "staged", engine.digest(archive), "3.2.3-rc.1")


@pytest.mark.parametrize("server,system,machine,python", [
    ("1.0.0", "linux", "aarch64", (3, 10)),
    ("9.0.0", "windows", "x86_64", (3, 14)),
    ("9.0.0", "linux", "unknown", (3, 14)),
    ("9.0.0", "linux", "aarch64", (3, 9)),
])
def test_incompatible_destination(lab, server, system, machine, python):
    data = json.loads((lab[0] / "manifest.json").read_text())
    with pytest.raises(ValueError, match="incompatible"):
        engine.compatible(data, server, system, machine, python)


def test_compatible_vm_and_pi(lab):
    data = json.loads((lab[0] / "manifest.json").read_text())
    for machine in ("aarch64", "armv7l", "x86_64"):
        engine.compatible(data, data["min_server_version"], "linux", machine, (3, 11))


def test_target_user_and_home_are_resolved_from_account_not_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "incorrect"))
    uid = os.getuid() if hasattr(os, "getuid") else 1000
    if uid == 0:
        pytest.skip("Non-root account ownership test requires non-root synthetic home")
    account = SimpleNamespace(pw_dir=str(tmp_path), pw_uid=uid, pw_gid=1000)
    assert engine.resolve_account("chosen", lambda user: account) is account
    with pytest.raises(ValueError, match="does not exist"):
        engine.resolve_account("absent", lambda user: {}[user])
    for home in ("relative", str(tmp_path / "missing"), tmp_path.anchor):
        with pytest.raises(ValueError, match="HOME"):
            engine.resolve_account("chosen", lambda user: SimpleNamespace(pw_dir=home, pw_uid=1000))


def test_permission_preflight(lab, tmp_path, monkeypatch):
    source, env, layout, services = lab
    _, payload, _, _ = package(source, tmp_path)
    monkeypatch.setattr(engine.os, "access", lambda *args: False)
    with pytest.raises(PermissionError):
        engine.deployment(payload, layout, services, tmp_path / "backup", env)
    assert inventory(layout) == {}
    assert not services.calls


def test_backup_directory_creation_failure(lab, tmp_path, monkeypatch):
    source, env, layout, services = lab
    _, payload, _, _ = package(source, tmp_path)
    backup = tmp_path / "backup"
    original = Path.mkdir
    def mkdir(path, *args, **kwargs):
        if path == backup:
            raise PermissionError("synthetic mkdir denial")
        return original(path, *args, **kwargs)
    monkeypatch.setattr(Path, "mkdir", mkdir)
    with pytest.raises(PermissionError):
        engine.deployment(payload, layout, services, backup, env)
    assert inventory(layout) == {}


def test_incomplete_staging_never_modifies_live_files(lab, tmp_path, monkeypatch):
    source, env, layout, services = installed(lab, tmp_path)
    before = inventory(layout)
    _, payload, _, _ = package(source, tmp_path)
    original = engine.install_file
    def skip(source, target, *args):
        if target == tmp_path / "backup/staging/stability_agent.py":
            return
        original(source, target, *args)
    monkeypatch.setattr(engine, "install_file", skip)
    with pytest.raises(ValueError, match="Required file missing"):
        engine.deployment(payload, layout, services, tmp_path / "backup")
    assert inventory(layout) == before
    engine.recover(tmp_path / "backup", layout, services)
    assert json.loads((tmp_path / "backup/transaction.json").read_text())["state"] == "aborted_before_apply"


def test_same_release_reexecution_preserves_configuration_and_cache(lab, tmp_path):
    source, env, layout, services = lab
    _, payload, _, _ = package(source, tmp_path)
    engine.deployment(payload, layout, services, tmp_path / "first", env)
    (layout.player / "state.json").write_text("synthetic state")
    before = inventory(layout)
    engine.deployment(payload, layout, services, tmp_path / "second")
    assert inventory(layout) == before


class PowerLoss(BaseException):
    pass


CRASH_PHASES = [
    ("before_backup", 1), ("during_backup", 1), ("after_backup", 1),
    ("during_staging", 1), ("before_first_file", 1), ("after_file", 1),
    ("after_file", 5), ("before_services", 1), ("before_daemon_reload", 1),
    ("after_daemon_reload", 1), ("before_restart", 1), ("after_restart", 1),
    ("during_verification", 1), ("during_rollback", 1),
]


@pytest.mark.parametrize("phase,occurrence", CRASH_PHASES)
def test_interruption_at_each_phase(lab, tmp_path, phase, occurrence):
    source, env, layout, services = installed(lab, tmp_path)
    before, prior_services = inventory(layout), copy.deepcopy(services.state)
    _, payload, _, _ = package(source, tmp_path)
    backups = tmp_path / "transactions"
    backup = backups / "attempt"
    seen = 0
    def crash(label):
        nonlocal seen
        if label == phase:
            seen += 1
            if seen == occurrence:
                raise PowerLoss(label)
    if phase == "during_rollback":
        services.failure = "restart"
    with pytest.raises(PowerLoss):
        engine.deployment(payload, layout, services, backup, checkpoint=crash)
    # A fresh adapter models the next invocation after process/OS interruption.
    restarted = Services()
    restarted.state = copy.deepcopy(services.state)
    if phase == "during_rollback":
        with pytest.raises(engine.RollbackError, match="intervention"):
            engine.resume_pending(backups, layout, restarted)
        engine.recover(backup, layout, restarted)
    else:
        engine.resume_pending(backups, layout, restarted)
    assert inventory(layout) == before
    assert restarted.state == prior_services
    assert engine.resume_pending(backups, layout, restarted) is False
    if backup.exists():
        assert (backup / "transaction.json").exists()


def test_recovery_interrupted_does_not_loop(lab, tmp_path):
    source, env, layout, services = installed(lab, tmp_path)
    _, payload, _, _ = package(source, tmp_path)
    backups = tmp_path / "transactions"
    backup = backups / "attempt"
    def crash(phase):
        if phase == "after_file":
            raise PowerLoss()
    with pytest.raises(PowerLoss):
        engine.deployment(payload, layout, services, backup, checkpoint=crash)
    original = services.restore
    services.restore = lambda state: (_ for _ in ()).throw(PowerLoss())
    with pytest.raises(PowerLoss):
        engine.resume_pending(backups, layout, services)
    with pytest.raises(engine.RollbackError, match="intervention"):
        engine.resume_pending(backups, layout, services)
    services.restore = original
    engine.recover(backup, layout, services)
    journal = json.loads((backup / "transaction.json").read_text())
    assert journal["automatic_recovery_attempts"] == 1
    assert journal["recovery_attempts"] == 2


def test_missing_backup_never_starts_mixed_release(lab, tmp_path):
    source, env, layout, services = installed(lab, tmp_path)
    _, payload, _, _ = package(source, tmp_path)
    backup = tmp_path / "backup"
    engine.deployment(payload, layout, services, backup)
    journal = json.loads((backup / "transaction.json").read_text())
    saved = next(Path(r["saved"]) for r in journal["files"] if r["exists"])
    saved.unlink()
    calls_before = len(services.calls)
    with pytest.raises(engine.RollbackError):
        engine.recover(backup, layout, services)
    assert "restore" not in services.calls[calls_before:]
    assert backup.exists()


def test_legacy_inventory_and_unmanaged_files_are_backed_up(lab, tmp_path):
    source, env, layout, services = lab
    layout.player.mkdir(parents=True)
    (layout.player / "local_player.py").write_text("PLAYER_VERSION='1.0.0'\n")
    (layout.player / "custom-old.txt").write_text("legacy content")
    (layout.player / "player.env").write_bytes(env.read_bytes())
    _, payload, _, _ = package(source, tmp_path)
    engine.deployment(payload, layout, services, tmp_path / "backup", adopt_legacy=True)
    journal = json.loads((tmp_path / "backup/transaction.json").read_text())
    assert "stability_agent.py" in journal["legacy"]["missing_from_new_catalog"]
    assert any(r["path"] == "custom-old.txt" for r in journal["legacy"]["present"])
    assert (layout.player / "custom-old.txt").read_text() == "legacy content"
    engine.recover(tmp_path / "backup", layout, services)
    assert (layout.player / "local_player.py").read_text() == "PLAYER_VERSION='1.0.0'\n"


def test_incomplete_legacy_imports_are_reported(lab, tmp_path):
    source, env, layout, services = lab
    layout.player.mkdir(parents=True)
    (layout.player / "local_player.py").write_text("from stability_agent import StabilityAgent\n")
    (layout.player / "player.env").write_bytes(env.read_bytes())
    _, payload, _, _ = package(source, tmp_path)
    with pytest.raises(ValueError, match="Legacy required import missing"):
        engine.deployment(payload, layout, services, tmp_path / "backup", adopt_legacy=True)


def test_concurrent_update_and_process_death_release_lock(tmp_path):
    lock = tmp_path / "deployment.lock"
    signal = tmp_path / "locked"
    code = ("import sys,time; from pathlib import Path; sys.path.insert(0,sys.argv[1]); "
            "from player_release import deployment_lock\n"
            "with deployment_lock(sys.argv[2]):\n Path(sys.argv[3]).touch(); time.sleep(20)\n")
    child = subprocess.Popen([sys.executable, "-c", code, str(Path(engine.__file__).parent), str(lock), str(signal)])
    try:
        deadline = time.monotonic() + 5
        while not signal.exists() and child.poll() is None and time.monotonic() < deadline:
            time.sleep(0.02)
        assert signal.exists()
        with pytest.raises(RuntimeError, match="Concurrent"):
            with engine.deployment_lock(lock):
                pytest.fail("Second deployment obtained the lock")
    finally:
        child.kill()
        child.wait(timeout=5)
    deadline = time.monotonic() + 2
    while True:
        try:
            with engine.deployment_lock(lock):
                break
        except RuntimeError:
            # Windows process teardown may release kernel locks just after wait().
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.02)


@pytest.mark.parametrize("payload", [{"status": "ok", "player_version": "wrong"},
                                     {"status": "error", "player_version": "new"},
                                     {"status": "ok", "player_version": "new", "browser_running": False},
                                     {"status": "ok", "player_version": "new", "browser_running": True}, None])
def test_absent_unhealthy_or_wrong_version_never_succeeds(monkeypatch, payload):
    ticks = iter(range(1000))
    class Response:
        def __enter__(self):
            if payload is None: raise OSError("synthetic unavailable")
            return self
        def __exit__(self, *args): pass
        def read(self, limit): return json.dumps(payload).encode()
    monkeypatch.setattr(engine.urllib.request, "build_opener", lambda *args: SimpleNamespace(open=lambda *a, **kw: Response()))
    monkeypatch.setattr(engine.time, "monotonic", lambda: next(ticks))
    monkeypatch.setattr(engine.time, "sleep", lambda seconds: None)
    with pytest.raises(RuntimeError, match="PLAYER_HEALTH"):
        engine.SystemServices("synthetic", 1234, "http://127.0.0.1:8765/health").health("new")


@pytest.mark.parametrize("fails", [False, True])
def test_restart_supervisor_scheduling_is_checked(tmp_path, fails):
    tree = ast.parse((Path(engine.__file__).parent / "local_player.py").read_text(encoding="utf-8"))
    function = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "execute_command")
    script = tmp_path / "player_updater.py"
    script.write_text("# synthetic")
    calls, acks = [], []
    def run(command, **kwargs):
        calls.append((command, kwargs))
        if fails:
            raise subprocess.CalledProcessError(1, command)
    scope = dict(UPDATER_SCRIPT=script, BASE_DIR=tmp_path, SERVER_BASE="http://example.invalid", TV_ID="TEST",
                 DEVICE_TOKEN="synthetic", current_state={"app_version": "2.3.1"}, state_lock=threading.Lock(),
                 subprocess=SimpleNamespace(run=run), ack_command=lambda *args: acks.append(args))
    exec(compile(ast.Module(body=[function], type_ignores=[]), "local_player.py", "exec"), scope)
    scope["execute_command"]({"id": 7, "command": "update_player", "args": {"url": "/release", "version": "3.2.3-rc.1", "sha256": "0" * 64}})
    assert calls[0][0][:3] == ["systemd-run", "--user", "--collect"]
    assert calls[0][1]["check"] is True
    assert not any(a[1] == "done" for a in acks)
    assert (acks[-1][1] == "failed") == fails


@pytest.mark.parametrize("returncode", [0, 1])
def test_updater_done_requires_successful_transaction(lab, tmp_path, monkeypatch, returncode):
    spec = importlib.util.spec_from_file_location("synthetic_updater", Path(engine.__file__).parent / "player_updater.py")
    updater = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(updater)
    archive, _, checksum, version = package(lab[0], tmp_path)
    helper = tmp_path / "maintenance.py"
    helper.write_text("# synthetic")
    monkeypatch.setattr(updater, "MAINTENANCE", helper)
    monkeypatch.setattr(updater, "PACKAGES_DIR", tmp_path / "packages")
    monkeypatch.setitem(sys.modules, "player_release", engine)
    monkeypatch.setitem(sys.modules, "pwd", SimpleNamespace(getpwuid=lambda uid: SimpleNamespace(pw_name="test")))
    monkeypatch.setattr(updater.os, "getuid", lambda: 1234, raising=False)
    monkeypatch.setattr(updater, "download", lambda args, target: target.write_bytes(archive.read_bytes()))
    monkeypatch.setattr(updater.subprocess, "run", lambda *args, **kwargs: SimpleNamespace(returncode=returncode, stdout="", stderr="synthetic rollback complete"))
    acks = []
    monkeypatch.setattr(updater, "ack", lambda args, status, *extra: acks.append(status))
    monkeypatch.setattr(sys, "argv", ["updater", "--server-base", "http://example.invalid", "--tv-id", "TEST", "--url", "/release",
                                    "--sha256", checksum, "--version", version, "--server-version", "2.3.1"])
    assert updater.main() == returncode
    assert ("done" in acks) == (returncode == 0)


def test_nonexistent_user_bootstrap_never_contacts_server(tmp_path):
    bash = Path("C:/Program Files/Git/bin/bash.exe") if os.name == "nt" else Path("/bin/bash")
    if not bash.exists(): pytest.skip("Bash unavailable")
    commands = tmp_path / "commands"
    commands.mkdir()
    for name, body in {"getent": "exit 1", "python3": "exit 99", "curl": "exit 99"}.items():
        path = commands / name
        path.write_text("#!/bin/sh\n" + body + "\n", newline="\n")
        path.chmod(0o755)
    def posix(path):
        s = path.resolve().as_posix()
        return "/" + s[0].lower() + s[2:] if os.name == "nt" else s
    script = Path(engine.__file__).parents[1] / "bootstrap/install_player.sh"
    env = os.environ.copy()
    env["PATH"] = posix(commands) + ":/usr/bin:/bin"
    result = subprocess.run([str(bash), posix(script), "--server", "http://example.invalid", "--tv-id", "TEST",
                             "--player-user", "missing"], env=env, capture_output=True, timeout=10)
    assert result.returncode == 1
    assert b"missing" in result.stdout + result.stderr


def test_rollback_enablement_query_failure_is_not_success(monkeypatch):
    service = engine.SystemServices("synthetic", 1234, "http://127.0.0.1:8765/health")
    def run(command, **kwargs):
        if "is-enabled" in command:
            return SimpleNamespace(returncode=1, stdout="", stderr="Permission denied")
        return SimpleNamespace(returncode=0, stdout="", stderr="")
    monkeypatch.setattr(engine.subprocess, "run", run)
    states = {"linger": "no", "units": [{"scope": "user", "name": "digital-signage-player.service",
                                          "previous_enabled": "disabled", "previous_active": False}]}
    with pytest.raises(RuntimeError, match="SYS_MANAGER"):
        service.restore(states)
