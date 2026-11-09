"""Boot gate with synthetic packages, temporary roots and simulated services only."""
import configparser
import copy
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from test_player_release import engine, lab, installed, package, inventory, Services, ROOT
from test_player_release_recovery import PowerLoss, CRASH_PHASES


class BootServices(Services):
    boot_mode = True

    def restore(self, state):
        super().restore(state)
        for name, values in self.state.items():
            if name in {"digital-signage-player.service", "digital-signage-player-recovery.service"}:
                values["active"] = False

    def health(self, version):
        pytest.fail("Boot recovery must not start or probe the Player waiting for its gate")


def boot(root, layout, services=None):
    with engine.deployment_lock(root.parent / "boot-test.lock"):
        return engine.boot_recover(root, layout, services or BootServices())


def interrupted(lab, tmp_path, phase="after_file", occurrence=1):
    source, _, layout, services = installed(lab, tmp_path)
    before = inventory(layout)
    _, payload, _, _ = package(source, tmp_path)
    root = tmp_path / "transactions"
    backup = root / "attempt"
    count = 0
    def crash(label):
        nonlocal count
        if label == phase:
            count += 1
            if count == occurrence:
                raise PowerLoss(label)
    if phase == "during_rollback":
        services.failure = "restart"
    with pytest.raises(PowerLoss):
        engine.deployment(payload, layout, services, backup, checkpoint=crash)
    return root, backup, layout, before


@pytest.mark.parametrize("phase,occurrence", CRASH_PHASES)
def test_boot_after_interruption(lab, tmp_path, phase, occurrence):
    root, backup, layout, before = interrupted(lab, tmp_path, phase, occurrence)
    if phase == "during_rollback":
        with pytest.raises(engine.RollbackError, match="already attempted"):
            boot(root, layout)
        assert (backup / "transaction.json").exists()
        return
    assert "Boot permitted" in boot(root, layout)
    assert inventory(layout) == before
    assert "Boot permitted" in boot(root, layout)
    if backup.exists():
        journal = json.loads((backup / "transaction.json").read_text())
        assert journal["automatic_recovery_attempts"] == 1


@pytest.mark.parametrize("state", ["preparing", "staged"])
def test_preapply_aliases_preserve_old_release(lab, tmp_path, state):
    root, backup, layout, before = interrupted(lab, tmp_path, "before_first_file")
    journal = json.loads((backup / "transaction.json").read_text())
    engine.save_journal(backup, journal, state)
    assert "Boot permitted" in boot(root, layout)
    assert inventory(layout) == before


@pytest.mark.parametrize("state", ["services_applied", "awaiting_restart", "awaiting_verification", "verifying"])
def test_unverified_new_release_always_rolls_back_after_supervisor_loss(lab, tmp_path, state):
    root, backup, layout, before = interrupted(lab, tmp_path, "after_restart")
    journal = json.loads((backup / "transaction.json").read_text())
    engine.save_journal(backup, journal, state)
    assert "rollback verified" in boot(root, layout)
    assert inventory(layout) == before


@pytest.mark.parametrize("damage", ["missing-backup", "corrupt-backup", "missing-record", "invalid-state", "invalid-json", "invalid-catalog"])
def test_boot_blocks_invalid_evidence(lab, tmp_path, damage):
    root, backup, layout, _ = interrupted(lab, tmp_path)
    path = backup / "transaction.json"
    journal = json.loads(path.read_text())
    record = next(r for r in journal["files"] if r["exists"])
    if damage == "missing-backup":
        Path(record["saved"]).unlink()
    elif damage == "corrupt-backup":
        Path(record["saved"]).write_bytes(b"corrupt")
    elif damage == "missing-record":
        journal["files"].pop()
        engine.save_journal(backup, journal, journal["state"])
    elif damage == "invalid-state":
        engine.save_journal(backup, journal, "surprise")
    elif damage == "invalid-catalog":
        journal["catalog"]["schema"] = 99
        engine.save_journal(backup, journal, journal["state"])
    else:
        path.write_text("{broken")
    services = BootServices()
    with pytest.raises((ValueError, engine.RollbackError)):
        boot(root, layout, services)
    assert "restore" not in services.calls
    assert path.exists() and (backup / "staging").exists()


def test_corrupt_staging_can_restore_valid_backup(lab, tmp_path):
    root, backup, layout, before = interrupted(lab, tmp_path)
    (backup / "staging/local_player.py").write_text("broken")
    assert "rollback verified" in boot(root, layout)
    assert inventory(layout) == before
    journal = json.loads((backup / "transaction.json").read_text())
    assert journal["staging_error"]
    assert (backup / "staging/local_player.py").read_text() == "broken"


