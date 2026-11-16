"""Synthetic player packages, files and service state; never use a Pi/systemd/network."""
import copy
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
from types import SimpleNamespace
import zipfile

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("release_engine", ROOT / "player/player_release.py")
engine = importlib.util.module_from_spec(spec)
spec.loader.exec_module(engine)


class Services:
    def __init__(self):
        self.state = {}
        self.failure = None
        self.restore_failure = False
        self.calls = []

    def policy(self):
        return "# synthetic sudoers\n"

    def validate_policy(self, path):
        assert path.read_text() == self.policy()

    def snapshot(self, units):
        self.calls.append("snapshot")
        return copy.deepcopy(self.state)

    def stop(self, units):
        self.calls.append("stop")
        for key in self.state:
            self.state[key]["active"] = False

    def apply(self, units):
        self.calls.append("apply")
        point = getattr(self, "checkpoint", lambda name: None)
        point("before_daemon_reload")
        if self.failure == "daemon-reload":
            raise RuntimeError("synthetic daemon-reload")
        point("after_daemon_reload")
        point("before_restart")
        self.state = {u["name"]: {"active": u["start"], "enabled": u["enable"]} for u in units}
        if self.failure in {"apply", "restart"}:
            raise RuntimeError("synthetic " + self.failure)

    def health(self, version):
        self.calls.append("health:" + version)
        if self.failure == "health":
            self.failure = None  # New version fails; the previous version remains healthy.
            raise RuntimeError("synthetic health")

    def was_running(self, states):
        return any(v["active"] for k, v in states.items() if k.endswith("player.service"))

    def restore(self, state):
        self.calls.append("restore")
        if self.restore_failure:
            raise RuntimeError("synthetic restore")
        self.state = copy.deepcopy(state)


@pytest.fixture
def lab(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    cat = json.loads((ROOT / "player/player_files.json").read_text())
    for entry in cat["files"]:
        path = source / entry["path"]
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / "player" / entry["path"], path)
    env = tmp_path / "input.env"
    env.write_text("DS_SERVER_BASE=http://example.invalid\nDS_TV_ID=TEST\nDS_DEVICE_TOKEN=synthetic\n")
    layout = engine.Layout(tmp_path / "home", tmp_path / "system")
    services = Services()
    return source, env, layout, services


def package(source, tmp_path, label="new"):
    archive = tmp_path / (label + ".zip")
    checksum = engine.build(source, archive)
    payload = tmp_path / (label + "-payload")
    version = json.loads((source / "manifest.json").read_text())["version"]
    engine.unpack(archive, payload, checksum, version)
    return archive, payload, checksum, version


def inventory(layout):
    return {str(p): p.read_bytes() for root in (layout.home, layout.system)
            if root.exists() for p in root.rglob("*") if p.is_file()}


def installed(lab, tmp_path):
    source, env, layout, services = lab
    _, payload, _, _ = package(source, tmp_path, "old")
    engine.deployment(payload, layout, services, tmp_path / "backup-initial", env)
    # Representative runtime data are never packaged or rolled back.
    (layout.player / "state.json").write_text('{"runtime": true}')
    (layout.player / "media").mkdir()
    (layout.player / "media/local.mp4").write_bytes(b"synthetic video")
    data = json.loads((source / "manifest.json").read_text())
    previous_version = data["version"]
    data["version"] = "3.2.3-rc.2"
    (source / "manifest.json").write_text(json.dumps(data))
    p = source / "local_player.py"
    p.write_text(p.read_text().replace(f'PLAYER_VERSION = "{previous_version}"', 'PLAYER_VERSION = "3.2.3-rc.2"'))
    return source, env, layout, services


def test_catalog_package_and_optional_files(lab, tmp_path):
    source, _, _, _ = lab
    (source / "README.md").unlink()
    archive, payload, checksum, version = package(source, tmp_path)
    assert len(checksum) == 64
    assert (payload / "stability_agent.py").is_file()
    with zipfile.ZipFile(archive) as z:
        assert "README.md" not in z.namelist()
        assert "player.env" not in z.namelist()
    engine.manifest(payload, version)


@pytest.mark.parametrize("name", ["stability_agent.py", "local_player.py", "player_local.html", "player_updater.py",
                                  "network_watchdog.py", "services/digital-signage-player.service"])
def test_required_file_missing(lab, tmp_path, name):
    source, _, _, _ = lab
    (source / name).unlink()
    with pytest.raises(ValueError, match="Required file missing"):
        engine.build(source, tmp_path / "bad.zip")


