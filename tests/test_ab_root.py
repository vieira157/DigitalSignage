"""Root-only checks (UID 0). Skipped for regular users.

Run administratively, only this file:
    sudo python3 -m pytest -q -p no:cacheprovider tests/test_ab_root.py
Everything happens under a fresh root-owned directory in /tmp; nothing is
installed and no system configuration is touched.
"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
from pathlib import Path

import pytest

from player import ds_updater as up
from player.ab import engine as ab
from player.ab import package as abpkg
import ab_support as sup

pytestmark = pytest.mark.skipif(sys.platform != "linux" or os.geteuid() != 0, reason="requires UID 0 on Linux")
NOBODY = 65534
V = sup.RUNTIME_VERSION


@pytest.fixture
def base():
    # The updater runs under its systemd units with UMask=0022 (asserted in
    # test_ab_install.py). The server update tool runs this suite with umask
    # 077, which would make the engine's new directories unreadable by the
    # Player user; reproduce the units' umask instead of inheriting the caller's.
    previous = os.umask(0o022)
    path = Path(tempfile.mkdtemp(prefix="ds-ab-root-", dir="/tmp"))
    os.chmod(path, 0o755)
    try:
        yield path
    finally:
        os.umask(previous)
        ab._force_rmtree(path)


def _installed(base):
    layout = ab.Layout(base / "opt/ds-player", base / "var/lib/ds-player/updater")
    package, _ = sup.build(base / "pkg", V)
    abpkg.safe_extract(package, base / "tree", V)
    engine = ab.Engine(layout, enforce_root=True, trust_anchor=base)
    assert engine.install_initial(base / "tree").outcome == ab.Outcome.INSTALLED
    return layout, engine


def _as_nobody(action) -> str:
    """Run ``action`` in a child with UID/GID 65534; return the exception name or 'OK'."""
    read, write = os.pipe()
    pid = os.fork()
    if pid == 0:
        os.close(read)
        try:
            os.setgroups([])
            os.setgid(NOBODY)
            os.setuid(NOBODY)
            action()
            result = "OK"
        except BaseException as exc:  # noqa: BLE001
            result = type(exc).__name__
        os.write(write, result.encode())
        os._exit(0)
    os.close(write)
    os.waitpid(pid, 0)
    with os.fdopen(read) as stream:
        return stream.read()


def test_release_is_root_owned_and_sealed(base):
    layout, engine = _installed(base)
    for path in [layout.releases / V, *(layout.releases / V).rglob("*")]:
        info = os.lstat(path)
        assert info.st_uid == 0 and info.st_gid == 0 and not info.st_mode & 0o222, path
    assert engine.verify_release(V) == (True, "")
    os.chown(layout.releases / V / "local_player.py", NOBODY, -1)
    ok, reason = engine.verify_release(V)
    assert not ok and reason.startswith("writable:")


def test_player_user_cannot_modify_release_state_or_pointer(base):
    layout, _ = _installed(base)
    os.chmod(layout.state_dir, 0o700)
    release = layout.releases / V
    attempts = {
        "write_release_file": lambda: open(release / "local_player.py", "a").close(),
        "create_in_release": lambda: open(release / "x.py", "w").close(),
        "replace_pointer": lambda: os.replace(layout.releases, layout.opt_root / "current"),
        "symlink_pointer": lambda: os.symlink("/tmp", layout.opt_root / "evil"),
        "write_state": lambda: open(layout.state_dir / "pending.json", "w").close(),
        "read_state": lambda: open(layout.state_dir / "ab_state.json").read(),
    }
    results = {name: _as_nobody(action) for name, action in attempts.items()}
    assert results == {name: "PermissionError" for name in attempts}
    assert _as_nobody(lambda: open(release / "local_player.py").read()) == "OK"   # readable, runnable


@pytest.mark.parametrize("tamper", ["owner", "group_write"])
def test_untrusted_directories_refused_as_root(base, tamper):
    layout, _ = _installed(base)
    if tamper == "owner":
        os.chown(layout.state_dir, NOBODY, -1)
    else:
        os.chmod(layout.releases, 0o775)
    with pytest.raises(ab.EngineError, match="UNTRUSTED_DIR"):
        ab.Engine(layout, enforce_root=True, trust_anchor=base).reconcile()


def test_root_config_and_key_ownership(base):
    etc = base / "etc/ds-player"
    etc.mkdir(parents=True)
    os.chmod(base / "etc", 0o755)
    env = etc / "player.env"
    env.write_text("DS_SERVER_BASE=http://192.0.2.1\nDS_TV_ID=TV1\nDS_DEVICE_TOKEN=t\nDS_PLAYER_USER=nobody\n")
    os.chmod(env, 0o640)
    os.chown(env, 0, NOBODY)
    assert up.load_config(env, enforce_root=True, anchor=base).tv_id == "TV1"
    os.chmod(env, 0o644)
    with pytest.raises(up.UpdaterError, match="CONFIG_UNSAFE"):
        up.load_config(env, enforce_root=True, anchor=base)
    os.chmod(env, 0o640)
    os.chown(env, NOBODY, NOBODY)
    with pytest.raises(up.UpdaterError, match="CONFIG_UNSAFE"):
        up.load_config(env, enforce_root=True, anchor=base)
    key = etc / "release-public.pem"
    shutil.copyfile(sup.Keys(base / "keys").public, key)
    os.chown(key, NOBODY, -1)
    with pytest.raises(up.UpdaterError, match="CONFIG_UNSAFE"):
        up.load_authenticator(key, enforce_root=True, anchor=base)
