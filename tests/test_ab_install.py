"""Units and installer (installer runs only in --test-root mode; no real install)."""
from __future__ import annotations

import getpass
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

import ab_support as sup

UNITS = sup.ROOT / "player/ab/systemd"
INSTALLER = sup.ROOT / "bootstrap/install_player.sh"


def unit(path):
    sections, current = {}, None
    for line in (UNITS / path).read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line.startswith("[") and line.endswith("]"):
            current = sections.setdefault(line[1:-1], [])
        elif line and not line.startswith("#") and "=" in line:
            current.append(tuple(line.split("=", 1)))
    return sections


def values(section, key):
    return [v for k, v in section if k == key]


def test_player_user_unit():
    u = unit("user/ds-player.service")
    service = u["Service"]
    assert values(service, "ExecStart") == ["/usr/bin/python3 -B -E -s /opt/ds-player/current/local_player.py"]
    assert values(service, "Restart") == ["always"] and values(service, "NoNewPrivileges") == ["yes"]
    assert values(service, "EnvironmentFile") == ["/etc/ds-player/player.env"]
    assert values(u["Unit"], "ConditionUser") == ["@PLAYER_USER@"]
    assert values(u["Install"], "WantedBy") == ["default.target"]
    # No GUI ordering: the HTTP endpoint must come up without a graphical session.
    assert not values(u["Unit"], "After") and not values(service, "ExecStartPre")


def test_restart_path_watches_pointer_only():
    path = unit("user/ds-player-restart.path")
    assert values(path["Path"], "PathChanged") == ["/opt/ds-player/current"]
    assert values(path["Path"], "Unit") == ["ds-player-restart.service"]
    restart = unit("user/ds-player-restart.service")["Service"]
    assert values(restart, "ExecStart")[-1] == "/usr/bin/systemctl --user restart ds-player.service"


def test_system_units_order_and_privilege():
    boot = unit("system/ds-updater-boot.service")
    assert "systemd-user-sessions.service" in values(boot["Unit"], "Before")
    assert values(boot["Service"], "ExecStart")[0].endswith("ds_updater.py boot")
    assert not any("network" in v for v in values(boot["Unit"], "After") + values(boot["Unit"], "Wants"))
    tick = unit("system/ds-updater.service")
    assert values(tick["Service"], "Type") == ["oneshot"] and values(tick["Service"], "ProtectSystem") == ["full"]
    timer = unit("system/ds-updater.timer")
    assert values(timer["Timer"], "OnUnitInactiveSec") and values(timer["Install"], "WantedBy") == ["timers.target"]
    for path in UNITS.rglob("*"):
        if path.is_file():
            text = path.read_text(encoding="utf-8")
            assert "sudo" not in text and "/home/" not in text, path


def test_installer_has_no_sudoers_or_tofu():
    text = INSTALLER.read_text(encoding="utf-8")
    assert "sudoers" not in text.replace("Não cria linha em sudoers", "")
    assert "NOPASSWD" not in text and "chown -R" not in text
    assert "--release-key-fingerprint" in text and "openssl dgst -sha256 -verify" in text
    assert "read -rsp" in text and '--code) die' in text   # provisioning code never in argv


posix_only = pytest.mark.skipif(sys.platform != "linux" or not shutil.which("bash") or not sup.openssl(),
                                reason="installer test-root run needs Linux, bash and openssl")


def _install(tmp_path, **override):
    keys = sup.Keys(tmp_path / "keys")
    package, _ = sup.build(tmp_path / "pkg", sup.RUNTIME_VERSION)
    signature = keys.sign(package)
    token = tmp_path / "token"
    token.write_text("synthetic-device-token\n")
    root = tmp_path / "root"
    root.mkdir()
    args = {"--server": "http://192.0.2.10:8000", "--tv-id": "tv-lab01", "--player-user": getpass.getuser(),
            "--package": str(package), "--signature": str(signature), "--release-public-key": str(keys.public),
            "--release-key-fingerprint": keys.fingerprint(), "--device-token-file": str(token),
            "--source": str(sup.ROOT), "--test-root": str(root)}
    args.update(override)
    command = ["bash", str(INSTALLER), "--lab-http"]
    for key, value in args.items():
        if value is not None:
            command += [key, value]
    done = subprocess.run(command, capture_output=True, text=True, timeout=120, cwd=tmp_path)
    return done, root, keys


