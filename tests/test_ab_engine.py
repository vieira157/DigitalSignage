"""A/B engine: real files in temporary directories, no root, no systemd.

Interruptions are simulated by aborting the process flow at named
checkpoints and then building a *new* Engine from disk (a "reboot").
Where the host cannot create symlinks (unprivileged Windows) the scenarios
run against RefFilePointer, a test-only pointer that uses the same atomic
os.replace on a regular file; symlink-specific tests are skipped there and
must run on Linux.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from player.ab import engine as ab
from player.ab.signature import (AuthenticationError, OpenSSLRsaSha256Authenticator,
                                 UnconfiguredAuthenticator)

A, B, C = "3.2.1-stable", "3.3.0-ab.1", "3.3.0-ab.2"


def _symlinks_supported(base: Path) -> bool:
    probe = base / "probe-link"
    try:
        os.symlink("x", probe, target_is_directory=True)
    except (OSError, NotImplementedError):
        return False
    os.unlink(probe)
    return True


class RefFilePointer:
    """Test-only pointer: same atomic replace, regular file instead of symlink."""

    def __init__(self, layout: ab.Layout):
        self.current = layout.opt_root / "current.ref"

    def read(self):
        if not os.path.lexists(self.current):
            return "missing", None
        if not self.current.is_file():
            return "foreign", None
        text = self.current.read_text(encoding="utf-8").strip()
        if not text.startswith("releases/"):
            return "foreign", None
        try:
            return "ok", ab.validate_version(text[len("releases/"):])
        except ab.EngineError:
            return "foreign", None

    def is_replaceable(self):
        return not os.path.lexists(self.current) or self.current.is_file()

    def swap(self, version):
        ab.validate_version(version)
        tmp = self.current.with_name(".current.ref.tmp-" + os.urandom(4).hex())
        with open(tmp, "wb") as stream:
            stream.write(f"releases/{version}\n".encode())
            stream.flush()
            os.fsync(stream.fileno())
        ab._replace(tmp, self.current)
        ab.fsync_dir(self.current.parent)

    def temporaries(self):
        return list(self.current.parent.glob(".current.ref.tmp-*"))


class Crash(Exception):
    pass


class Env:
    def __init__(self, tmp: Path):
        self.tmp = tmp
        self.layout = ab.Layout(tmp / "opt/ds-player", tmp / "var/lib/ds-player/updater")
        self.symlinks = _symlinks_supported(tmp)
        # Player data live outside the engine's directories.
        self.data = tmp / "var/lib/ds-player/player"
        self.etc = tmp / "etc/ds-player"
        self.data.mkdir(parents=True)
        self.etc.mkdir(parents=True)
        (self.data / "state.json").write_text('{"schema": 1, "playlist": ["/media/a.mp4"]}')
        (self.data / "cache").mkdir()
        (self.data / "cache/a.mp4").write_bytes(os.urandom(4096))
        (self.etc / "player.env").write_text("DS_DEVICE_TOKEN=synthetic-test-value\n")

    def pointer(self):
        return ab.SymlinkPointer(self.layout) if self.symlinks else RefFilePointer(self.layout)

    def engine(self, crash_at=None, **kw):
        def fault(name):
            if name == crash_at:
                raise Crash(name)
        return ab.Engine(self.layout, pointer=self.pointer(), enforce_root=False,
                         fault=fault if crash_at else None, **kw)

    def source(self, version, *, declare=True, extra=None, label=None):
        root = self.tmp / "src" / (label or version)
        root.mkdir(parents=True)
        files = {"local_player.py": f'PLAYER_VERSION = "{version}"\n'.encode(),
                 "player_local.html": b"<html></html>\n",
                 "services/digital-signage-player.service": b"[Service]\n"}
        files.update(extra or {})
        for name, data in files.items():
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_bytes(data)
        manifest = {"version": version, "channel": "stable", "status": "stable"}
        if declare:
            manifest["files"] = {n: hashlib.sha256(d).hexdigest() for n, d in files.items()}
        (root / "manifest.json").write_text(json.dumps(manifest))
        return root

    def state(self):
        return json.loads(self.layout.state_file.read_text())

    def pending(self):
        return json.loads(self.layout.pending_file.read_text())

    def current(self):
        return self.pointer().read()

    def data_snapshot(self):
        out = {}
        for root in (self.data, self.etc):
            for p in sorted(root.rglob("*")):
                out[str(p)] = hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else "dir"
        return out

    def tamper(self, version, name="local_player.py", data=b"tampered\n"):
        path = self.layout.releases / version / name
        os.chmod(path, 0o644)
        path.write_bytes(data)
        os.chmod(path, 0o444)

    def destroy(self, version):
        ab._force_rmtree(self.layout.releases / version)

    def installed(self, max_attempts=3):
        e = self.engine(max_attempts=max_attempts)
        e.install_initial(self.source(A, declare=False))  # 3.2.1-stable declares no hashes
        return e

    def trial(self, version=B, e=None):
        e = e or self.engine()
        e.prepare_candidate(self.source(version))
        return e.activate(version)


@pytest.fixture
def env(tmp_path):
    return Env(tmp_path)


# 1 ------------------------------------------------------------------------
def test_initial_install_without_previous_release(env):
    e = env.engine()
    assert e.reconcile().outcome == ab.Outcome.EMPTY
    result = e.install_initial(env.source(A, declare=False))
    assert result == ab.Result(ab.Outcome.INSTALLED, A)
    assert env.current() == ("ok", A)
    state = env.state()
    assert (state["active"], state["golden"], state["min_version"], state["previous"]) == (A, A, A, None)
    assert env.engine().reconcile().outcome == ab.Outcome.STABLE
    with pytest.raises(ab.EngineError, match="ALREADY_INITIALIZED"):
        env.engine().install_initial(env.source(A, label="again"))


def test_initial_install_interrupted_before_pointer_is_repaired(env):
    with pytest.raises(Crash):
        env.engine(crash_at="install:after_state").install_initial(env.source(A))
    assert env.current() == ("missing", None)
    result = env.engine().reconcile()
    assert (result.outcome, result.active) == (ab.Outcome.RECOVERED, A)
    assert "pointer_missing" in result.detail and env.current() == ("ok", A)


def test_releases_without_engine_state_are_reported_not_adopted(env):
    env.installed()
    os.unlink(env.layout.state_file)
    assert env.engine().reconcile().outcome == ab.Outcome.STATE_MISSING
    with pytest.raises(ab.EngineError, match="STATE_MISSING"):
        env.engine().install_initial(env.source(A, label="x"))


def test_unreadable_engine_state_takes_no_action(env):
    env.installed()
    env.layout.state_file.write_text("{broken")
    assert env.engine().reconcile().outcome == ab.Outcome.STATE_INVALID
    assert env.current() == ("ok", A)


# 2 ------------------------------------------------------------------------
def test_prepare_candidate_seals_read_only_release(env):
    e = env.installed()
    result = e.prepare_candidate(env.source(B))
    assert (result.outcome, result.active, result.detail) == (ab.Outcome.PREPARED, A, B)
    root = env.layout.releases / B
    seal = json.loads((root / ab.SEAL_NAME).read_text())
    assert set(seal["files"]) == {"manifest.json", "local_player.py", "player_local.html",
                                  "services/digital-signage-player.service"}
    assert e.verify_release(B) == (True, "")
    for path in root.rglob("*"):
        if path.is_file():
            assert not os.stat(path).st_mode & 0o222, path
        elif os.name == "posix":
            assert not os.stat(path).st_mode & 0o222, path
    assert env.current() == ("ok", A) and not env.layout.pending_file.exists()
    # Identical re-prepare is idempotent; different content under the same version is refused.
    assert e.prepare_candidate(env.source(B, label="B-same")).outcome == ab.Outcome.PREPARED
    with pytest.raises(ab.EngineError, match="RELEASE_EXISTS"):
        e.prepare_candidate(env.source(B, label="B-diff", extra={"x.py": b"1"}))


def test_prepare_interrupted_leaves_no_partial_release(env):
    env.installed()
    with pytest.raises(Crash):
        env.engine(crash_at="prepare:before_rename").prepare_candidate(env.source(B))
    assert not (env.layout.releases / B).exists()
    assert not list(env.layout.releases.glob(".staging-*"))
    assert env.engine().reconcile().outcome == ab.Outcome.STABLE


# 3 ------------------------------------------------------------------------
def test_activation_a_to_b(env):
    e = env.installed()
    result = env.trial(B, e)
    assert (result.outcome, result.active) == (ab.Outcome.TRIAL_STARTED, B)
    assert env.current() == ("ok", B)
    pending = env.pending()
    assert (pending["from"], pending["to"], pending["phase"], pending["attempts"]) == (A, B, "activating", 0)
    assert pending["txid"] == result.txid
    assert env.state()["active"] == A  # committed release unchanged during the trial
    with pytest.raises(ab.EngineError, match="NOT_STABLE"):
        e.activate(C)


# 4 ------------------------------------------------------------------------
def test_healthy_confirmation_commits_b(env):
    e = env.installed()
    txid = env.trial(B, e).txid
    with pytest.raises(ab.EngineError, match="NOT_STARTED"):
        e.confirm_healthy(B, txid)
    boot = env.engine().record_boot_attempt()
    assert (boot.outcome, boot.detail) == (ab.Outcome.BOOT_ATTEMPT, "1/3")
    with pytest.raises(ab.EngineError, match="TX_MISMATCH"):
        env.engine().confirm_healthy(B, "0" * 32)
    with pytest.raises(ab.EngineError, match="TX_MISMATCH"):
        env.engine().confirm_healthy(C, txid)
    result = env.engine().confirm_healthy(B, txid)
    assert (result.outcome, result.active) == (ab.Outcome.COMMITTED, B)
    state = env.state()
    assert (state["active"], state["previous"], state["golden"], state["min_version"]) == (B, A, A, B)
    assert not env.layout.pending_file.exists()
    assert env.engine().record_boot_attempt().outcome == ab.Outcome.STABLE
    with pytest.raises(ab.EngineError, match="NO_PENDING"):
        env.engine().confirm_healthy(B, txid)


# 5 ------------------------------------------------------------------------
def test_rollback_b_to_a_after_attempt_limit(env):
    env.installed(max_attempts=2)
    env.trial(B, env.engine(max_attempts=2))
    outcomes = [env.engine().record_boot_attempt() for _ in range(3)]  # each call = a new boot
    assert [o.outcome for o in outcomes] == [ab.Outcome.BOOT_ATTEMPT, ab.Outcome.BOOT_ATTEMPT,
                                             ab.Outcome.ROLLED_BACK]
    assert outcomes[-1].active == A and "attempts_exhausted" in outcomes[-1].detail
    assert env.current() == ("ok", A)
    state = env.state()
    assert state["active"] == A and state["rejected"] == [B] and state["min_version"] == A
    assert not env.layout.pending_file.exists()
    assert (env.layout.releases / B).is_dir()  # kept as evidence, never deleted
    with pytest.raises(ab.EngineError, match="REJECTED_VERSION"):
        env.engine().activate(B)
    assert env.engine().reconcile().outcome == ab.Outcome.STABLE


def test_late_confirmation_after_rollback_is_refused(env):
    env.installed(max_attempts=1)
    txid = env.trial(B, env.engine(max_attempts=1)).txid
    env.engine().record_boot_attempt()
    assert env.engine().record_boot_attempt().outcome == ab.Outcome.ROLLED_BACK
    with pytest.raises(ab.EngineError, match="NO_PENDING"):
        env.engine().confirm_healthy(B, txid)
    assert env.state()["active"] == A


# 6 ------------------------------------------------------------------------
def test_interruption_before_pending_is_written(env):
    e = env.installed()
    e.prepare_candidate(env.source(B))
    with pytest.raises(Crash):
        env.engine(crash_at="activate:before_pending").activate(B)
    assert not env.layout.pending_file.exists() and env.current() == ("ok", A)
    assert env.engine().reconcile().outcome == ab.Outcome.STABLE
    assert env.engine().activate(B).outcome == ab.Outcome.TRIAL_STARTED


# 7 ------------------------------------------------------------------------
def test_interruption_after_pending_before_swap(env):
    e = env.installed()
    e.prepare_candidate(env.source(B))
    with pytest.raises(Crash):
        env.engine(crash_at="activate:after_pending").activate(B)
    assert env.pending()["phase"] == "activating" and env.current() == ("ok", A)
    result = env.engine().reconcile()
    assert (result.outcome, result.active) == (ab.Outcome.ABORTED_BEFORE_SWAP, A)
    assert not env.layout.pending_file.exists() and env.state()["rejected"] == []
    assert env.engine().activate(B).outcome == ab.Outcome.TRIAL_STARTED


# 8 ------------------------------------------------------------------------
def test_interruption_after_swap_continues_trial(env):
    e = env.installed()
    e.prepare_candidate(env.source(B))
    with pytest.raises(Crash):
        env.engine(crash_at="activate:after_swap").activate(B)
    result = env.engine().reconcile()
    assert (result.outcome, result.active) == (ab.Outcome.TRIAL_IN_PROGRESS, B)
    txid = env.pending()["txid"]
    assert env.engine().record_boot_attempt().outcome == ab.Outcome.BOOT_ATTEMPT
    assert env.engine().confirm_healthy(B, txid).outcome == ab.Outcome.COMMITTED


@pytest.mark.parametrize("point", ["confirm:after_phase", "confirm:after_state"])
def test_interrupted_commit_is_completed(env, point):
    e = env.installed()
    txid = env.trial(B, e).txid
    env.engine().record_boot_attempt()
    with pytest.raises(Crash):
        env.engine(crash_at=point).confirm_healthy(B, txid)
    result = env.engine().reconcile()
    assert (result.outcome, result.active) == (ab.Outcome.COMMITTED, B)
    assert env.state()["active"] == B and not env.layout.pending_file.exists()
    assert env.engine().reconcile().outcome == ab.Outcome.STABLE


@pytest.mark.parametrize("point", ["rollback:after_phase", "rollback:after_swap", "rollback:after_state"])
def test_interrupted_rollback_is_completed(env, point):
    env.installed(max_attempts=1)
    env.trial(B, env.engine(max_attempts=1))
    env.engine().record_boot_attempt()
    with pytest.raises(Crash):
        env.engine(crash_at=point).record_boot_attempt()
    result = env.engine().reconcile()
    assert (result.outcome, result.active) == (ab.Outcome.ROLLED_BACK, A)
    assert env.current() == ("ok", A) and env.state()["rejected"] == [B]
    assert env.engine().reconcile().outcome == ab.Outcome.STABLE


# 9 ------------------------------------------------------------------------
INVALID_PENDING = {
    "garbage": b"\x00\xffnot json",
    "truncated": b'{"schema": 1, "txid": "',
    "not_object": b"[1, 2]",
    "missing_fields": b'{"schema": 1}',
    "unsafe_version": json.dumps({"schema": 1, "txid": "a" * 32, "from": A, "to": "../../etc",
                                  "phase": "activating", "attempts": 0, "max_attempts": 3}).encode(),
    "from_not_active": json.dumps({"schema": 1, "txid": "a" * 32, "from": C, "to": B,
                                   "phase": "activating", "attempts": 0, "max_attempts": 3}).encode(),
    "bool_attempts": json.dumps({"schema": 1, "txid": "a" * 32, "from": A, "to": B,
                                 "phase": "activating", "attempts": True, "max_attempts": 3}).encode(),
}


@pytest.mark.parametrize("payload", INVALID_PENDING.values(), ids=INVALID_PENDING.keys())
def test_invalid_pending_with_committed_pointer_is_discarded(env, payload):
    env.installed()
    env.layout.pending_file.write_bytes(payload)
    result = env.engine().reconcile()
    assert (result.outcome, result.active) == (ab.Outcome.PENDING_DISCARDED, A)
    assert env.layout.invalid_pending_file.read_bytes() == payload  # evidence preserved
    assert not env.layout.pending_file.exists() and env.current() == ("ok", A)


def test_invalid_pending_during_trial_returns_to_committed_release(env):
    e = env.installed()
    env.trial(B, e)
    env.layout.pending_file.write_bytes(b'{"schema": 1, "phase": "activ')
    result = env.engine().reconcile()
    assert (result.outcome, result.active) == (ab.Outcome.RECOVERED, A)
    assert "pending_invalid" in result.detail and env.current() == ("ok", A)
    assert env.state()["rejected"] == []  # ambiguous: not blamed on B


# 10 -----------------------------------------------------------------------
def test_missing_pointer_is_repaired_explicitly(env):
    env.installed()
    os.unlink(env.pointer().current)
    result = env.engine().reconcile()
    assert (result.outcome, result.active) == (ab.Outcome.RECOVERED, A)
    assert "pointer_missing" in result.detail


def test_active_release_missing_falls_back_to_previous(env):
    e = env.installed()
    txid = env.trial(B, e).txid
    env.engine().record_boot_attempt()
    env.engine().confirm_healthy(B, txid)
    env.destroy(B)
    result = env.engine().reconcile()
    assert (result.outcome, result.active) == (ab.Outcome.RECOVERED, A)
    assert "active_invalid:missing" in result.detail
    assert env.state()["active"] == A and env.state()["min_version"] == B  # floor kept
    with pytest.raises(ab.EngineError, match="DOWNGRADE"):
        env.engine().prepare_candidate(env.source("3.2.9-stable"))


def test_no_valid_release_is_unrecoverable_without_changes(env):
    env.installed()
    env.destroy(A)
    before = env.current()
    result = env.engine().reconcile()
    assert result.outcome == ab.Outcome.UNRECOVERABLE and env.current() == before


def test_missing_candidate_during_trial_rolls_back(env):
    e = env.installed()
    env.trial(B, e)
    env.destroy(B)
    result = env.engine().record_boot_attempt()
    assert (result.outcome, result.active) == (ab.Outcome.ROLLED_BACK, A)
    assert "candidate_invalid" in result.detail


# 11 -----------------------------------------------------------------------
def test_hash_divergence_in_active_release_recovers_to_previous(env):
    e = env.installed()
    txid = env.trial(B, e).txid
    env.engine().record_boot_attempt()
    env.engine().confirm_healthy(B, txid)
    env.tamper(B)
    result = env.engine().reconcile()
    assert (result.outcome, result.active) == (ab.Outcome.RECOVERED, A)
    assert "hash_mismatch:local_player.py" in result.detail


def test_hash_divergence_in_candidate_rolls_back(env):
    e = env.installed()
    env.trial(B, e)
    env.tamper(B, "player_local.html")
    result = env.engine().record_boot_attempt()
    assert (result.outcome, result.active) == (ab.Outcome.ROLLED_BACK, A)
    assert env.state()["rejected"] == [B]


def test_extra_file_in_release_is_detected(env):
    env.installed()
    root = env.layout.releases / A
    os.chmod(root, 0o755)
    (root / "injected.py").write_bytes(b"import os\n")
    os.chmod(root / "injected.py", 0o444)
    os.chmod(root, 0o555)
    ok, reason = env.engine().verify_release(A)
    assert not ok and reason == "inventory_mismatch"


def test_declared_hash_mismatch_is_refused_at_prepare(env):
    e = env.installed()
    source = env.source(B)
    (source / "local_player.py").write_bytes(b"changed after manifest\n")
    with pytest.raises(ab.EngineError, match="HASH_MISMATCH"):
        e.prepare_candidate(source)
    assert not (env.layout.releases / B).exists()


# 12 -----------------------------------------------------------------------
def _broken_manifest_sources(env):
    missing = env.source(B, label="missing")
    os.unlink(missing / "manifest.json")
    bad_json = env.source(B, label="bad-json")
    (bad_json / "manifest.json").write_text("{nope")
    traversal = env.source(B, label="traversal")
    (traversal / "manifest.json").write_text(json.dumps({"version": "../../../etc"}))
    no_version = env.source(B, label="no-version")
    (no_version / "manifest.json").write_text(json.dumps({"channel": "stable"}))
    incomplete = env.source(B, label="incomplete")
    data = json.loads((incomplete / "manifest.json").read_text())
    data["files"].pop("player_local.html")
    (incomplete / "manifest.json").write_text(json.dumps(data))
    reserved = env.source(B, label="reserved", declare=False, extra={ab.SEAL_NAME: b"{}"})
    unsafe_key = env.source(B, label="unsafe-key")
    data = json.loads((unsafe_key / "manifest.json").read_text())
    data["files"]["../escape"] = data["files"].pop("player_local.html")
    (unsafe_key / "manifest.json").write_text(json.dumps(data))
    return [missing, bad_json, traversal, no_version, incomplete, reserved, unsafe_key]


def test_invalid_manifests_are_refused(env):
    e = env.installed()
    for source in _broken_manifest_sources(env):
        with pytest.raises(ab.EngineError, match="INVALID_MANIFEST"):
            e.prepare_candidate(source)
    assert sorted(p.name for p in env.layout.releases.iterdir()) == [A]


def test_release_with_mismatched_manifest_version_is_invalid(env):
    env.installed()
    root = env.layout.releases / A
    os.chmod(root / "manifest.json", 0o644)
    (root / "manifest.json").write_text(json.dumps({"version": B}))
    ok, reason = env.engine().verify_release(A)
    assert (ok, reason) == (False, "manifest_mismatch")


@pytest.mark.parametrize("value", ["", "1.2", "../1.2.3", "1.2.3/..", "1.2.3-", "1.2.3-.x",
                                   "1.2.3 ", "1.2.3\x00", None, 123, "1.2.3-" + "a" * 60])
def test_versions_are_validated(value):
    with pytest.raises(ab.EngineError, match="INVALID_VERSION"):
        ab.validate_version(value)


def test_version_ordering_matches_existing_packages():
    order = ["3.1.0-remote-mgmt", "3.2.0-stable", "3.2.1-stable", "3.2.3-cache-retention-7d",
             "3.3.0-rc.4", "3.3.0-rc.6", "3.3.0"]
    assert sorted(order, key=ab.version_key) == order


# 13 -----------------------------------------------------------------------
def test_downgrade_below_persisted_minimum_is_refused(env):
    e = env.installed()
    txid = env.trial(B, e).txid
    env.engine().record_boot_attempt()
    env.engine().confirm_healthy(B, txid)
    for version in ("3.2.0-stable", A):
        with pytest.raises(ab.EngineError, match="DOWNGRADE"):
            env.engine().prepare_candidate(env.source(version, label="old-" + version))
    with pytest.raises(ab.EngineError, match="SAME_VERSION"):
        env.engine().prepare_candidate(env.source(B, label="same"))
    with pytest.raises(ab.EngineError, match="DOWNGRADE"):
        env.engine().activate(A)  # previous release exists, but activation is a downgrade
    with pytest.raises(ab.EngineError, match="DOWNGRADE"):
        env.engine().raise_min_version(A)
    env.engine().raise_min_version("3.4.0")
    with pytest.raises(ab.EngineError, match="DOWNGRADE"):
        env.engine().prepare_candidate(env.source(C))


# 14 -----------------------------------------------------------------------
def test_golden_release_is_preserved_and_used_last(env):
    e = env.installed()
    for version in (B, C):
        txid = env.trial(version, env.engine()).txid
        env.engine().record_boot_attempt()
        env.engine().confirm_healthy(version, txid)
    state = env.state()
    assert (state["active"], state["previous"], state["golden"]) == (C, B, A)
    assert env.engine().verify_release(A) == (True, "")
    env.tamper(C)
    env.destroy(B)
    result = env.engine().reconcile()
    assert (result.outcome, result.active) == (ab.Outcome.RECOVERED, A)
    assert env.current() == ("ok", A) and env.state()["golden"] == A


def test_golden_promotion_requires_committed_active(env):
    e = env.installed()
    txid = env.trial(B, e).txid
    with pytest.raises(ab.EngineError, match="NOT_STABLE"):
        env.engine().promote_golden(B)
    env.engine().record_boot_attempt()
    env.engine().confirm_healthy(B, txid)
    with pytest.raises(ab.EngineError, match="NOT_STABLE"):
        env.engine().promote_golden(A)
    env.engine().promote_golden(B)
    assert env.state()["golden"] == B


# 15 -----------------------------------------------------------------------
def test_player_data_untouched_by_every_transition(env):
    before = env.data_snapshot()
    e = env.installed(max_attempts=1)
    txid = env.trial(B, env.engine(max_attempts=1)).txid
    env.engine().record_boot_attempt()
    env.engine().confirm_healthy(B, txid)
    env.trial(C, env.engine(max_attempts=1))
    env.engine().record_boot_attempt()
    assert env.engine().record_boot_attempt().outcome == ab.Outcome.ROLLED_BACK
    env.layout.pending_file.write_text("{bad")
    env.engine().reconcile()
    env.tamper(B)
    assert env.engine().reconcile().outcome == ab.Outcome.RECOVERED
    assert env.data_snapshot() == before
    # The engine wrote only inside its two roots (plus the sources the test built).
    touched = {p.relative_to(env.tmp).parts[:2] for p in env.tmp.rglob("*") if p.is_file()}
    assert touched <= {("opt", "ds-player"), ("var", "lib"), ("etc", "ds-player"), ("src", A),
                       ("src", B), ("src", C)}


# security / concurrency ---------------------------------------------------
def test_concurrent_engine_is_refused(env):
    e = env.installed()
    with e._locked():
        with pytest.raises(ab.EngineError, match="LOCKED"):
            env.engine().reconcile()


def test_engine_policy_bounds():
    with pytest.raises(ab.EngineError):
        ab.Engine(ab.Layout(Path("x"), Path("y")), max_attempts=0)


def test_source_symlink_is_refused(env):
    if not env.symlinks:
        pytest.skip("host cannot create symlinks; covered on Linux")
    e = env.installed()
    source = env.source(B, declare=False)
    os.symlink("/etc/passwd", source / "link.py")
    with pytest.raises(ab.EngineError, match="UNSAFE_SOURCE"):
        e.prepare_candidate(source)


def test_symlinked_state_file_is_not_trusted(env):
    if not env.symlinks:
        pytest.skip("host cannot create symlinks; covered on Linux")
    env.installed()
    real = env.tmp / "elsewhere.json"
    real.write_text(env.layout.state_file.read_text())
    os.unlink(env.layout.state_file)
    os.symlink(real, env.layout.state_file)
    assert env.engine().reconcile().outcome == ab.Outcome.STATE_INVALID


def test_symlink_pointer_is_relative_and_swapped_atomically(env):
    if not env.symlinks:
        pytest.skip("host cannot create symlinks; covered on Linux")
    e = env.installed()
    assert os.readlink(env.layout.current) == f"releases/{A}"
    env.trial(B, e)
    assert os.readlink(env.layout.current) == f"releases/{B}"
    assert (env.layout.current / "manifest.json").is_file()
    assert not list(env.layout.opt_root.glob(".current.tmp-*"))


def test_foreign_object_at_pointer_path_is_never_deleted(env):
    if not env.symlinks:
        pytest.skip("host cannot create symlinks; covered on Linux")
    env.installed()
    os.unlink(env.layout.current)
    env.layout.current.mkdir()
    (env.layout.current / "keep.txt").write_text("unknown data")
    result = env.engine().reconcile()
    assert result.outcome == ab.Outcome.UNRECOVERABLE
    assert (env.layout.current / "keep.txt").read_text() == "unknown data"


# signature interface -------------------------------------------------------
def test_unconfigured_authenticator_refuses(tmp_path):
    with pytest.raises(AuthenticationError):
        UnconfiguredAuthenticator().verify(tmp_path / "p.zip", tmp_path / "p.zip.sig")


def _openssl():
    found = shutil.which("openssl")
    fallback = Path("C:/Program Files/Git/usr/bin/openssl.exe")
    return found or (str(fallback) if fallback.is_file() else None)


def test_openssl_adapter_matches_existing_contract(tmp_path):
    openssl = _openssl()
    if not openssl:
        pytest.skip("openssl unavailable")
    keys = tmp_path / "keys"
    keys.mkdir()
    private, public, other = keys / "private.pem", keys / "public.pem", keys / "other.pem"
    run = lambda *a: subprocess.run([openssl, *a], check=True, capture_output=True)
    run("genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048", "-out", str(private))
    run("pkey", "-in", str(private), "-pubout", "-out", str(public))
    run("genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048", "-out", str(tmp_path / "o.pem"))
    run("pkey", "-in", str(tmp_path / "o.pem"), "-pubout", "-out", str(other))
    package, signature = tmp_path / "p.zip", tmp_path / "p.zip.sig"
    package.write_bytes(b"PK synthetic package")
    run("dgst", "-sha256", "-sign", str(private), "-out", str(signature), str(package))
    OpenSSLRsaSha256Authenticator(public, openssl=openssl, require_root_owned=False).verify(package, signature)
    with pytest.raises(AuthenticationError):
        OpenSSLRsaSha256Authenticator(other, openssl=openssl, require_root_owned=False).verify(package, signature)
    package.write_bytes(b"PK synthetic package, tampered")
    with pytest.raises(AuthenticationError):
        OpenSSLRsaSha256Authenticator(public, openssl=openssl, require_root_owned=False).verify(package, signature)
    signature.write_bytes(b"")
    with pytest.raises(AuthenticationError, match="size"):
        OpenSSLRsaSha256Authenticator(public, openssl=openssl, require_root_owned=False).verify(package, signature)
