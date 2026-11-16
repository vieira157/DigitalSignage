"""ab-1 package format: build, hostile ZIP extraction, server-side validation."""
from __future__ import annotations

import hashlib
import json
import os
import stat

import pytest

from player.ab import package as abpkg
from deploy import release_validation as rv
import ab_support as sup

V = sup.RUNTIME_VERSION
REG = stat.S_IFREG | 0o644


def test_real_runtime_builds_and_extracts(tmp_path):
    package, digest = sup.build(tmp_path, V)
    assert digest == hashlib.sha256(package.read_bytes()).hexdigest()
    manifest = abpkg.safe_extract(package, tmp_path / "out", V)
    assert manifest["package_format"] == "ab-1" and manifest["version"] == V
    assert set(manifest["files"]) == {"local_player.py", "player_local.html"}
    assert (tmp_path / "out/local_player.py").read_text(encoding="utf-8").count(f'PLAYER_VERSION = "{V}"') == 1
    # Deterministic build: same input, same bytes.
    again = abpkg.build_package(sup.release_source(tmp_path / "again", V), tmp_path / "again.zip", V)
    assert again == digest


def test_build_refuses_mismatched_player_version(tmp_path):
    source = sup.release_source(tmp_path, V)
    with pytest.raises(abpkg.PackageError, match="PKG_VERSION"):
        abpkg.build_package(source, tmp_path / "x.zip", "3.4.0-ab.9")


@pytest.mark.parametrize("name", ["player.env", "services/ds-player.service", "x.timer", "sudoers",
                                  "etc/sudoers.d/x", "media/a.mp4", "AB_SEAL.json"])
def test_build_refuses_runtime_or_privileged_files(tmp_path, name):
    with pytest.raises(abpkg.PackageError, match="PKG_FORBIDDEN"):
        sup.build(tmp_path, V, extra={name: b"x"})


def _hostile(tmp_path, members, files_for_manifest=None, manifest=None):
    data = {"local_player.py": f'PLAYER_VERSION = "{V}"\n'.encode()}
    data.update(files_for_manifest or {})
    manifest = manifest or sup.ab_manifest(V, data)
    plain = [(n, d, REG) for n, d in data.items()]
    return sup.raw_zip(tmp_path / "hostile.zip", plain + members, manifest)


@pytest.mark.parametrize("member,code", [
    (("../escape.py", b"x", REG), "PKG_PATH"),
    (("/etc/passwd", b"x", REG), "PKG_PATH"),
    # zipfile on Windows rewrites "\\" to "/"; either way the member is refused.
    (("a\\b.py", b"x", REG), "PKG_PATH|PKG_INVENTORY"),
    (("link.py", b"/etc/shadow", stat.S_IFLNK | 0o777), "PKG_MEMBER"),
    (("fifo", b"", stat.S_IFIFO | 0o644), "PKG_MEMBER"),
    (("LOCAL_PLAYER.PY", b"x", REG), "PKG_MEMBER"),
    (("dir/", b"", stat.S_IFDIR | 0o755), "PKG_MEMBER"),
    (("undeclared.py", b"x", REG), "PKG_INVENTORY"),
])
def test_hostile_members_are_refused(tmp_path, member, code):
    with pytest.raises(abpkg.PackageError, match=code):
        abpkg.safe_extract(_hostile(tmp_path, [member]), tmp_path / "out", V)
    assert not (tmp_path / "out").exists() or code in {"PKG_HASH"}


def test_digest_mismatch_is_refused(tmp_path):
    data = {"local_player.py": f'PLAYER_VERSION = "{V}"\n'.encode()}
    manifest = sup.ab_manifest(V, data)
    manifest["files"]["local_player.py"] = "0" * 64
    package = sup.raw_zip(tmp_path / "p.zip", [(n, d, REG) for n, d in data.items()], manifest)
    with pytest.raises(abpkg.PackageError, match="PKG_HASH"):
        abpkg.safe_extract(package, tmp_path / "out", V)


