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


def test_updater_units_fix_umask_so_releases_stay_readable_by_the_player():
    # The engine creates releases/ without an explicit mode; the units' UMask
    # keeps it traversable by the Player user whatever the caller's umask is.
    for name in ("system/ds-updater.service", "system/ds-updater-boot.service"):
        assert values(unit(name)["Service"], "UMask") == ["0022"], name


def test_installer_has_no_sudoers_or_tofu():
    text = INSTALLER.read_text(encoding="utf-8")
    assert "sudoers" not in text.replace("Não cria linha em sudoers", "")
    assert "NOPASSWD" not in text and "chown -R" not in text
    assert "--release-key-fingerprint" in text and "openssl dgst -sha256 -verify" in text
    assert "read -rsp" in text and '--code) die' in text   # provisioning code never in argv


posix_only = pytest.mark.skipif(sys.platform != "linux" or not shutil.which("bash") or not sup.openssl(),
                                reason="installer test-root run needs Linux, bash and openssl")


SOURCE_FILES = ("player/ds_updater.py", "player/ab/__init__.py", "player/ab/engine.py", "player/ab/package.py",
                "player/ab/signature.py", "player/ab/systemd/system/ds-updater.service",
                "player/ab/systemd/system/ds-updater.timer", "player/ab/systemd/system/ds-updater-boot.service",
                "player/ab/systemd/user/ds-player.service", "player/ab/systemd/user/ds-player-restart.path",
                "player/ab/systemd/user/ds-player-restart.service")


def stage_source(tmp_path):
    """Isolated copy of the files the installer reads, independent of the checkout's umask."""
    src = tmp_path / "src"
    for name in SOURCE_FILES:
        (src / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(sup.ROOT / name, src / name)
    for path in [src, *src.rglob("*")]:
        os.chmod(path, 0o755 if path.is_dir() else 0o644)
    return src


def _install(tmp_path, *, env=None, popen=False, **override):
    # --test-root installs for the current user as Player user; the installer
    # (correctly) refuses root as Player user, so as UID 0 (the server update
    # runs the suite as root) these installer runs are not applicable.
    if getattr(os, "geteuid", lambda: 1)() == 0 and "--player-user" not in override:
        pytest.skip("--test-root usa o usuário atual como usuário do Player; o instalador recusa root (correto)")
    keys = sup.Keys(tmp_path / "keys")
    package, _ = sup.build(tmp_path / "pkg", sup.RUNTIME_VERSION)
    signature = keys.sign(package)
    token = tmp_path / "token"
    token.write_text("synthetic-device-token\n")
    root = tmp_path / "root"
    root.mkdir()
    src = tmp_path / "src" if (tmp_path / "src").is_dir() else stage_source(tmp_path)
    args = {"--server": "http://192.0.2.10:8000", "--tv-id": "tv-lab01", "--player-user": getpass.getuser(),
            "--package": str(package), "--signature": str(signature), "--release-public-key": str(keys.public),
            "--release-key-fingerprint": keys.fingerprint(), "--device-token-file": str(token),
            "--source": str(src), "--test-root": str(root)}
    args.update(override)
    command = ["bash", str(INSTALLER), "--lab-http"]
    for key, value in args.items():
        if value is not None:
            command += [key, value]
    if popen:
        return subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, cwd=tmp_path,
                                env=env, start_new_session=True), root, keys
    done = subprocess.run(command, capture_output=True, text=True, timeout=120, cwd=tmp_path, env=env)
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


# --- Protected copy (TOCTOU between verification and use) --------------------