@pytest.mark.parametrize("interruption", [False, True])
def test_failed_or_interrupted_rollback_blocks_second_attempt(lab, tmp_path, monkeypatch, interruption):
    root, backup, layout, _ = interrupted(lab, tmp_path)
    original = engine.install_file
    def fail(*args, **kwargs):
        raise PowerLoss() if interruption else PermissionError("synthetic restore failure")
    monkeypatch.setattr(engine, "install_file", fail)
    with pytest.raises((PowerLoss, engine.RollbackError)):
        boot(root, layout)
    journal = json.loads((backup / "transaction.json").read_text())
    assert journal["state"] == ("rolling_back" if interruption else "rollback_incomplete")
    monkeypatch.setattr(engine, "install_file", original)
    with pytest.raises(engine.RollbackError, match="already attempted"):
        boot(root, layout)
    assert json.loads((backup / "transaction.json").read_text())["automatic_recovery_attempts"] == 1
    engine.recover(backup, layout, BootServices())
    assert "Boot permitted" in boot(root, layout)


def test_busy_lock_blocks_boot_without_mutation(lab, tmp_path):
    root, _, layout, before = interrupted(lab, tmp_path, "after_backup")
    with engine.deployment_lock(root.parent / "boot-test.lock"):
        with pytest.raises(RuntimeError, match="Concurrent"):
            boot(root, layout)
    assert inventory(layout) == before


def test_no_pending_transaction_is_idempotent(lab, tmp_path):
    _, _, layout, _ = installed(lab, tmp_path)
    before = inventory(layout)
    for _ in range(2):
        assert "Boot permitted" in boot(tmp_path / "none", layout)
    assert inventory(layout) == before


@pytest.mark.parametrize("damage", [False, True])
def test_committed_version_is_checked(lab, tmp_path, damage):
    root, backup, layout, _ = interrupted(lab, tmp_path, "after_restart")
    journal = json.loads((backup / "transaction.json").read_text())
    engine.save_journal(backup, journal, "verified")
    if damage:
        (layout.player / "local_player.py").write_text('PLAYER_VERSION = "9.9.9"\n')
        with pytest.raises(ValueError):
            boot(root, layout)
    else:
        assert "Boot permitted" in boot(root, layout)


def test_live_supervisor_restart_window_never_marks_done(lab, tmp_path, monkeypatch):
    root, backup, layout, _ = interrupted(lab, tmp_path, "after_restart")
    monkeypatch.setattr(engine, "supervisor_alive", lambda journal: True)
    assert "update remains pending" in boot(root, layout)
    assert json.loads((backup / "transaction.json").read_text())["state"] == "awaiting_restart"
    with pytest.raises(engine.RollbackError, match="concurrent"):
        engine.resume_pending(root, layout, BootServices())


def test_live_supervisor_cannot_release_partial_files(lab, tmp_path, monkeypatch):
    root, backup, layout, _ = interrupted(lab, tmp_path)
    monkeypatch.setattr(engine, "supervisor_alive", lambda journal: True)
    with pytest.raises(engine.RollbackError, match="restart window"):
        boot(root, layout)
    journal = json.loads((backup / "transaction.json").read_text())
    engine.save_journal(backup, journal, "awaiting_restart")
    with pytest.raises(ValueError):
        boot(root, layout)


def test_recovery_unit_is_required_and_dependency_fails_closed(lab, tmp_path):
    source, _, _, _ = lab
    recovery = source / "services/digital-signage-player-recovery.service"
    unit = configparser.ConfigParser(interpolation=None)
    unit.read(recovery)
    player = configparser.ConfigParser(interpolation=None)
    player.read(source / "services/digital-signage-player.service")
    name = recovery.name
    assert name in player["Unit"]["Requires"].split()
    assert name in player["Unit"]["After"].split()
    assert unit["Unit"]["Before"] == "digital-signage-player.service"
    assert unit["Unit"]["After"] == "local-fs.target"
    assert unit["Service"]["Type"] == "oneshot"
    assert unit["Service"]["Restart"] == "no"
    assert unit["Service"]["StandardOutput"] == unit["Service"]["StandardError"] == "journal"
    assert "boot-recover --user %u" in unit["Service"]["ExecStart"]
    assert not any(k.lower().startswith("condition") for k in unit["Unit"])
    assert "network" not in recovery.read_text().lower()
    assert "EnvironmentFile" not in unit["Service"]
    recovery.unlink()
    with pytest.raises(ValueError, match="Required file missing"):
        package(source, tmp_path)