def rewrite_archive(archive, target, transform):
    with zipfile.ZipFile(archive) as src, zipfile.ZipFile(target, "w") as dst:
        for name in src.namelist():
            changed = transform(name, src.read(name))
            if changed is not None:
                dst.writestr(name, changed)


def test_incomplete_package_rejected_before_install(lab, tmp_path):
    source, _, layout, _ = lab
    archive, _, _, version = package(source, tmp_path)
    bad = tmp_path / "incomplete.zip"
    rewrite_archive(archive, bad, lambda name, data: None if name == "stability_agent.py" else data)
    with pytest.raises(ValueError, match="Required file missing"):
        engine.unpack(bad, tmp_path / "bad-payload", engine.digest(bad), version)
    assert inventory(layout) == {}


def test_package_hash_version_and_member_hash(lab, tmp_path):
    source, _, _, _ = lab
    archive, _, checksum, version = package(source, tmp_path)
    with pytest.raises(ValueError, match="Package SHA"):
        engine.unpack(archive, tmp_path / "bad-hash", "0" * 64, version)
    with pytest.raises(ValueError, match="version"):
        engine.unpack(archive, tmp_path / "bad-version", checksum, "99.0.0")
    bad = tmp_path / "modified.zip"
    rewrite_archive(archive, bad, lambda name, data: b"changed" if name == "player_local.html" else data)
    with pytest.raises(ValueError, match="File SHA"):
        engine.unpack(bad, tmp_path / "bad-member", engine.digest(bad), version)


def test_source_version_must_match(lab, tmp_path):
    source, _, _, _ = lab
    data = json.loads((source / "manifest.json").read_text())
    data["version"] = "9.0.0"
    (source / "manifest.json").write_text(json.dumps(data))
    with pytest.raises(ValueError, match="PLAYER_VERSION"):
        engine.build(source, tmp_path / "bad.zip")


@pytest.mark.parametrize("extra", ["../escape", "/absolute", "C:/escape", "unknown.txt", "player.env"])
def test_archive_paths_and_unlisted_files(lab, tmp_path, extra):
    source, _, _, _ = lab
    archive, _, _, version = package(source, tmp_path)
    with zipfile.ZipFile(archive, "a") as z:
        z.writestr(extra, b"synthetic")
    with pytest.raises(ValueError):
        engine.unpack(archive, tmp_path / "bad", engine.digest(archive), version)


def test_install_success_installs_all_targets(lab, tmp_path):
    source, env, layout, services = lab
    _, payload, _, version = package(source, tmp_path)
    engine.deployment(payload, layout, services, tmp_path / "backup", env)
    cat = engine.catalog(payload)
    for entry in cat["files"]:
        for target in entry["targets"]:
            assert layout.target(target, entry["path"]).read_bytes() == (payload / entry["path"]).read_bytes()
    assert services.calls[-1] == "health:" + version
    assert json.loads((tmp_path / "backup/transaction.json").read_text())["state"] == "committed"


@pytest.mark.parametrize("phase", ["apply", "restart", "health", "daemon-reload"])
def test_service_failure_rolls_back_integrally(lab, tmp_path, phase):
    source, env, layout, services = installed(lab, tmp_path)
    before, states = inventory(layout), copy.deepcopy(services.state)
    _, payload, _, _ = package(source, tmp_path)
    services.failure = phase
    with pytest.raises(RuntimeError, match="rollback complete"):
        engine.deployment(payload, layout, services, tmp_path / "backup")
    assert inventory(layout) == before
    assert services.state == states
    assert json.loads((tmp_path / "backup/transaction.json").read_text())["state"] == "rolled_back"


def test_partial_copy_rollback(lab, tmp_path, monkeypatch):
    source, env, layout, services = installed(lab, tmp_path)
    before = inventory(layout)
    _, payload, _, _ = package(source, tmp_path)
    real = engine.install_file
    calls = 0
    def fail_once(*args):
        nonlocal calls
        if args[1].is_relative_to(layout.home) or args[1].is_relative_to(layout.system):
            calls += 1
            if calls == 5:
                raise OSError("synthetic disk full")
        return real(*args)
    monkeypatch.setattr(engine, "install_file", fail_once)
    with pytest.raises(RuntimeError, match="rollback complete"):
        engine.deployment(payload, layout, services, tmp_path / "backup")
    assert inventory(layout) == before


def test_fresh_partial_install_removes_new_files(lab, tmp_path, monkeypatch):
    source, env, layout, services = lab
    _, payload, _, _ = package(source, tmp_path)
    services.failure = "restart"
    with pytest.raises(RuntimeError, match="rollback complete"):
        engine.deployment(payload, layout, services, tmp_path / "backup", env)
    assert inventory(layout) == {}
    assert services.state == {}