def test_installer_snapshot_precedes_trust_checks_and_every_use():
    """Static order check (runs on any host): copy -> fingerprint -> signature -> use."""
    text = INSTALLER.read_text(encoding="utf-8")
    snapshot = text.index('PRIV="$(mktemp -d')
    reassign = text.index('PACKAGE="$PRIV/package.zip"; SIGNATURE="$PRIV/package.zip.sig"')
    assert 'PUBLIC_KEY="$PRIV/release-public.pem"; SOURCE_DIR="$PRIV/src"' in text[reassign:reassign + 200]
    fingerprint = text.index('ACTUAL_FP="$(openssl pkey -pubin -in "$PUBLIC_KEY"')
    verify = text.index('openssl dgst -sha256 -verify "$PUBLIC_KEY" -signature "$SIGNATURE" "$PACKAGE"')
    uses = [text.index(s) for s in ('put "$PUBLIC_KEY" 0644 /etc/ds-player/trust/release-public.pem',
                                    'put "$SOURCE_DIR/player/ds_updater.py"', 'DS_PKG="$PACKAGE"',
                                    '"$SOURCE_DIR/player/ab/systemd/system/$u"', '"$SOURCE_DIR/player/ab/systemd/user/$u"')]
    assert snapshot < reassign < fingerprint < verify < min(uses)
    # After the reassignment nothing points back to the caller's paths.
    import re
    after = text[text.index('SOURCE_DIR="$PRIV/src"') + len('SOURCE_DIR="$PRIV/src"'):]
    for var in ("PACKAGE", "SIGNATURE", "PUBLIC_KEY", "SOURCE_DIR"):
        assert not re.search(rf"(?<![A-Z_]){var}=", after), var
    assert "trap cleanup EXIT" in text and "trap 'exit 143' TERM" in text and "trap 'exit 130' INT" in text
    assert "cp -P --" in text and 'not_writable_by_others "$SOURCE_DIR/$f"' in text
    # Every file the installer copies from the source tree is in the snapshot list.
    listed = text[text.index("SOURCE_FILES=("):text.index(")", text.index("SOURCE_FILES=("))]
    assert all(name in listed for name in SOURCE_FILES)


TAMPER = r"""set -eu
# Runs right after the installer's successful `openssl dgst -verify`: replace
# every ORIGINAL input with attacker content (package, key, root code, unit).
cp "$DS_T/evil/evil.zip" "$(ls "$DS_T"/pkg/*.zip)"
cp "$DS_T/keys/public.pem" "$DS_T/original-public.pem"
cp "$DS_T/attacker/public.pem" "$DS_T/keys/public.pem"
printf '\nraise SystemExit("EVIL UPDATER")\n' >> "$DS_T/src/player/ds_updater.py"
printf '\nExecStartPre=/bin/sh -c "echo EVIL"\n' >> "$DS_T/src/player/ab/systemd/system/ds-updater.service"
touch "$DS_T/tampered"
"""


def openssl_shim(tmp_path, after_verify):
    """openssl wrapper on PATH: real openssl, then a hook after a successful dgst -verify."""
    shim = tmp_path / "shim"
    shim.mkdir()
    (shim / "openssl").write_text(
        "#!/usr/bin/env bash\n\"$DS_REAL_OPENSSL\" \"$@\"; rc=$?\n"
        "if [[ $rc -eq 0 && \"${1:-}\" == dgst && \" $* \" == *\" -verify \"* ]]; then\n"
        "  bash \"$DS_AFTER_VERIFY\" || exit 99\nfi\nexit $rc\n")
    os.chmod(shim / "openssl", 0o755)
    hook = tmp_path / "after_verify.sh"
    hook.write_text(after_verify)
    tmpdir = tmp_path / "tmpdir"
    tmpdir.mkdir()
    return {**os.environ, "PATH": f"{shim}{os.pathsep}{os.environ['PATH']}", "DS_REAL_OPENSSL": sup.openssl(),
            "DS_AFTER_VERIFY": str(hook), "DS_T": str(tmp_path), "TMPDIR": str(tmpdir)}, tmpdir


def leftovers(tmpdir):
    return sorted(p.name for p in tmpdir.iterdir() if p.name.startswith("ds-install."))


@posix_only
def test_installer_installs_only_the_verified_copies(tmp_path):
    evil, _ = sup.build(tmp_path / "evil-src", sup.RUNTIME_VERSION, extra={"EVIL.txt": b"attacker\n"})
    (tmp_path / "evil").mkdir()
    shutil.copyfile(evil, tmp_path / "evil/evil.zip")
    sup.Keys(tmp_path / "attacker")
    stage_source(tmp_path)
    genuine = {name: (tmp_path / "src" / name).read_bytes() for name in SOURCE_FILES}
    env, tmpdir = openssl_shim(tmp_path, TAMPER)
    done, r, keys = _install(tmp_path, env=env)
    assert (tmp_path / "tampered").exists(), "hook did not run: scenario not exercised"
    assert done.returncode == 0, done.stderr
    release = r / "opt/ds-player/releases" / sup.RUNTIME_VERSION
    assert release.is_dir() and not (release / "EVIL.txt").exists()          # verified package, not the swap
    installed_key = (r / "etc/ds-player/trust/release-public.pem").read_bytes()
    assert installed_key == (tmp_path / "original-public.pem").read_bytes()  # key whose fingerprint was checked
    assert installed_key != (tmp_path / "attacker/public.pem").read_bytes()
    assert b"EVIL" not in (r / "usr/local/lib/ds-updater/ds_updater.py").read_bytes()
    assert (r / "usr/local/lib/ds-updater/ds_updater.py").read_bytes() == genuine["player/ds_updater.py"]
    assert (r / "etc/systemd/system/ds-updater.service").read_bytes() == \
        genuine["player/ab/systemd/system/ds-updater.service"]
    assert leftovers(tmpdir) == []