def test_manifest_problems_are_refused(tmp_path):
    data = {"local_player.py": b"x"}
    cases = {
        "no_manifest": None,
        "rc_format": {"version": V, "files": {}},
        "wrong_version": sup.ab_manifest("3.4.0-ab.2", data),
        "bad_target": dict(sup.ab_manifest(V, data), target={"os": "windows"}),
        "no_restart": dict(sup.ab_manifest(V, data), restart_required=False),
    }
    for label, manifest in cases.items():
        package = sup.raw_zip(tmp_path / f"{label}.zip", [("local_player.py", b"x", REG)], manifest)
        with pytest.raises(abpkg.PackageError):
            abpkg.safe_extract(package, tmp_path / f"out-{label}", V)


def test_size_and_ratio_limits(tmp_path, monkeypatch):
    big = b"\0" * (1024 * 1024)
    data = {"local_player.py": b"x", "blob.bin": big}
    package = sup.raw_zip(tmp_path / "bomb.zip", [(n, d, REG) for n, d in data.items()], sup.ab_manifest(V, data))
    with pytest.raises(abpkg.PackageError, match="PKG_LIMIT"):
        abpkg.safe_extract(package, tmp_path / "out", V)  # ratio > 200
    monkeypatch.setattr(abpkg, "MAX_RATIO", 10 ** 9)
    monkeypatch.setattr(abpkg, "MAX_MEMBER_BYTES", 1024)
    with pytest.raises(abpkg.PackageError, match="PKG_LIMIT"):
        abpkg.safe_extract(package, tmp_path / "out2", V)


def test_server_validator_accepts_ab_and_keeps_rc_rules(tmp_path, monkeypatch):
    if not sup.openssl():
        pytest.skip("openssl unavailable")
    keys = sup.Keys(tmp_path / "keys")
    monkeypatch.setenv("PATH", str(os.path.dirname(keys.tool)) + os.pathsep + os.environ.get("PATH", ""))
    monkeypatch.setenv("DS_RELEASE_TRUST_KEY", str(keys.public))
    import player.player_release as rc
    if os.name == "posix":  # the RC verifier insists on a root-owned key
        from types import SimpleNamespace
        original = rc.Path.stat
        monkeypatch.setattr(rc.Path, "stat", lambda p, *a, **k: SimpleNamespace(st_uid=0, st_mode=0o100644, st_size=os.lstat(p).st_size)
                            if p in (keys.public, keys.public.parent) else original(p, *a, **k))
    package, digest = sup.build(tmp_path, "3.4.0", channel="stable", status="stable")
    package = package.rename(tmp_path / "pkg.zip")
    signature = keys.sign(package)
    work = tmp_path / "work"
    work.mkdir()
    evidence = rv.validate(package, signature, "3.4.0", "production", "production", "2.4.0-rc.4", work)
    assert evidence["sha256"] == digest and evidence["manifest"]["package_format"] == "ab-1"
    # Packages carrying sudoers/units never reach the A/B branch as valid.
    hostile = sup.raw_zip(tmp_path / "h.zip", [("local_player.py", b"x", REG), ("sudoers", b"ALL", REG)],
                          sup.ab_manifest("3.4.0", {"local_player.py": b"x", "sudoers": b"ALL"}))
    with pytest.raises(ValueError, match="REL_STRUCTURE"):
        rv.unpack_any(hostile, work / "h", hashlib.sha256(hostile.read_bytes()).hexdigest(), "3.4.0")
    # A manifest without package_format still goes through the unchanged RC unpack.
    legacy = sup.raw_zip(tmp_path / "rc.zip", [("local_player.py", b"x", REG)], {"version": "3.4.0"})
    with pytest.raises((ValueError, KeyError, FileNotFoundError)):
        rv.unpack_any(legacy, work / "rc", hashlib.sha256(legacy.read_bytes()).hexdigest(), "3.4.0")
