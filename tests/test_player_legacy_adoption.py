"""Offline first adoption and service validation, exclusively synthetic."""
import copy
import subprocess

import pytest

from test_player_release import engine, lab, package, inventory, installed


@pytest.mark.parametrize("active,enabled", [(True, True), (False, True), (True, False)])
def test_legacy_adoption_refuses_running_or_enabled_service(lab, tmp_path, active, enabled):
    source, env, layout, services = lab
    layout.player.mkdir(parents=True)
    (layout.player / "local_player.py").write_text("# synthetic legacy\n")
    (layout.player / "player.env").write_bytes(env.read_bytes())
    before = inventory(layout)
    def require_offline():
        if active or enabled:
            raise RuntimeError("stop and disable required")
    services.require_offline_migration = require_offline
    _, payload, _, _ = package(source, tmp_path)
    with pytest.raises(RuntimeError, match="stop and disable"):
        engine.deployment(payload, layout, services, tmp_path / "backup", adopt_legacy=True)
    assert inventory(layout) == before
    assert not (tmp_path / "backup").exists()


def test_legacy_adoption_preserves_identity_and_validates_before_enable(lab, tmp_path):
    source, env, layout, services = lab
    layout.player.mkdir(parents=True)
    (layout.player / "local_player.py").write_text("# synthetic legacy\n")
    config = b"DS_TV_ID=PCP01\nDS_DEVICE_TOKEN=synthetic-only\nDS_SERVER_BASE=http://example.invalid\n"
    (layout.player / "player.env").write_bytes(config)
    (layout.player / "cache").mkdir()
    (layout.player / "cache/valid.bin").write_bytes(b"cached")
    (layout.player / "state.json").write_text('{"identity":"PCP01"}')
    services.require_offline_migration = lambda: services.calls.append("offline")
    def validate(layout, cat):
        assert layout.target("user_unit", "services/digital-signage-player-recovery.service").is_file()
        assert "apply" not in services.calls
        services.calls.append("validate-units")
    services.validate_units = validate
    _, payload, _, _ = package(source, tmp_path)
    with pytest.raises(ValueError, match="Legacy"):
        engine.deployment(payload, layout, services, tmp_path / "refused")
    engine.deployment(payload, layout, services, tmp_path / "backup", adopt_legacy=True)
    assert services.calls.index("offline") < services.calls.index("validate-units") < services.calls.index("apply")
    assert (layout.player / "player.env").read_bytes() == config
    assert (layout.player / "cache/valid.bin").read_bytes() == b"cached"
    assert (layout.player / "state.json").read_text() == '{"identity":"PCP01"}'


def test_invalid_recovery_units_roll_back_before_start(lab, tmp_path):
    source, _, layout, services = installed(lab, tmp_path)
    before = inventory(layout)
    services.calls.clear()
    def invalid(*args):
        raise RuntimeError("synthetic systemd-analyze failure")
    services.validate_units = invalid
    _, payload, _, _ = package(source, tmp_path)
    with pytest.raises(RuntimeError, match="rollback complete"):
        engine.deployment(payload, layout, services, tmp_path / "attempt")
    assert "apply" not in services.calls
    assert inventory(layout) == before


@pytest.mark.parametrize("available,fails", [(False, False), (True, True), (True, False)])
def test_native_analyzer_checks_both_scopes(lab, monkeypatch, available, fails):
    source, _, layout, _ = lab
    services = engine.SystemServices("arvedi", 1000, "unused")
    calls = []
    monkeypatch.setattr(engine.shutil, "which", lambda name: "/usr/bin/systemd-analyze" if available else None)
    def run(args, **kwargs):
        calls.append(args)
        if fails:
            raise subprocess.CalledProcessError(1, args)
    monkeypatch.setattr(engine.subprocess, "run", run)
    if not available or fails:
        with pytest.raises((RuntimeError, subprocess.CalledProcessError)):
            services.validate_units(layout, engine.catalog(source))
    else:
        services.validate_units(layout, engine.catalog(source))
        assert len(calls) == 2
        assert "--user" in calls[0] and "arvedi" in calls[0]
        assert "--user" not in calls[1]
        assert all("verify" in args for args in calls)