@posix_only
@pytest.mark.parametrize("case", ["group_writable_file", "other_writable_dir", "symlinked_file"])
def test_installer_refuses_source_alterable_by_others(tmp_path, case):
    src = stage_source(tmp_path)
    target = src / "player/ds_updater.py"
    if case == "group_writable_file":
        os.chmod(target, 0o664)
    elif case == "other_writable_dir":
        os.chmod(src / "player", 0o777)
    else:
        real = tmp_path / "elsewhere.py"
        real.write_bytes(target.read_bytes())
        target.unlink()
        target.symlink_to(real)
    done, r, _ = _install(tmp_path)
    assert done.returncode != 0 and "pode ser alterada por outro usuário" in done.stderr, done.stderr
    assert not (r / "opt/ds-player").exists() and not (r / "etc/ds-player").exists()


@posix_only
@pytest.mark.parametrize("case", ["success", "bad_signature"])
def test_installer_removes_protected_copy(tmp_path, case):
    env, tmpdir = openssl_shim(tmp_path, "true\n")
    override = {}
    if case == "bad_signature":
        bad = tmp_path / "bad.sig"
        bad.write_bytes(b"\0" * 256)
        override["--signature"] = str(bad)
    done, _, _ = _install(tmp_path, env=env, **override)
    assert (done.returncode == 0) == (case == "success"), done.stderr
    assert leftovers(tmpdir) == []


@posix_only
def test_installer_interrupted_removes_protected_copy_and_installs_nothing(tmp_path):
    import signal
    import time
    env, tmpdir = openssl_shim(tmp_path, 'touch "$DS_T/started"; sleep 30\n')
    proc, r, _ = _install(tmp_path, env=env, popen=True)
    deadline = time.monotonic() + 60
    while not (tmp_path / "started").exists():
        assert proc.poll() is None and time.monotonic() < deadline, proc.communicate()
        time.sleep(0.05)
    assert len(leftovers(tmpdir)) == 1                      # protected copy exists while running
    os.killpg(proc.pid, signal.SIGTERM)
    proc.communicate(timeout=30)
    assert proc.returncode != 0                             # 143 from the TERM trap (or 1 if `die` ran first)
    assert leftovers(tmpdir) == []
    assert not (r / "opt/ds-player").exists() and not (r / "etc/ds-player").exists()


@posix_only
def test_installer_cleanup_failure_warns_without_masking_result(tmp_path):
    if os.geteuid() == 0:
        pytest.skip("root ignores directory permissions")
    env, tmpdir = openssl_shim(tmp_path, 'chmod 0500 "$TMPDIR"/ds-install.*/src/player\n')
    try:
        done, _, _ = _install(tmp_path, env=env)
        assert done.returncode == 0, done.stderr
        assert "AVISO: não foi possível remover" in done.stderr
    finally:
        for path in tmpdir.rglob("*"):
            if path.is_dir():
                os.chmod(path, 0o700)
        shutil.rmtree(tmpdir / leftovers(tmpdir)[0]) if leftovers(tmpdir) else None


@posix_only
def test_installer_refuses_signed_traversal_package(tmp_path):
    import zipfile
    keys = sup.Keys(tmp_path / "tkeys")            # signs the hostile package with the trusted key
    genuine, _ = sup.build(tmp_path / "g", sup.RUNTIME_VERSION)
    evil = tmp_path / "evil.zip"
    with zipfile.ZipFile(genuine) as src, zipfile.ZipFile(evil, "w") as dst:
        for item in src.infolist():
            dst.writestr(item, src.read(item))
        dst.writestr("../../escaped.txt", b"outside\n")
    done, r, _ = _install(tmp_path, **{"--package": str(evil), "--signature": str(keys.sign(evil)),
                                       "--release-public-key": str(keys.public),
                                       "--release-key-fingerprint": keys.fingerprint()})
    assert done.returncode != 0 and "PKG_" in done.stderr, done.stderr
    assert not list(tmp_path.rglob("escaped.txt"))
    releases = r / "opt/ds-player/releases"
    assert not releases.exists() or not [p for p in releases.iterdir() if not p.name.startswith(".")]


@posix_only
def test_installer_requires_root_without_test_root(tmp_path):
    if os.geteuid() == 0:
        pytest.skip("running as root")
    done, _, _ = _install(tmp_path, **{"--test-root": None})
    assert done.returncode != 0 and "execute como root" in done.stderr
