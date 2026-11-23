"""A/B release package format ``ab-1`` (stdlib only).

Shared by the device updater (extraction before sealing) and the server
validator (``deploy/release_validation.py``), so both apply identical rules.

Package = ZIP of regular files only, with ``manifest.json`` declaring:

    {"package_format": "ab-1", "version": "...", "channel": "stable|candidate",
     "status": "stable|draft", "min_server_version": "...",
     "restart_required": true,
     "target": {"os": "linux", "python_min": "3.11",
                "architectures": ["aarch64", "armv7l", "x86_64"]},
     "entrypoint": "local_player.py",
     "capabilities": ["web_direct", ...],       # optional; copied from PLAYER_CAPABILITIES
     "files": {"<path>": "<sha256>", ...}}      # every member except manifest

``capabilities`` is validated for format only (unique lowercase identifiers),
never against a fixed list: an updater that cannot update itself must still
accept packages that declare capabilities introduced later.

The package never carries installer, sudoers, units or updater code: those
are installed administratively (bootstrap/install_player.sh).
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import stat
import zipfile
from pathlib import Path

try:
    from player.ab import engine as ab
except ImportError:  # installed layout: /usr/local/lib/ds-updater/ab/
    from ab import engine as ab  # type: ignore[no-redef]

PACKAGE_FORMAT = "ab-1"
MAX_MEMBERS = 256
MAX_MEMBER_BYTES = 32 * 1024 * 1024
MAX_TOTAL_BYTES = ab.MAX_TOTAL_BYTES
MAX_RATIO = 200
ARCHITECTURES = {"aarch64", "armv7l", "x86_64"}
FORBIDDEN_NAMES = {"player.env", "sudoers"}
FORBIDDEN_PREFIXES = ("media/", "cache/", "logs/", "state", "etc/", "systemd/")
CAPABILITY_RE = re.compile(r"[a-z][a-z0-9_]{0,31}\Z")
MAX_CAPABILITIES = 32


class PackageError(Exception):
    def __init__(self, code: str, message: str = ""):
        super().__init__(f"{code}: {message}" if message else code)
        self.code = code


def is_ab_manifest(manifest) -> bool:
    return isinstance(manifest, dict) and manifest.get("package_format") == PACKAGE_FORMAT


def validate_manifest(manifest, expected_version: str | None = None) -> dict:
    if not is_ab_manifest(manifest):
        raise PackageError("PKG_FORMAT", "package_format must be ab-1")
    try:
        version = ab.validate_version(manifest.get("version"))
        ab.validate_version(manifest.get("min_server_version"))
    except ab.EngineError as exc:
        raise PackageError("PKG_VERSION", str(exc)) from exc
    if expected_version is not None and version != expected_version:
        raise PackageError("PKG_VERSION", "manifest version differs from requested version")
    if (manifest.get("channel"), manifest.get("status")) not in {("stable", "stable"), ("candidate", "draft")}:
        raise PackageError("PKG_CHANNEL", "invalid channel/status")
    if manifest.get("restart_required") is not True:
        raise PackageError("PKG_POLICY", "restart_required must be true")
    target = manifest.get("target")
    if (not isinstance(target, dict) or target.get("os") != "linux"
            or not isinstance(target.get("architectures"), list) or not target["architectures"]
            or not set(target["architectures"]) <= ARCHITECTURES
            or target.get("python_min") not in {"3.10", "3.11"}):
        raise PackageError("PKG_TARGET", "invalid target compatibility")
    if manifest.get("entrypoint") != "local_player.py":
        raise PackageError("PKG_ENTRYPOINT", "entrypoint must be local_player.py")
    validate_capabilities(manifest.get("capabilities", []))
    files = manifest.get("files")
    if not isinstance(files, dict) or "local_player.py" not in files:
        raise PackageError("PKG_INVENTORY", "files inventory missing")
    for name, value in files.items():
        try:
            ab.safe_relative(name)
        except ab.EngineError as exc:
            raise PackageError("PKG_PATH", str(exc)) from exc
        if not isinstance(value, str) or not ab.SHA256_RE.fullmatch(value):
            raise PackageError("PKG_INVENTORY", "invalid digest for " + name)
        _forbidden(name)
    return manifest


def validate_capabilities(values) -> list[str]:
    """Format check only: list of unique identifiers (see module docstring)."""
    if (not isinstance(values, (list, tuple)) or len(values) > MAX_CAPABILITIES
            or not all(isinstance(v, str) and CAPABILITY_RE.fullmatch(v) for v in values)
            or len(set(values)) != len(values)):
        raise PackageError("PKG_CAPABILITIES", "capabilities must be unique lowercase identifiers")
    return list(values)


def manifest_capabilities(manifest) -> set[str]:
    """Capabilities of a validated ab-1 manifest; empty for RC/legacy packages."""
    if not is_ab_manifest(manifest):
        return set()
    return set(validate_capabilities(manifest.get("capabilities", [])))


def _forbidden(name: str) -> None:
    lowered = name.casefold()
    if (lowered.rsplit("/", 1)[-1] in FORBIDDEN_NAMES or lowered.startswith(FORBIDDEN_PREFIXES)
            or lowered.endswith((".service", ".timer", ".path", ".env")) or lowered == ab.SEAL_NAME.casefold()):
        raise PackageError("PKG_FORBIDDEN", name)


def read_manifest(package: Path) -> dict:
    """Read only manifest.json from a ZIP (bounded); never extracts."""
    try:
        with zipfile.ZipFile(package) as archive:
            info = archive.getinfo("manifest.json")
            if info.file_size > ab.MAX_JSON_BYTES:
                raise PackageError("PKG_MANIFEST", "manifest too large")
            value = json.loads(archive.read(info).decode("utf-8"))
    except KeyError as exc:
        raise PackageError("PKG_MANIFEST", "manifest.json missing") from exc
    except (zipfile.BadZipFile, UnicodeDecodeError, ValueError) as exc:
        raise PackageError("PKG_MANIFEST", "unreadable manifest") from exc
    if not isinstance(value, dict):
        raise PackageError("PKG_MANIFEST", "manifest must be an object")
    return value


def safe_extract(package: Path, destination: Path, expected_version: str | None = None) -> dict:
    """Extract an ab-1 package into a new empty directory.

    Refuses: absolute/traversal/backslash names, directories entries with
    content, symlinks, special files, duplicates (case-insensitive), files
    not in the manifest inventory, digest mismatch, size/ratio bombs.
    """
    destination = Path(destination)
    try:
        archive = zipfile.ZipFile(package)
    except (zipfile.BadZipFile, OSError) as exc:
        raise PackageError("PKG_ZIP", str(exc)) from exc
    with archive:
        entries = archive.infolist()
        if not entries or len(entries) > MAX_MEMBERS:
            raise PackageError("PKG_LIMIT", "member count")
        seen, total = set(), 0
        members = []
        for info in entries:
            name = info.filename
            if info.is_dir():
                raise PackageError("PKG_MEMBER", "directory entries are not allowed: " + name[:80])
            try:
                ab.safe_relative(name)
            except ab.EngineError as exc:
                raise PackageError("PKG_PATH", name[:80]) from exc
            mode = info.external_attr >> 16
            if stat.S_IFMT(mode) not in (0, stat.S_IFREG):
                raise PackageError("PKG_MEMBER", "non-regular member: " + name)
            if info.flag_bits & 0x1:
                raise PackageError("PKG_MEMBER", "encrypted member: " + name)
            if name.casefold() in seen:
                raise PackageError("PKG_MEMBER", "duplicate member: " + name)
            seen.add(name.casefold())
            if info.file_size > MAX_MEMBER_BYTES:
                raise PackageError("PKG_LIMIT", "member too large: " + name)
            if info.compress_size and info.file_size / max(info.compress_size, 1) > MAX_RATIO:
                raise PackageError("PKG_LIMIT", "compression ratio: " + name)
            total += info.file_size
            if total > MAX_TOTAL_BYTES:
                raise PackageError("PKG_LIMIT", "total size")
            members.append(info)
        if "manifest.json" not in seen:
            raise PackageError("PKG_MANIFEST", "manifest.json missing")
        manifest = validate_manifest(json.loads(archive.read("manifest.json").decode("utf-8")), expected_version)
        declared = set(manifest["files"])
        if {m.filename for m in members} - {"manifest.json"} != declared:
            raise PackageError("PKG_INVENTORY", "archive members differ from manifest inventory")
        os.mkdir(destination, 0o700)
        for info in members:
            target = destination.joinpath(*info.filename.split("/"))
            target.parent.mkdir(parents=True, exist_ok=True)
            digest = hashlib.sha256()
            written = 0
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
            fd = os.open(target, flags, 0o600)
            with os.fdopen(fd, "wb") as out, archive.open(info) as source:
                for block in iter(lambda: source.read(1024 * 1024), b""):
                    written += len(block)
                    if written > info.file_size:
                        raise PackageError("PKG_LIMIT", "member grew while extracting")
                    digest.update(block)
                    out.write(block)
            mode = info.external_attr >> 16
            if mode & 0o100:
                os.chmod(target, 0o700)
            if info.filename != "manifest.json" and not ab.same_digest(digest.hexdigest(), manifest["files"][info.filename]):
                raise PackageError("PKG_HASH", info.filename)
    return manifest


def build_package(source: Path, output: Path, version: str, *, channel="stable", status="stable",
                  min_server_version="2.4.0-rc.4", architectures=("aarch64", "armv7l", "x86_64"),
                  python_min="3.11") -> str:
    """Deterministic ab-1 ZIP from a release source directory. Returns SHA-256."""
    source = Path(source)
    files = {name: path for name, path in ab.inventory(source).items()
             if "__pycache__/" not in name and not name.endswith((".pyc", ".pyo"))}
    files.pop("manifest.json", None)
    template = {}
    if (source / "manifest.json").is_file():
        template = json.loads((source / "manifest.json").read_text(encoding="utf-8"))
    manifest = dict(template)
    manifest.update({
        "package_format": PACKAGE_FORMAT, "version": ab.validate_version(version), "channel": channel,
        "status": status, "min_server_version": min_server_version, "restart_required": True,
        "target": {"os": "linux", "python_min": python_min, "architectures": sorted(architectures)},
        "entrypoint": "local_player.py",
        "files": {name: ab.file_digest(path) for name, path in sorted(files.items())},
    })
    for name in manifest["files"]:
        _forbidden(name)
    declared = _declared_player_version(files.get("local_player.py"))
    if declared != version:
        raise PackageError("PKG_VERSION", f"PLAYER_VERSION {declared!r} differs from {version}")
    # The signed manifest always mirrors what the runtime itself declares.
    manifest["capabilities"] = sorted(validate_capabilities(list(_declared_capabilities(files["local_player.py"]))))
    validate_manifest(manifest, version)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        entries = [("manifest.json", (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode(), 0o644)]
        entries += [(n, p.read_bytes(), 0o755 if os.stat(p).st_mode & 0o100 else 0o644) for n, p in sorted(files.items())]
        for name, data, mode in entries:
            info = zipfile.ZipInfo(name, date_time=(2020, 1, 1, 0, 0, 0))
            info.external_attr = (stat.S_IFREG | mode) << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, data)
    Path(output).write_bytes(buffer.getvalue())
    return hashlib.sha256(buffer.getvalue()).hexdigest()


def _declared_player_version(path):
    if path is None:
        raise PackageError("PKG_ENTRYPOINT", "local_player.py missing")
    import ast
    tree = ast.parse(Path(path).read_text(encoding="utf-8"))
    values = [ast.literal_eval(n.value) for n in tree.body if isinstance(n, ast.Assign)
              and any(isinstance(t, ast.Name) and t.id == "PLAYER_VERSION" for t in n.targets)]
    return values[0] if len(values) == 1 else None


def _declared_capabilities(path) -> tuple:
    """PLAYER_CAPABILITIES literal of the runtime; absent means none."""
    import ast
    tree = ast.parse(Path(path).read_text(encoding="utf-8"))
    values = [ast.literal_eval(n.value) for n in tree.body if isinstance(n, ast.Assign)
              and any(isinstance(t, ast.Name) and t.id == "PLAYER_CAPABILITIES" for t in n.targets)]
    if len(values) > 1:
        raise PackageError("PKG_CAPABILITIES", "PLAYER_CAPABILITIES declared more than once")
    return tuple(values[0]) if values else ()


def main(argv=None) -> int:
    """python -m player.ab.package build <release-src> <out.zip> <version> [--candidate]

    Assinatura: feita fora deste comando pelo administrador, no formato
    existente: openssl dgst -sha256 -sign <privada.pem> -out <out.zip.sig> <out.zip>
    """
    import sys
    args = list(sys.argv[1:] if argv is None else argv)
    candidate = "--candidate" in args
    args = [a for a in args if a != "--candidate"]
    if len(args) != 4 or args[0] != "build":
        print(main.__doc__, file=sys.stderr)
        return 2
    _, source, output, version = args
    if Path(output).exists():
        print(f"{output} já existe", file=sys.stderr)
        return 1
    digest = build_package(Path(source), Path(output), version,
                           channel="candidate" if candidate else "stable",
                           status="draft" if candidate else "stable")
    print(f"{digest}  {output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