def test_optional_removed_on_update_restored_on_rollback(lab, tmp_path):
    source, env, layout, services = installed(lab, tmp_path)
    old = (layout.player / "README.md").read_bytes()
    (source / "README.md").unlink()
    _, payload, _, _ = package(source, tmp_path)
    services.failure = "health"
    with pytest.raises(RuntimeError, match="rollback complete"):
        engine.deployment(payload, layout, services, tmp_path / "backup")
    assert (layout.player / "README.md").read_bytes() == old
    services.failure = None
    engine.deployment(payload, layout, services, tmp_path / "backup-success")
    assert not (layout.player / "README.md").exists()


@pytest.mark.parametrize("failure", ["file", "service", "corrupt-backup"])
def test_incomplete_rollback_is_explicit_and_retains_backup(lab, tmp_path, monkeypatch, failure):
    source, env, layout, services = installed(lab, tmp_path)
    _, payload, _, _ = package(source, tmp_path)
    backup = tmp_path / "backup"
    services.failure = "apply"
    if failure == "service":
        services.restore_failure = True
    elif failure == "file":
        real = engine.install_file
        def fail_restore(src, *args):
            if Path(src).parent == backup and Path(src).name.isdigit():
                raise OSError("synthetic restore write failure")
            return real(src, *args)
        monkeypatch.setattr(engine, "install_file", fail_restore)
    else:
        real_apply = services.apply
        def corrupt(units):
            (backup / "0").write_bytes(b"corrupt")
            real_apply(units)
        services.apply = corrupt
    with pytest.raises(engine.RollbackError, match="rollback incomplete"):
        engine.deployment(payload, layout, services, backup)
    assert json.loads((backup / "transaction.json").read_text())["state"] == "rollback_incomplete"
    assert (backup / "new.env").exists()
    if failure == "service":
        assert "restore" in services.calls
    else:
        assert services.calls[-1] == "stop"  # Do not restart mixed/incomplete files.


def test_recovery_after_failed_rollback(lab, tmp_path):
    source, env, layout, services = installed(lab, tmp_path)
    before = inventory(layout)
    _, payload, _, _ = package(source, tmp_path)
    services.failure = "restart"
    services.restore_failure = True
    backup = tmp_path / "backup"
    with pytest.raises(engine.RollbackError):
        engine.deployment(payload, layout, services, backup)
    services.restore_failure = False
    engine.recover(backup, layout, services)
    assert inventory(layout) == before
    assert json.loads((backup / "transaction.json").read_text())["state"] == "rolled_back"


def test_legacy_migration_explicit_and_reversible(lab, tmp_path):
    source, env, layout, services = lab
    layout.player.mkdir(parents=True)
    (layout.player / "local_player.py").write_text("# synthetic legacy\n")
    (layout.player / "player.env").write_bytes(env.read_bytes())
    before = inventory(layout)
    _, payload, _, _ = package(source, tmp_path)
    with pytest.raises(ValueError, match="Legacy"):
        engine.deployment(payload, layout, services, tmp_path / "blocked")
    services.failure = "restart"
    with pytest.raises(RuntimeError, match="rollback complete"):
        engine.deployment(payload, layout, services, tmp_path / "backup", adopt_legacy=True)
    assert inventory(layout) == before


def test_installers_and_builder_use_one_catalog():
    # bootstrap/install_player.sh is now the A/B installer (tests/test_ab_install.py);
    # the RC installer remains player/install_player.sh.
    text = (ROOT / "player/install_player.sh").read_text(encoding="utf-8")
    assert 'DEPLOY_ARGS=(deploy' in text
    assert 'for n in local_player.py' not in text
    assert 'cp -a "$PAYLOAD/."' not in text
    updater = (ROOT / "player/player_updater.py").read_text(encoding="utf-8")
    assert 'MAINTENANCE' in updater and 'copy_if_exists' not in updater
    assert 'systemd-run' in (ROOT / "player/local_player.py").read_text(encoding="utf-8")


@pytest.mark.parametrize("failed_action", ["daemon-reload", "enable", "restart", "is-active"])
def test_real_service_adapter_propagates_failures(lab, monkeypatch, failed_action):
    source, _, _, _ = lab
    cat = engine.catalog(source)
    service = engine.SystemServices("synthetic", 1234, "http://127.0.0.1:8765/health")
    calls = []
    def run(args, **kwargs):
        calls.append(args)
        if failed_action in args:
            raise subprocess.CalledProcessError(1, args)
        return SimpleNamespace(returncode=0, stdout="", stderr="")
    monkeypatch.setattr(engine.subprocess, "run", run)
    with pytest.raises(subprocess.CalledProcessError):
        service.apply(cat["units"])
    assert calls