def test_boot_service_adapter_never_starts_waiting_player(monkeypatch):
    services = engine.SystemServices("synthetic", 1234, "unused", boot_mode=True)
    calls = []
    def run(args, **kwargs):
        calls.append(args)
        output = "252" if "--property=Version" in args else "LoadState=loaded\nActiveState=inactive\nUnitFileState=enabled" if "show" in args else ""
        return SimpleNamespace(returncode=0, stdout=output, stderr="")
    monkeypatch.setattr(engine.subprocess, "run", run)
    unit = {"scope": "user", "name": "digital-signage-player.service", "previous_enabled": "enabled", "previous_active": True}
    services.stop([unit])
    services.restore({"units": [unit], "linger": "yes"})
    assert not any("start" in args or "stop" in args for args in calls)
    assert any("daemon-reload" in args for args in calls)
    assert "boot-recover --user synthetic" in services.policy()


@pytest.mark.parametrize("enabled,active,allowed", [("enabled", "inactive", False), ("disabled", "active", False), ("disabled", "inactive", True)])
def test_first_gate_adoption_requires_old_service_offline(monkeypatch, enabled, active, allowed):
    services = engine.SystemServices("synthetic", 1234, "unused")
    monkeypatch.setattr(services, "unit_state", lambda scope, name: (enabled, active))
    if allowed:
        services.require_offline_migration()
    else:
        with pytest.raises(RuntimeError, match="stop and disable"):
            services.require_offline_migration()


def test_supervisor_identity_rejects_reboot_and_reused_pid(monkeypatch):
    old = {"pid": 123, "boot": "boot-one", "start": "100"}
    monkeypatch.setattr(engine, "process_identity", lambda pid: dict(old))
    assert engine.supervisor_alive({"supervisor": old})
    monkeypatch.setattr(engine, "process_identity", lambda pid: {**old, "boot": "boot-two"})
    assert not engine.supervisor_alive({"supervisor": old})
    monkeypatch.setattr(engine, "process_identity", lambda pid: {**old, "start": "200"})
    assert not engine.supervisor_alive({"supervisor": old})


@pytest.mark.parametrize("state", ["Z", "X"])
def test_dead_procfs_supervisor_is_not_a_restart_authorization(monkeypatch, state):
    fields = [state] + ["0"] * 18 + ["100"]
    monkeypatch.setattr(Path, "read_text", lambda path, **kwargs:
                        "boot-one" if path.name == "boot_id" else "123 (worker) " + " ".join(fields))
    assert engine.process_identity(123) is None


def test_restart_window_reacquires_lock_even_after_failure(monkeypatch):
    calls = []
    monkeypatch.setitem(sys.modules, "fcntl", SimpleNamespace(LOCK_UN=8, LOCK_EX=2,
                                                            flock=lambda handle, mode: calls.append(mode)))
    with pytest.raises(RuntimeError, match="restart failed"):
        with engine.restart_window(object()):
            assert calls == [8]
            raise RuntimeError("restart failed")
    assert calls == [8, 2]


def test_explicit_rollback_cannot_enter_live_restart_window(tmp_path, monkeypatch):
    backup = tmp_path / "attempt"
    backup.mkdir()
    (backup / "transaction.json").write_text(json.dumps({"state": "awaiting_restart"}))
    monkeypatch.setattr(engine, "supervisor_alive", lambda journal: True)
    with pytest.raises(engine.RollbackError, match="Active deployment"):
        engine.recover(backup, None, BootServices())


def test_adoption_rollback_removes_recovery_unit_not_previously_present(lab, tmp_path):
    source, env, layout, services = lab
    cat_path = source / "player_files.json"
    new_cat = json.loads(cat_path.read_text())
    old_cat = copy.deepcopy(new_cat)
    name = "digital-signage-player-recovery.service"
    recovery = source / "services" / name
    recovery_bytes = recovery.read_bytes()
    old_cat["files"] = [e for e in old_cat["files"] if not e["path"].endswith(name)]
    old_cat["units"] = [u for u in old_cat["units"] if u["name"] != name]
    cat_path.write_text(json.dumps(old_cat))
    recovery.unlink()
    _, old_payload, _, _ = package(source, tmp_path, "old-without-gate")
    engine.deployment(old_payload, layout, services, tmp_path / "initial", env)
    before = inventory(layout)
    cat_path.write_text(json.dumps(new_cat))
    recovery.write_bytes(recovery_bytes)
    _, payload, _, _ = package(source, tmp_path, "with-gate")
    with pytest.raises(ValueError, match="explicit migration"):
        engine.deployment(payload, layout, services, tmp_path / "refused")
    services.failure = "restart"
    with pytest.raises(RuntimeError, match="rollback complete"):
        engine.deployment(payload, layout, services, tmp_path / "adoption", adopt_legacy=True)
    assert inventory(layout) == before
    assert not layout.target("user_unit", "services/" + name).exists()
