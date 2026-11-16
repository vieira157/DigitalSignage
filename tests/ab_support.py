"""Shared helpers for the A/B integration tests (real files, real RSA keys)."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import subprocess
import zipfile
from pathlib import Path

from player.ab import engine as ab
from player.ab import package as abpkg

ROOT = Path(__file__).resolve().parents[1]
RUNTIME_SRC = ROOT / "player" / "ab" / "release"
RUNTIME_VERSION = "3.4.0-ab.1"


def openssl() -> str | None:
    found = shutil.which("openssl")
    fallback = Path("C:/Program Files/Git/usr/bin/openssl.exe")
    return found or (str(fallback) if fallback.is_file() else None)


def symlinks_supported(base: Path) -> bool:
    probe = base / ".probe-link"
    try:
        os.symlink("x", probe, target_is_directory=True)
    except (OSError, NotImplementedError):
        return False
    os.unlink(probe)
    return True


class RefFilePointer:
    """Test-only pointer for hosts without symlink privilege (same atomic replace)."""

    def __init__(self, layout: ab.Layout):
        self.current = layout.opt_root / "current.ref"

    def read(self):
        if not os.path.lexists(self.current):
            return "missing", None
        text = self.current.read_text(encoding="utf-8").strip()
        try:
            return "ok", ab.validate_version(text.removeprefix("releases/"))
        except ab.EngineError:
            return "foreign", None

    def is_replaceable(self):
        return True

    def swap(self, version):
        tmp = self.current.with_name(".current.ref.tmp-" + os.urandom(4).hex())
        tmp.write_text(f"releases/{version}\n", encoding="utf-8")
        ab._replace(tmp, self.current)

    def temporaries(self):
        return list(self.current.parent.glob(".current.ref.tmp-*"))


def pointer_for(layout: ab.Layout, base: Path):
    return ab.SymlinkPointer(layout) if symlinks_supported(base) else RefFilePointer(layout)


class Keys:
    def __init__(self, directory: Path):
        self.tool = openssl()
        directory.mkdir(parents=True, exist_ok=True)
        self.private, self.public = directory / "private.pem", directory / "public.pem"
        self._run("genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048", "-out", str(self.private))
        self._run("pkey", "-in", str(self.private), "-pubout", "-out", str(self.public))

    def _run(self, *args):
        return subprocess.run([self.tool, *args], check=True, capture_output=True)

    def sign(self, package: Path) -> Path:
        signature = Path(str(package) + ".sig")
        self._run("dgst", "-sha256", "-sign", str(self.private), "-out", str(signature), str(package))
        return signature

    def fingerprint(self) -> str:
        der = self._run("pkey", "-pubin", "-in", str(self.public), "-outform", "DER").stdout
        return hashlib.sha256(der).hexdigest()


def release_source(base: Path, version: str, *, extra: dict | None = None) -> Path:
    """Copy of the real runtime with PLAYER_VERSION set to ``version``."""
    target = base / f"src-{version}"
    target.mkdir(parents=True)
    text = (RUNTIME_SRC / "local_player.py").read_text(encoding="utf-8")
    assert f'PLAYER_VERSION = "{RUNTIME_VERSION}"' in text
    (target / "local_player.py").write_text(
        text.replace(f'PLAYER_VERSION = "{RUNTIME_VERSION}"', f'PLAYER_VERSION = "{version}"'), encoding="utf-8")
    shutil.copyfile(RUNTIME_SRC / "player_local.html", target / "player_local.html")
    for name, data in (extra or {}).items():
        (target / name).parent.mkdir(parents=True, exist_ok=True)
        (target / name).write_bytes(data)
    return target


def build(base: Path, version: str, extra: dict | None = None, **kw) -> tuple[Path, str]:
    out = base / f"digital-signage-player-{version}.zip"
    digest = abpkg.build_package(release_source(base, version, extra=extra), out, version, **kw)
    return out, digest


def raw_zip(path: Path, members: list[tuple[str, bytes, int]], manifest: dict | None = None) -> Path:
    """Hand-made ZIP for hostile-archive tests; mode is the full st_mode."""
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        if manifest is not None:
            info = zipfile.ZipInfo("manifest.json")
            info.external_attr = (stat.S_IFREG | 0o644) << 16
            archive.writestr(info, json.dumps(manifest))
        for name, data, mode in members:
            info = zipfile.ZipInfo(name)
            info.external_attr = mode << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, data)
    return path


def ab_manifest(version: str, files: dict) -> dict:
    return {"package_format": "ab-1", "version": version, "channel": "stable", "status": "stable",
            "min_server_version": "2.4.0-rc.4", "restart_required": True, "entrypoint": "local_player.py",
            "target": {"os": "linux", "python_min": "3.11", "architectures": ["aarch64", "x86_64"]},
            "files": {n: hashlib.sha256(d).hexdigest() for n, d in files.items()}}