def test_real_service_adapter_restores_enablement_activity_and_linger(lab, monkeypatch):
    source, _, _, _ = lab
    cat = engine.catalog(source)
    service = engine.SystemServices("synthetic", 1234, "http://127.0.0.1:8765/health")
    calls = []
    def run(args, **kwargs):
        calls.append(args)
        if "show-user" in args:
            return SimpleNamespace(returncode=0, stdout="no\n", stderr="")
        if "--property=Version" in args:
            return SimpleNamespace(returncode=0, stdout="252\n", stderr="")
        if "--property=LoadState,ActiveState,UnitFileState" in args:
            return SimpleNamespace(returncode=0, stdout="LoadState=loaded\nActiveState=inactive\nUnitFileState=disabled\n", stderr="")
        if "is-enabled" in args:
            return SimpleNamespace(returncode=1, stdout="disabled\n", stderr="")
        if "is-active" in args:
            return SimpleNamespace(returncode=3, stdout="inactive\n", stderr="")
        return SimpleNamespace(returncode=0, stdout="", stderr="")
    monkeypatch.setattr(engine.subprocess, "run", run)
    before = service.snapshot(cat["units"])
    assert before["linger"] == "no"
    service.restore(before)
    assert any("disable-linger" in args for args in calls)
    assert sum("disable" in args for args in calls) == len(cat["units"])
    assert not any("start" in args for args in calls)


def test_health_requires_correct_version_and_multiple_observations(monkeypatch):
    versions = iter(["old", "new", "new", "new"])
    reads = []
    class Response:
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def read(self, limit):
            version = next(versions)
            reads.append(version)
            return json.dumps({"status": "ok", "player_version": version, "browser_running": True,
                               "playback": {"reported_at": engine.time.time(), "browser_session": "synthetic"}}).encode()
    monkeypatch.setattr(engine.urllib.request, "build_opener", lambda *args: SimpleNamespace(open=lambda *a, **kw: Response()))
    monkeypatch.setattr(engine.time, "sleep", lambda seconds: None)
    engine.SystemServices("synthetic", 1234, "http://127.0.0.1:8765/health").health("new")
    assert reads == ["old", "new", "new", "new"]


def test_required_import_cannot_be_hidden_by_catalog(lab, tmp_path):
    source, _, _, _ = lab
    cat = engine.catalog(source)
    cat["files"] = [e for e in cat["files"] if e["path"] != "stability_agent.py"]
    (source / "player_files.json").write_text(json.dumps(cat))
    with pytest.raises(ValueError, match="Required imported module"):
        engine.build(source, tmp_path / "bad.zip")


def test_duplicate_archive_member_rejected(lab, tmp_path):
    source, _, _, _ = lab
    archive, _, _, version = package(source, tmp_path)
    with pytest.warns(UserWarning), zipfile.ZipFile(archive, "a") as z:
        z.writestr("manifest.json", b"{}")
    with pytest.raises(ValueError, match="archive member"):
        engine.unpack(archive, tmp_path / "bad", engine.digest(archive), version)


def test_system_configuration_and_custom_unit_are_restored(lab, tmp_path):
    source, env, layout, services = installed(lab, tmp_path)
    system_unit = layout.target("system_unit", "ignored")
    system_unit.write_text("# synthetic previous custom unit\n")
    before = inventory(layout)
    # Existing configuration is immutable during update, even when explicitly supplied.
    _, payload, _, _ = package(source, tmp_path)
    services.failure = "restart"
    with pytest.raises(RuntimeError, match="rollback complete"):
        engine.deployment(payload, layout, services, tmp_path / "backup", env)
    assert inventory(layout) == before


def test_corrupt_system_install_detected_before_services(lab, tmp_path, monkeypatch):
    source, env, layout, services = installed(lab, tmp_path)
    before = inventory(layout)
    _, payload, _, _ = package(source, tmp_path)
    original = engine.install_file
    def corrupt(source, target, *args):
        original(source, target, *args)
        if source.name == "network_watchdog.py" and target == layout.target("watchdog", "ignored"):
            target.write_bytes(b"damaged")
    monkeypatch.setattr(engine, "install_file", corrupt)
    with pytest.raises(RuntimeError, match="destination checksum"):
        engine.deployment(payload, layout, services, tmp_path / "backup")
    assert inventory(layout) == before