def mode(path):
    return stat.S_IMODE(os.lstat(path).st_mode)


@posix_only
def test_installer_test_root_layout(tmp_path):
    done, r, keys = _install(tmp_path)
    assert done.returncode == 0, done.stderr
    v = sup.RUNTIME_VERSION
    expected = {"opt/ds-player": 0o755, "opt/ds-player/releases": 0o755, "etc/ds-player": 0o755,
                "etc/ds-player/trust": 0o755, "var/lib/ds-player": 0o755, "var/lib/ds-player/updater": 0o700,
                "var/lib/ds-player/player": 0o750, "usr/local/lib/ds-updater": 0o755,
                "etc/ds-player/player.env": 0o640, "etc/ds-player/trust/release-public.pem": 0o644,
                f"opt/ds-player/releases/{v}": 0o555, f"opt/ds-player/releases/{v}/local_player.py": 0o444}
    assert {p: mode(r / p) for p in expected} == expected
    assert os.readlink(r / "opt/ds-player/current") == f"releases/{v}"
    assert (r / "etc/ds-player/trust/release-public.pem").read_bytes() == keys.public.read_bytes()
    env = (r / "etc/ds-player/player.env").read_text()
    assert "DS_DEVICE_TOKEN=synthetic-device-token" in env and "DS_TV_ID=TV-LAB01" in env
    assert f"DS_PLAYER_USER={getpass.getuser()}" in env
    for name in ("ds_updater.py", "ab/engine.py", "ab/package.py", "ab/signature.py"):
        source = sup.ROOT / ("player/" + name if name == "ds_updater.py" else "player/" + name)
        assert (r / "usr/local/lib/ds-updater" / name).read_bytes() == source.read_bytes()
    user_unit = (r / "etc/systemd/user/ds-player.service").read_text()
    assert f"ConditionUser={getpass.getuser()}" in user_unit and "@PLAYER_USER@" not in user_unit
    for unit_name in ("ds-updater.service", "ds-updater.timer", "ds-updater-boot.service"):
        assert (r / "etc/systemd/system" / unit_name).is_file()
    everything = [p for p in r.rglob("*") if p.is_file() and not p.is_symlink()]
    assert not any("sudoers" in str(p) for p in r.rglob("*"))
    assert not any(b"NOPASSWD" in p.read_bytes() for p in everything)
    # Installed updater + engine accept the result as a sealed, stable install.
    sys.path.insert(0, str(r / "usr/local/lib/ds-updater"))
    try:
        from player.ab import engine as ab
        layout = ab.Layout(r / "opt/ds-player", r / "var/lib/ds-player/updater")
        assert ab.Engine(layout, enforce_root=False).reconcile().outcome == ab.Outcome.STABLE
    finally:
        sys.path.pop(0)


@posix_only
@pytest.mark.parametrize("case", ["wrong_fingerprint", "bad_signature", "planted_module"])
def test_installer_refusals(tmp_path, case):
    if case == "wrong_fingerprint":
        done, r, _ = _install(tmp_path, **{"--release-key-fingerprint": "0" * 64})
        assert done.returncode != 0 and "impressão digital" in done.stderr
    elif case == "bad_signature":
        other = tmp_path / "other.sig"
        other.write_bytes(b"\0" * 256)
        done, r, _ = _install(tmp_path, **{"--signature": str(other)})
        assert done.returncode != 0 and "assinatura" in done.stderr
    else:
        for package in ("ab", "player", "player/ab"):  # both import names the helpers try
            (tmp_path / package).mkdir()
            (tmp_path / package / "__init__.py").write_text("raise SystemExit('PLANTED MODULE IMPORTED')\n")
        done, r, _ = _install(tmp_path)
        assert done.returncode == 0 and "PLANTED" not in done.stdout + done.stderr
        return
    assert not (r / "opt/ds-player").exists() and not (r / "etc/ds-player").exists()


@posix_only
def test_installer_requires_root_without_test_root(tmp_path):
    if os.geteuid() == 0:
        pytest.skip("running as root")
    done, _, _ = _install(tmp_path, **{"--test-root": None})
    assert done.returncode != 0 and "execute como root" in done.stderr
