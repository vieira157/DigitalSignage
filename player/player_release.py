#!/usr/bin/python3
"""Player package and reversible deployment engine (stdlib only).

Importing this module has no filesystem, network or service side effects.
The JSON catalog is shared by packaging, installation and rollback.
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import json
import os
import platform
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import subprocess
import tempfile
import time
import urllib.request
import uuid
import zipfile
from contextlib import contextmanager, nullcontext

CATALOG = "player_files.json"
MANIFEST = "manifest.json"
MAX_BYTES = 64 * 1024 * 1024
VERSION = re.compile(r"\d+\.\d+\.\d+(?:-[A-Za-z0-9.-]+)?\Z")


def version_key(value):
    if not isinstance(value, str) or not VERSION.fullmatch(value):
        raise ValueError("Invalid version")
    main, _, suffix = value.partition("-")
    return (tuple(map(int, main.split("."))), not bool(suffix),
            tuple((0, int(p)) if p.isdigit() else (1, p) for p in suffix.split(".")))


def compatible(data, server_version, system="linux", machine="aarch64", python_version=(3, 10)):
    if version_key(server_version) < version_key(data["min_server_version"]):
        raise ValueError("Destination server version is incompatible")
    target = data["target"]
    if system.lower() != target["os"] or machine.lower() not in target["architectures"]:
        raise ValueError("Destination OS/architecture is incompatible")
    if tuple(python_version[:2]) < tuple(map(int, target["python_min"].split("."))):
        raise ValueError("Destination Python version is incompatible")


def resolve_account(user, lookup):
    try:
        account = lookup(user)
    except KeyError as exc:
        raise ValueError("Target user does not exist") from exc
    home = Path(account.pw_dir)
    if account.pw_uid == 0 or not home.is_absolute() or home == Path(home.anchor) or not home.is_dir() or home.is_symlink():
        raise ValueError("Invalid target user HOME")
    if os.name == "posix" and home.stat().st_uid != account.pw_uid:
        raise ValueError("Target HOME ownership mismatch")
    return account


def digest(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def verify_release_signature(package, signature, key=Path("/etc/digital-signage/player-release-public.pem")):
    """The device trusts a locally installed key, never a key supplied by a server."""
    safe_target(key)
    info = key.stat()
    if os.name == "posix" and (info.st_uid != 0 or info.st_mode & 0o022):
        raise ValueError("Release trust key must be root-owned and not writable by others")
    parent_info = key.parent.stat()
    if os.name == "posix" and (parent_info.st_uid != 0 or parent_info.st_mode & 0o022):
        raise ValueError("Release trust directory must be root-owned and not writable by others")
    if Path(signature).stat().st_size > 16384:
        raise ValueError("Invalid release signature size")
    subprocess.run(["openssl", "dgst", "-sha256", "-verify", str(key),
                    "-signature", str(signature), str(package)],
                   check=True, capture_output=True, timeout=30)


def relative(name):
    if not isinstance(name, str) or not name or "\\" in name or ":" in name:
        raise ValueError("Invalid catalog/archive path")
    path = PurePosixPath(name)
    if path.is_absolute() or any(p in {"", ".", ".."} for p in name.split("/")):
        raise ValueError("Unsafe catalog/archive path")
    return name


def catalog(root, value=None):
    if value is None:
        value = json.loads((Path(root) / CATALOG).read_text(encoding="utf-8"))
    if value.get("schema") != 1 or not isinstance(value.get("files"), list):
        raise ValueError("Unsupported catalog")
    seen = set()
    targets = {"player", "watchdog", "maintenance", "maintenance_catalog", "user_unit",
               "system_unit", "system_timer"}
    for entry in value["files"]:
        name = relative(entry["path"])
        if name.casefold() in seen or type(entry.get("required")) is not bool:
            raise ValueError("Duplicate/invalid catalog entry")
        seen.add(name.casefold())
        if entry.get("mode") not in {"0644", "0755"}:
            raise ValueError("Invalid file mode")
        if not entry.get("targets") or not set(entry["targets"]) <= targets:
            raise ValueError("Invalid install target")
        if name.split("/")[0] in {"media", "logs", "backups", "packages", "cache"} or name.endswith(".env"):
            raise ValueError("Runtime data must not be packaged")
    # Control files cannot be omitted by a malformed catalog.
    for name in (CATALOG, MANIFEST, "local_player.py", "player_release.py"):
        if not any(e["path"] == name and e["required"] for e in value["files"]):
            raise ValueError("Missing required control file: " + name)
    if value.get("configuration") != [{"path": "player.env", "targets": ["player", "system_env"], "mode": "0600"}]:
        raise ValueError("Unsupported configuration contract")
    if value.get("generated") != [{"kind": "sudoers", "target": "etc/sudoers.d/digital-signage-player", "mode": "0440"}]:
        raise ValueError("Unsupported generated-file contract")
    units_seen = set()
    for unit in value.get("units", []):
        if unit.get("scope") not in {"user", "system"} or not re.fullmatch(r"digital-signage-[a-z-]+\.(service|timer)", unit.get("name", "")):
            raise ValueError("Invalid unit")
        key = (unit["scope"], unit["name"])
        if key in units_seen or type(unit.get("enable")) is not bool or type(unit.get("start")) is not bool:
            raise ValueError("Duplicate/invalid unit policy")
        units_seen.add(key)
    expected_units = set()
    for entry in value["files"]:
        for target in entry["targets"]:
            if target in {"user_unit", "system_unit", "system_timer"}:
                if not entry["required"]:
                    raise ValueError("Installed units must be required")
                expected_units.add(("user" if target == "user_unit" else "system", PurePosixPath(entry["path"]).name))
    if not expected_units or units_seen != expected_units:
        raise ValueError("Unit policy does not match catalog files")
    return value


def manifest(root, expected_version=None, verify=True):
    root = Path(root)
    cat = catalog(root)
    data = json.loads((root / MANIFEST).read_text(encoding="utf-8"))
    version = data.get("version", "")
    if data.get("schema") != 1 or not VERSION.fullmatch(version):
        raise ValueError("Invalid manifest schema/version")
    if expected_version is not None and version != expected_version:
        raise ValueError("Manifest version differs from requested version")
    if data.get("status") not in {"draft", "stable"} or data.get("channel") not in {"candidate", "stable"}:
        raise ValueError("Invalid release channel/status")
    if not VERSION.fullmatch(data.get("min_server_version", "")):
        raise ValueError("Invalid minimum server version")
    if data.get("restart_required") is not True:
        raise ValueError("restart_required must be true for this engine")
    target = data.get("target", {})
    if (target.get("os") != "linux" or target.get("python_min") != "3.10"
            or not target.get("architectures")
            or not set(target["architectures"]) <= {"aarch64", "armv7l", "x86_64"}):
        raise ValueError("Invalid target compatibility contract")
    if data["channel"] == "candidate" and data["status"] != "draft":
        raise ValueError("Candidate release must be draft")
    names = set()
    for entry in cat["files"]:
        path = root / entry["path"]
        if path.is_symlink() or any(p.is_symlink() for p in path.parents if p != root.parent):
            raise ValueError("Symlink in package")
        if not path.is_file():
            if entry["required"]:
                raise ValueError("Required file missing: " + entry["path"])
            continue
        names.add(entry["path"])
    # Validate Python syntax and mandatory local imports without executing package code.
    for name in names:
        if name.endswith(".py"):
            tree = ast.parse((root / name).read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                modules = ([node.module] if isinstance(node, ast.ImportFrom) else
                           [a.name for a in node.names] if isinstance(node, ast.Import) else [])
                for module in modules:
                    local = (module or "").split(".")[0] + ".py"
                    if local in {"stability_agent.py", "player_release.py", "web_content.py"} and local not in names:
                        raise ValueError("Required imported module missing: " + local)
            if name == "local_player.py":
                declared = [ast.literal_eval(n.value) for n in tree.body if isinstance(n, ast.Assign)
                            and any(isinstance(t, ast.Name) and t.id == "PLAYER_VERSION" for t in n.targets)]
                if declared != [version]:
                    raise ValueError("PLAYER_VERSION differs from manifest")
    if verify:
        hashes = data.get("files", {})
        if set(hashes) != names - {MANIFEST}:
            raise ValueError("Incomplete manifest file inventory")
        for name, value in hashes.items():
            if digest(root / name) != value:
                raise ValueError("File SHA-256 mismatch: " + name)
    return data, cat, names


def build(source, output):
    source, output = Path(source), Path(output)
    data, cat, names = manifest(source, verify=False)
    for path in source.rglob("*"):
        relative_name = path.relative_to(source).as_posix()
        # The A/B tree (player/ab/, player/ds_updater.py) lives beside the RC
        # tree and is never packaged by this builder; it ships as ab-1 packages.
        if relative_name.startswith("ab/") or relative_name == "ds_updater.py":
            continue
        if path.is_file() and relative_name not in names:
            if path.suffix in {".py", ".sh", ".service", ".timer", ".env"}:
                raise ValueError("Uncatalogued executable/configuration: " + str(path.relative_to(source)))
    data["files"] = {name: digest(source / name) for name in sorted(names - {MANIFEST})}
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists():
        raise FileExistsError(output)
    with zipfile.ZipFile(output, "x", zipfile.ZIP_DEFLATED) as archive:
        for entry in cat["files"]:
            name = entry["path"]
            if name not in names:
                continue
            info = zipfile.ZipInfo(name)
            info.external_attr = (stat.S_IFREG | int(entry["mode"], 8)) << 16
            payload = (json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode() if name == MANIFEST else (source / name).read_bytes()
            archive.writestr(info, payload, compress_type=zipfile.ZIP_DEFLATED)
    checksum = digest(output)
    output.with_suffix(output.suffix + ".sha256").write_text(checksum + "  " + output.name + "\n", encoding="utf-8")
    return checksum


def unpack(package, destination, checksum, version):
    if not re.fullmatch(r"[0-9a-fA-F]{64}", checksum) or digest(package) != checksum.lower():
        raise ValueError("Package SHA-256 mismatch")
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=False)
    with zipfile.ZipFile(package) as archive:
        entries = archive.infolist()
        if len(entries) > 128 or sum(e.file_size for e in entries) > MAX_BYTES:
            raise ValueError("Package exceeds limits")
        seen = set()
        for entry in entries:
            name = relative(entry.filename)
            mode = entry.external_attr >> 16
            if entry.is_dir() or name.casefold() in seen or stat.S_ISLNK(mode) or (stat.S_IFMT(mode) not in {0, stat.S_IFREG}):
                raise ValueError("Invalid archive member")
            seen.add(name.casefold())
            path = destination / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(archive.read(entry))
    data, cat, names = manifest(destination, version)
    actual = {p.relative_to(destination).as_posix() for p in destination.rglob("*") if p.is_file()}
    if actual != names:
        raise ValueError("Uncatalogued package files")
    return data, cat


class Layout:
    """Explicit roots allow tests to exercise identical operations in temporary trees."""
    def __init__(self, home, system, uid=None, gid=None):
        self.home, self.system = Path(home), Path(system)
        self.player = self.home / "DigitalSignagePlayer"
        self.uid, self.gid = uid, gid

    def target(self, kind, name):
        destinations = {
            "player": self.player / name,
            "watchdog": self.system / "opt/digital-signage-player/network_watchdog.py",
            "maintenance": self.system / "usr/local/lib/digital-signage-player/player_release.py",
            "maintenance_catalog": self.system / "usr/local/lib/digital-signage-player/player_files.json",
            "user_unit": self.home / ".config/systemd/user" / PurePosixPath(name).name,
            "system_unit": self.system / "etc/systemd/system/digital-signage-network-watchdog.service",
            "system_timer": self.system / "etc/systemd/system/digital-signage-network-watchdog.timer",
            "system_env": self.system / "etc/digital-signage/player.env",
        }
        return destinations[kind]


def safe_target(path):
    for parent in [path, *path.parents]:
        if parent.is_symlink():
            raise ValueError("Symlink in installation target: " + str(path))
    if path.exists() and not path.is_file():
        raise ValueError("Expected regular file: " + str(path))


def sync_directory(path):
    if os.name == "posix":
        descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)


def replace_atomic(source, target):
    # Windows scanners can briefly retain closed handles during pure local tests.
    # Linux never retries permission errors. All paths retain atomic rename semantics.
    for attempt in range(20 if os.name == "nt" else 1):
        try:
            os.replace(source, target)
            sync_directory(target.parent)
            return
        except PermissionError:
            if os.name != "nt" or attempt == 19:
                raise
            time.sleep(0.01)


def install_file(source, target, mode, owner=None):
    safe_target(target)
    created = []
    for parent in target.parents:
        if parent.exists():
            break
        created.append(parent)
    target.parent.mkdir(parents=True, exist_ok=True)
    for directory in created:
        os.chmod(directory, 0o755)
    temporary = target.with_name(target.name + ".deploy-" + uuid.uuid4().hex)
    try:
        shutil.copyfile(source, temporary)
        # Windows _commit requires a writable handle; acquire it before read-only modes.
        with temporary.open("r+b") as handle:
            os.chmod(temporary, mode)
            if owner is not None and hasattr(os, "chown"):
                os.chown(temporary, *owner)
            os.fsync(handle.fileno())
        if os.name == "nt" and target.exists():
            os.chmod(target, stat.S_IWRITE | stat.S_IREAD)
        replace_atomic(temporary, target)
    finally:
        if temporary.exists():
            remove_file(temporary)


def remove_file(path):
    safe_target(path)
    if os.name == "nt":
        os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
    path.unlink()
    sync_directory(path.parent)


class RollbackError(RuntimeError):
    pass


def preflight(paths, sources, backup):
    needed = 16 * 1024 * 1024
    for path in paths:
        safe_target(path)
        if path.exists():
            needed += path.stat().st_size
    needed += sum(p.stat().st_size * 2 for p in sources if p is not None)
    for path in [backup, *paths]:
        ancestor = path.parent
        while not ancestor.exists():
            ancestor = ancestor.parent
        if not os.access(ancestor, os.W_OK | os.X_OK):
            raise PermissionError("Deployment destination is not writable")
        if shutil.disk_usage(ancestor).free < needed:
            raise OSError("Insufficient free space for staging and backup")


@contextmanager
def deployment_lock(path):
    """OS-released exclusive lock, including process death; Windows only for tests."""
    with Path(path).open("a+b") as handle:
        if os.name == "nt":
            import msvcrt
            if handle.tell() == 0:
                handle.write(b"0")
                handle.flush()
            handle.seek(0)
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                raise RuntimeError("Concurrent deployment is already running") from exc
            try:
                yield handle
            finally:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                raise RuntimeError("Concurrent deployment is already running") from exc
            yield handle


@contextmanager
def restart_window(handle):
    """Let the systemd gate acquire the lock; the durable supervisor lease fences updates."""
    import fcntl
    fcntl.flock(handle, fcntl.LOCK_UN)
    try:
        yield
    finally:
        fcntl.flock(handle, fcntl.LOCK_EX)


def process_identity(pid=None):
    pid = pid or os.getpid()
    try:
        fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
        if fields[0] in {"Z", "X", "x"}:
            return None
        return {"pid": pid, "boot": Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
                "start": fields[19]}
    except (OSError, IndexError):
        return None


def supervisor_alive(journal):
    identity = journal.get("supervisor")
    return bool(identity and identity == process_identity(identity["pid"]))


def validate_installed(layout, version=None):
    data, cat, names = manifest(layout.player, version)
    ensure_state_compatible(layout, data["version"])
    for entry in cat["files"]:
        for target in entry["targets"]:
            path = layout.target(target, entry["path"])
            safe_target(path)
            if entry["path"] in names:
                if digest(path) != digest(layout.player / entry["path"]):
                    raise ValueError("Installed target mismatch: " + str(path))
            elif path.exists():
                raise ValueError("Unexpected optional installed target")
    if not (layout.player / "player.env").is_file():
        raise ValueError("Device configuration missing")
    return data


def ensure_state_compatible(layout, version):
    state = layout.player / "state.json"
    if not state.exists() or version_key(version) >= version_key("3.3.0-rc.1"):
        return
    safe_target(state)
    data = json.loads(state.read_text(encoding="utf-8"))
    if any(i.get("content", {}).get("content_type") == "web" for i in data.get("playlist", []) if isinstance(i, dict)):
        raise ValueError("Cached web publication is incompatible with requested Player; sync image/video publication first")


def restore_compatible_state(backup, journal, layout):
    version = journal.get("previous_version")
    if not version:
        return
    try:
        ensure_state_compatible(layout, version)
    except ValueError:
        saved = Path(backup) / "state-before.json"
        if not journal.get("state_before_sha256") or digest(saved) != journal["state_before_sha256"]:
            raise RollbackError("Compatible cached state backup unavailable")
        install_file(saved, layout.player / "state.json", 0o600,
                     (layout.uid, layout.gid) if layout.uid is not None else None)
        ensure_state_compatible(layout, version)


def boot_recover(root, layout, services):
    """Called with the global lock held. Never start the Player from its own gate."""
    journals = []
    terminal = {"committed", "verified", "rolled_back", "aborted_before_apply"}
    preapply = {"preparing", "backing_up", "prepared", "staging", "staged"}
    applied = {"installing", "services_applied", "awaiting_restart", "verifying", "awaiting_verification", "rollback_ready"}
    for directory in Path(root).iterdir() if Path(root).exists() else []:
        if not directory.is_dir() or directory.is_symlink():
            raise RollbackError("Invalid transaction directory; administrative intervention required")
        path = directory / "transaction.json"
        safe_target(path)
        journal = json.loads(path.read_text())
        catalog(directory, journal["catalog"])
        state = journal.get("state")
        if state not in terminal | preapply | applied | {"rolling_back", "rollback_incomplete"}:
            raise RollbackError("Unknown transaction state; administrative intervention required")
        journals.append((directory, journal))
    pending = [(p, j) for p, j in journals if j["state"] not in terminal]
    if len(pending) > 1:
        raise RollbackError("Multiple pending transactions; administrative intervention required")
    if not pending:
        expected = None
        if journals:
            _, latest = max(journals, key=lambda item: item[1].get("updated_ns", 0))
            expected = latest.get("version") if latest["state"] in {"committed", "verified"} else latest.get("previous_version")
        if journals and not expected:
            verify_restored(latest, layout)
            raise RollbackError("TX_EMPTY_RECOVERED: instalação inicial revertida; não há Player anterior para iniciar. Gere nova tentativa administrativa")
        validate_installed(layout, expected)
        return "Boot permitted: installed catalog verified"
    backup, journal = pending[0]
    state = journal["state"]
    if supervisor_alive(journal):
        if state not in {"awaiting_restart", "rollback_ready"}:
            raise RollbackError("Active deployment has not released a verified restart window")
        expected = journal["version"] if state == "awaiting_restart" else journal["previous_version"]
        if not expected:
            raise RollbackError("Legacy restart requires administrative verification")
        validate_installed(layout, expected)
        if state == "awaiting_restart":
            manifest(backup / "staging", expected)
        return "Boot permitted: verified restart window; update remains pending health verification"
    if state in {"rolling_back", "rollback_incomplete"} or journal.get("automatic_recovery_attempts", 0):
        raise RollbackError("Recovery already attempted; run administrator recover --backup after inspection")
    assert_stopped = getattr(services, "assert_player_stopped", None)
    if assert_stopped:
        assert_stopped()
    if state in preapply:
        for record in journal["files"]:
            if record["exists"] and (Path(record["saved"]).parent != backup or digest(record["saved"]) != record["sha256"]):
                raise RollbackError("Preparation backup invalid; administrative intervention required")
        verify_restored(journal, layout)
        journal["automatic_recovery_attempts"] = 1
        save_journal(backup, journal, "aborted_before_apply")
        if not journal.get("previous_version"):
            raise RollbackError("TX_EMPTY_RECOVERED: preparação abortada; não há Player anterior para iniciar")
        return "Boot permitted: interrupted preparation aborted; evidence retained"
    # A dead supervisor is never evidence of successful health verification.
    # Damaged staging is recorded, but a complete backup can still restore safely.
    try:
        data, staged_cat, _ = manifest(backup / "staging", journal["version"])
        if staged_cat != journal["catalog"]:
            raise ValueError("Staging catalog differs from journal")
    except Exception as exc:
        journal["staging_error"] = type(exc).__name__
        save_journal(backup, journal, state)
    try:
        records = journal["files"]
        recorded = {Path(r["path"]) for r in records}
        required = {layout.target(t, e["path"]) for e in journal["catalog"]["files"] + journal["catalog"]["configuration"] for t in e["targets"]}
        required |= {layout.system / e["target"] for e in journal["catalog"]["generated"]}
        if not required <= recorded or len(recorded) != len(records):
            raise ValueError("Incomplete backup inventory")
        for record in records:
            if record["exists"] and (Path(record["saved"]).parent != backup or digest(record["saved"]) != record["sha256"]):
                raise ValueError("Missing or corrupt backup")
    except Exception as exc:
        journal["automatic_recovery_attempts"] = 1
        journal["recovery_errors"] = ["Backup validation failed: " + type(exc).__name__]
        save_journal(backup, journal, "rollback_incomplete")
        raise RollbackError("Backup invalid; Player blocked; preserve backup and request administrative recovery") from exc
    services.boot_mode = True
    recover(backup, layout, services, automatic=True)
    try:
        verify_restored(journal, layout)
    except Exception as exc:
        journal = json.loads((backup / "transaction.json").read_text())
        journal["recovery_errors"] = ["Restored installation verification failed: " + type(exc).__name__]
        save_journal(backup, journal, "rollback_incomplete")
        raise RollbackError("Restored installation invalid; Player blocked; administrative intervention required") from exc
    if not journal.get("previous_version"):
        raise RollbackError("TX_EMPTY_RECOVERED: rollback inicial verificado; não há Player anterior para iniciar")
    return "Boot permitted: rollback verified; backup and diagnostics retained"


def legacy_inventory(layout, cat):
    from fnmatch import fnmatch
    result = {"present": [], "missing_from_new_catalog": [], "preserved": []}
    paths = []
    for entry in cat["files"]:
        if entry["required"] and not (layout.player / entry["path"]).is_file():
            result["missing_from_new_catalog"].append(entry["path"])
    for path in layout.player.rglob("*"):
        safe_target(path) if path.is_file() or path.is_symlink() else None
        if not path.is_file():
            continue
        name = path.relative_to(layout.player).as_posix()
        if any(fnmatch(name, pattern) for pattern in cat["preserved"]):
            result["preserved"].append(name)
            continue
        if path.suffix == ".py":
            tree = ast.parse(path.read_text(encoding="utf-8"))
            if any(isinstance(n, ast.ImportFrom) and n.module == "stability_agent" for n in ast.walk(tree)):
                if not (layout.player / "stability_agent.py").is_file():
                    raise ValueError("Legacy required import missing: stability_agent.py; repair or restore before migration")
        result["present"].append({"path": name, "sha256": digest(path)})
        paths.append(path)
    return result, paths


def restore_files(records):
    errors = []
    for record in records:
        try:
            path = Path(record["path"])
            if record["exists"]:
                saved = Path(record["saved"])
                if digest(saved) != record["sha256"]:
                    raise ValueError("Backup checksum mismatch: " + str(saved))
                owner = (record["uid"], record["gid"]) if os.name == "posix" else None
                install_file(saved, path, record["mode"], owner)
                if digest(path) != record["sha256"]:
                    raise ValueError("Restore verification failed")
                if "mtime_ns" in record:
                    os.utime(path, ns=(record["atime_ns"], record["mtime_ns"]))
            elif path.exists():
                remove_file(path)
        except Exception as exc:
            errors.append(str(exc))
    return errors


def verify_restored(journal, layout):
    """An empty pre-install state is valid; it is not an installed release."""
    for record in journal["files"]:
        path = Path(record["path"])
        if record["exists"]:
            if not path.is_file() or digest(path) != record["sha256"]:
                raise RollbackError("TX_RESTORE_VERIFY: arquivo anterior não restaurado")
            if os.name == "posix" and (stat.S_IMODE(path.stat().st_mode) != record["mode"] or path.stat().st_uid != record["uid"] or path.stat().st_gid != record["gid"]):
                raise RollbackError("TX_RESTORE_VERIFY: permissões anteriores não restauradas")
        elif path.exists():
            raise RollbackError("TX_RESTORE_VERIFY: arquivo novo permaneceu após rollback")
    if journal.get("previous_version"):
        # The snapshot is authoritative for administrator-customized unit files;
        # they need not equal the packaged defaults. Player files still need a
        # valid catalog/version. Every external destination was checked above.
        manifest(layout.player, journal["previous_version"])


def cleanup_created_directories(journal, layout):
    # Only empty directories recorded before mutation, within managed roots.
    # Runtime data and all backup/journal evidence are retained.
    roots = (layout.player, layout.home / ".config", layout.system / "etc", layout.system / "usr/local/lib")
    for value in sorted(journal.get("created_directories", []), key=lambda v: len(Path(v).parts), reverse=True):
        path = Path(value)
        if not any(path == root or path.is_relative_to(root) for root in roots):
            continue
        if path.exists() and not path.is_dir():
            continue
        try:
            path.rmdir()
        except (FileNotFoundError, OSError):
            pass


def save_journal(backup, journal, state):
    journal["state"] = state
    journal["updated_ns"] = time.time_ns()
    temporary = backup / "transaction.tmp"
    with temporary.open("w", encoding="utf-8") as handle:
        os.chmod(temporary, 0o600)
        json.dump(journal, handle, indent=2)
        handle.flush()
        os.fsync(handle.fileno())
    replace_atomic(temporary, backup / "transaction.json")


def recover(backup, layout, services, automatic=False):
    """Explicit recovery after interruption; journal must be administrator-owned."""
    backup = Path(backup)
    journal = json.loads((backup / "transaction.json").read_text())
    if supervisor_alive(journal):
        raise RollbackError("Active deployment is pending; concurrent rollback blocked")
    if journal["state"] in {"preparing", "staging", "staged", "backing_up", "prepared"}:
        verify_restored(journal, layout)
        save_journal(backup, journal, "aborted_before_apply")
        return
    if journal["state"] not in {"installing", "services_applied", "awaiting_restart", "verifying", "awaiting_verification", "rollback_ready", "rolling_back", "rollback_incomplete", "committed"}:
        raise ValueError("Transaction does not require recovery")
    if automatic and (journal.get("automatic_recovery_attempts", 0) or journal["state"] in {"rolling_back", "rollback_incomplete"}):
        raise RollbackError("Automatic recovery already attempted; explicit intervention required")
    if getattr(services, "boot_mode", False) and hasattr(services, "assert_player_stopped"):
        services.assert_player_stopped()
    cat = journal["catalog"]
    allowed = {layout.target(t, e["path"]) for e in cat["files"] + cat["configuration"] for t in e["targets"]}
    allowed |= {layout.system / e["target"] for e in cat["generated"]}
    # Historical catalogs may have removed files; allow only recorded player paths.
    for record in journal["files"]:
        path = Path(record["path"])
        if path not in allowed and not path.is_relative_to(layout.player):
            raise ValueError("Recovery destination outside catalog")
        safe_target(path)
        if record["exists"] and Path(record["saved"]).parent != backup:
            raise ValueError("Recovery source outside backup")
    journal["automatic_recovery_attempts"] = journal.get("automatic_recovery_attempts", 0) + int(automatic)
    journal["recovery_attempts"] = journal.get("recovery_attempts", 0) + 1
    save_journal(backup, journal, "rolling_back")
    errors = []
    try:
        services.stop(cat["units"])
    except Exception as exc:
        errors.append("stop: " + str(exc))
    if not errors:
        try:
            prepare = getattr(services, "prepare_restore", None)
            if prepare: prepare(journal["services"])
        except Exception as exc:
            errors.append("SYS_RESTORE: " + str(exc))
    if not errors:
        errors.extend(restore_files(journal["files"]))
    if not errors:
        try:
            restore_compatible_state(backup, journal, layout)
            services.restore(journal["services"])
            verify_restored(journal, layout)
            cleanup_created_directories(journal, layout)
            if journal.get("previous_version") and not getattr(services, "boot_mode", False) and services.was_running(journal["services"]):
                services.health(journal["previous_version"])
        except Exception as exc:
            errors.append(str(exc))
    journal["recovery_errors"] = errors
    save_journal(backup, journal, "rollback_incomplete" if errors else "rolled_back")
    if errors:
        raise RollbackError("Rollback incomplete; services not declared healthy: " + "; ".join(errors))


def resume_pending(root, layout, services):
    pending = []
    for path in Path(root).glob("*/transaction.json"):
        state = json.loads(path.read_text())["state"]
        if state not in {"committed", "verified", "rolled_back", "aborted_before_apply"}:
            pending.append(path.parent)
    if len(pending) > 1:
        raise RollbackError("Multiple incomplete transactions; administrative review required")
    if pending:
        journal = json.loads((pending[0] / "transaction.json").read_text())
        if supervisor_alive(journal):
            raise RollbackError("Active deployment is pending; concurrent update blocked")
        recover(pending[0], layout, services, automatic=True)
        return True
    return False


def deployment(payload, layout, services, backup, env_source=None, adopt_legacy=False, checkpoint=None):
    """All preflight and snapshot work precedes the first mutation of live files.

    services implements snapshot/stop/apply/health/restore. Both file and service
    recovery are attempted even when either fails; incomplete recovery is explicit.
    """
    payload, backup = Path(payload), Path(backup)
    data, cat, names = manifest(payload)
    ensure_state_compatible(layout, data["version"])
    def point(name):
        if checkpoint:
            checkpoint(name)
    new = {}
    def plan(c, root, present, include_config=False):
        result = {}
        for entry in c["files"]:
            for target in entry["targets"]:
                path = layout.target(target, entry["path"])
                if path in result:
                    raise ValueError("Duplicate install destination")
                result[path] = (root / entry["path"] if entry["path"] in present else None, int(entry["mode"], 8), target)
        return result
    new.update(plan(cat, payload, names))
    old_catalog_path = layout.player / CATALOG
    old = {}
    previous_version = None
    adopting_gate = False
    legacy = None
    legacy_paths = []
    if (layout.player / "local_player.py").exists():
        if not old_catalog_path.is_file():
            if not adopt_legacy:
                raise ValueError("Legacy installation has no catalog; audited migration required")
            # Only explicitly managed destinations are changed. Unmanaged legacy
            # files and all runtime data remain untouched and need no replacement.
            old_cat = cat
            old_names = {e["path"] for e in cat["files"] if (layout.player / e["path"]).is_file()}
            legacy, legacy_paths = legacy_inventory(layout, cat)
            adopting_gate = True
            print("Legacy inventory: missing from new catalog: " + ", ".join(legacy["missing_from_new_catalog"]))
        else:
            previous, old_cat, old_names = manifest(layout.player)
            previous_version = previous["version"]
        old = plan(old_cat, layout.player, old_names)
        if old_cat["units"] != cat["units"] and not adopt_legacy:
            raise ValueError("Unit topology change requires explicit migration")
        adopting_gate = adopting_gate or old_cat["units"] != cat["units"]
    if adopting_gate:
        # Before the first gate exists, an enabled old service could boot mid-copy.
        # Administrative adoption must first stop and disable that old service.
        check_offline = getattr(services, "require_offline_migration", None)
        if check_offline:
            check_offline()
    config = Path(env_source) if env_source else layout.player / "player.env"
    if not config.is_file():
        raise ValueError("Required player.env missing")
    existing_config = layout.player / "player.env"
    if existing_config.is_file() and config.read_bytes() != existing_config.read_bytes():
        raise ValueError("Existing device configuration must be preserved; configuration changes require a separate operation")
    for entry in cat["configuration"]:
        for target in entry["targets"]:
            new[layout.target(target, entry["path"])] = (config, int(entry["mode"], 8), target)
    preflight(set(old) | set(new) | set(legacy_paths) | {layout.system / e["target"] for e in cat["generated"]},
              [s for s, _, _ in new.values()], backup)
    service_state = services.snapshot(cat["units"])
    point("before_backup")
    backup.mkdir(parents=True, exist_ok=False)
    os.chmod(backup, 0o700)
    sync_directory(backup.parent)
    journal = {"state": "backing_up", "version": data["version"], "files": [], "services": None,
               "catalog": cat, "legacy": legacy, "recovery_attempts": 0, "previous_version": previous_version,
               "supervisor": getattr(services, "supervisor", None)}
    def save(state):
        save_journal(backup, journal, state)
    save("backing_up")
    staged_env = backup / "new.env"
    state_path = layout.player / "state.json"
    if state_path.is_file():
        safe_target(state_path)
        saved_state = backup / "state-before.json"
        install_file(state_path, saved_state, 0o600)
        journal["state_before_sha256"] = digest(saved_state)
    shutil.copyfile(config, staged_env)
    os.chmod(staged_env, 0o600)
    for path, (src, mode, kind) in list(new.items()):
        if src == config:
            new[path] = (staged_env, mode, kind)
    for entry in cat["generated"]:
        generated = backup / (entry["kind"] + ".new")
        generated.write_text(services.policy(), encoding="utf-8")
        services.validate_policy(generated)
        new[layout.system / entry["target"]] = (generated, int(entry["mode"], 8), "system_policy")
    paths = sorted(set(old) | set(new) | set(legacy_paths), key=str)
    records = []
    missing_dirs = set()
    for index, path in enumerate(paths):
        safe_target(path)
        for parent in path.parents:
            if parent.exists():
                break
            missing_dirs.add(parent)
        record = {"path": str(path), "exists": path.exists()}
        if path.exists():
            info = path.stat()
            saved = backup / str(index)
            shutil.copy2(path, saved)
            os.chmod(saved, 0o600)
            with saved.open("r+b") as handle:
                os.fsync(handle.fileno())
            record.update(saved=str(saved), sha256=digest(saved), mode=stat.S_IMODE(info.st_mode), uid=info.st_uid, gid=info.st_gid,
                          atime_ns=info.st_atime_ns, mtime_ns=info.st_mtime_ns)
        records.append(record)
        journal["files"] = records
        save("backing_up")
        point("during_backup")
    journal["services"] = service_state
    journal["created_directories"] = [str(p) for p in sorted(missing_dirs,key=str)]
    save("prepared")
    point("after_backup")
    save("staging")
    staging = backup / "staging"
    for entry in cat["files"]:
        if entry["path"] in names:
            install_file(payload / entry["path"], staging / entry["path"], int(entry["mode"], 8))
            point("during_staging")
    manifest(staging, data["version"])
    for path, (src, mode, kind) in list(new.items()):
        if src is not None and src.is_relative_to(payload):
            new[path] = (staging / src.relative_to(payload), mode, kind)
    save("prepared")
    try:
        save("installing")
        services.stop(cat["units"])
        point("before_first_file")
        for path in paths:
            if path in legacy_paths and path not in new and path not in old:
                continue  # Unknown legacy files are backed up, never silently removed.
            source, mode, kind = new.get(path, (None, 0, "player"))
            if source is None:
                if path.exists():
                    remove_file(path)
            else:
                owner = ((layout.uid, layout.gid) if kind in {"player", "user_unit"} else (0, 0)) if layout.uid is not None else None
                install_file(source, path, mode, owner)
            point("after_file")
        # Ensure directories created by privileged installation belong to the user.
        if layout.uid is not None and hasattr(os, "chown"):
            for directory in missing_dirs:
                if directory == layout.home or layout.home in directory.parents:
                    os.chown(directory, layout.uid, layout.gid)
        manifest(layout.player, data["version"])
        for path, (source, mode, kind) in new.items():
            if source is not None and digest(path) != digest(source):
                raise ValueError("Installed destination checksum mismatch: " + str(path))
        validate_units = getattr(services, "validate_units", None)
        if validate_units:
            validate_units(layout, cat)
        save("awaiting_restart")
        services.checkpoint = point
        point("before_services")
        with getattr(services, "restart_window", nullcontext)():
            services.apply(cat["units"])
        point("after_restart")
        save("verifying")
        point("during_verification")
        services.health(data["version"])
        save("committed")
        return data["version"]
    except Exception as original:
        journal["failure"] = str(original)
        save("rolling_back")
        point("during_rollback")
        errors = []
        try:
            services.stop(cat["units"])
        except Exception as exc:
            errors.append("stop: " + str(exc))
        if not errors:
            try:
                prepare = getattr(services, "prepare_restore", None)
                if prepare: prepare(service_state)
            except Exception as exc:
                errors.append("SYS_RESTORE: " + str(exc))
        if not errors:
            errors.extend(restore_files(records))
        # Never restart a mixture of old/new files after a failed file restore.
        if not errors:
            try:
                restore_compatible_state(backup, journal, layout)
                save("rollback_ready")
                with getattr(services, "restart_window", nullcontext)():
                    services.restore(service_state)
                verify_restored(journal, layout)
                if previous_version and services.was_running(service_state):
                    services.health(previous_version)
            except Exception as exc:
                errors.append("services: " + str(exc))
        for directory in sorted(missing_dirs, key=lambda p: len(p.parts), reverse=True):
            if directory.exists():
                try:
                    directory.rmdir()
                except OSError:
                    # Nonempty directories may contain runtime data created by the player.
                    pass
        journal["recovery_errors"] = errors
        save("rollback_incomplete" if errors else "rolled_back")
        if errors:
            raise RollbackError(f"Deployment failed ({original}); rollback incomplete: {'; '.join(errors)}. Backup: {backup}") from original
        raise RuntimeError(f"Deployment failed ({original}); rollback complete. Backup: {backup}") from original


class SystemServices:
    def __init__(self, user, uid, health_url, boot_mode=False):
        self.user, self.uid, self.health_url = user, uid, health_url
        self.boot_mode = boot_mode

    def command(self, scope, *args, check=True):
        prefix = (["runuser", "-u", self.user, "--", "env", f"XDG_RUNTIME_DIR=/run/user/{self.uid}",
                   f"DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/{self.uid}/bus", "systemctl", "--user"]
                  if scope == "user" else ["systemctl"])
        environment = dict(os.environ, LC_ALL="C", LANG="C")
        return subprocess.run(prefix + list(args), check=check, capture_output=True, text=True,
                              timeout=120 if args and args[0] in {"start", "restart", "stop"} else 45, env=environment)

    def require_offline_migration(self):
        name = "digital-signage-player.service"
        enabled, active = self.unit_state("user", name)
        if enabled not in {"disabled", "not-found"} or active not in {"inactive", "failed"}:
            raise RuntimeError("First recovery adoption requires administrator stop and disable of the old Player service before deploy --adopt-legacy")

    def assert_player_stopped(self):
        _, active = self.unit_state("user", "digital-signage-player.service")
        if active not in {"inactive", "failed"}:
            raise RollbackError("Player is active or transitioning; stop it before administrative recovery")

    def snapshot(self, units):
        # A working graphical user's manager is a deployment prerequisite.
        self.command("user", "show-environment")
        result = []
        for unit in units:
            status, active = self.unit_state(unit["scope"], unit["name"])
            if not unit["start"] and active == "active":
                raise RuntimeError("One-shot maintenance is running; retry after it finishes")
            result.append({**unit, "previous_enabled": status, "previous_active": active == "active"})
        linger = subprocess.run(["loginctl", "show-user", self.user, "--property=Linger", "--value"],
                                check=True, capture_output=True, text=True, timeout=15).stdout.strip()
        if linger not in {"yes", "no"}:
            raise RuntimeError("Cannot snapshot user linger")
        return {"units": result, "linger": linger}

    def unit_state(self, scope, name):
        # A missing bus and a missing unit can have the same localized stderr.
        # Probe the manager separately; accept absence only from structured fields.
        manager = self.command(scope, "show", "--property=Version", "--value", check=False)
        if manager.returncode or not manager.stdout.strip():
            raise RuntimeError("SYS_MANAGER: systemd indisponível; verifique sessão/bus/permissões")
        result = self.command(scope, "show", "--all", "--property=LoadState,ActiveState,UnitFileState", name, check=False)
        fields = dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)
        if result.returncode not in {0, 1, 4} or set(fields) != {"LoadState", "ActiveState", "UnitFileState"}:
            raise RuntimeError("SYS_QUERY: falha na verificação estruturada do serviço " + name)
        load, active, enabled = (fields[k] for k in ("LoadState", "ActiveState", "UnitFileState"))
        if load == "not-found" and active == "inactive" and enabled in {"", "not-found"}:
            return "not-found", "inactive"
        if result.returncode or load != "loaded" or enabled not in {"enabled", "disabled", "static"} or active not in {"active", "inactive", "failed"}:
            raise RuntimeError("SYS_STATE: estado não suportado/transitório; intervenção antes de alterar " + name)
        return enabled, active

    def policy(self):
        if not re.fullmatch(r"[a-z_][a-z0-9_-]{0,31}", self.user):
            raise ValueError("Invalid Linux user")
        return (f"{self.user} ALL=(root) NOPASSWD: /sbin/reboot, /usr/sbin/reboot, "
                "/usr/bin/systemctl reboot, /usr/local/lib/digital-signage-player/player_release.py deploy *, "
                f"/usr/local/lib/digital-signage-player/player_release.py boot-recover --user {self.user}\n")

    def was_running(self, states):
        return any(u["scope"] == "user" and u["previous_active"] for u in states["units"])

    def validate_policy(self, path):
        subprocess.run(["visudo", "-cf", str(path)], check=True, capture_output=True, timeout=10)

    def validate_units(self, layout, cat):
        analyzer = shutil.which("systemd-analyze")
        if not analyzer:
            raise RuntimeError("systemd-analyze required before enabling the recovery dependency")
        for scope in ("user", "system"):
            paths = [str(layout.target(target, entry["path"])) for entry in cat["files"]
                     for target in entry["targets"]
                     if target in ({"user_unit"} if scope == "user" else {"system_unit", "system_timer"})]
            prefix = (["runuser", "-u", self.user, "--", "env", f"XDG_RUNTIME_DIR=/run/user/{self.uid}",
                       f"DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/{self.uid}/bus", analyzer, "--user"]
                      if scope == "user" else [analyzer])
            subprocess.run(prefix + ["verify", *paths], check=True, capture_output=True, text=True, timeout=45)

    def stop(self, units):
        for unit in reversed(units):
            if self.boot_mode and unit["scope"] == "user":
                continue  # Do not cancel the Player job waiting for this gate.
            if self.unit_state(unit["scope"], unit["name"])[0] == "not-found":
                continue
            self.command(unit["scope"], "stop", unit["name"])
            if self.unit_state(unit["scope"], unit["name"])[1] == "active":
                raise RuntimeError("SYS_STOP: serviço permanece ativo " + unit["name"])

    def reload(self):
        self.command("system", "daemon-reload")
        self.command("user", "daemon-reload")

    def apply(self, units):
        point = getattr(self, "checkpoint", lambda name: None)
        point("before_daemon_reload")
        self.reload()
        point("after_daemon_reload")
        subprocess.run(["loginctl", "enable-linger", self.user], check=True, capture_output=True, timeout=15)
        for unit in units:
            if unit["enable"]:
                self.command(unit["scope"], "enable", unit["name"])
            if unit["start"]:
                point("before_restart")
                self.command(unit["scope"], "restart", unit["name"])
                self.command(unit["scope"], "is-active", "--quiet", unit["name"])

    def health(self, version):
        deadline = time.monotonic() + 120
        consecutive = 0
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        while time.monotonic() < deadline:
            try:
                with opener.open(self.health_url, timeout=2) as response:
                    payload = json.loads(response.read(65536))
                if payload.get("status") != "ok" or payload.get("player_version") != version:
                    raise ValueError("Unexpected health/version")
                if payload.get("browser_running") is not True:
                    raise ValueError("Browser is not running")
                playback = payload.get("playback") or {}
                if not playback.get("browser_session") or not 0 <= time.time() - float(playback.get("reported_at", 0)) < 10:
                    raise ValueError("Fresh browser telemetry required")
                consecutive += 1
                if consecutive >= 3:
                    return
            except Exception:
                consecutive = 0
            time.sleep(1)
        raise RuntimeError("PLAYER_HEALTH: versão/Firefox/telemetria não confirmados após inicialização")

    def prepare_restore(self, states):
        # Remove newly enabled links while their unit files still exist.
        for unit in states["units"]:
            if unit["previous_enabled"] != "enabled" and self.unit_state(unit["scope"], unit["name"])[0] != "not-found":
                self.command(unit["scope"], "disable", unit["name"])

    def restore(self, states):
        # Disable new links even for units absent in the previous installation.
        failures = []
        self.reload()
        for unit in states["units"]:
            try:
                enabled = unit["previous_enabled"]
                if enabled == "enabled":
                    self.command(unit["scope"], "enable", unit["name"])
                else:
                    result = self.command(unit["scope"], "disable", unit["name"], check=False)
                    if result.returncode and not (enabled == "not-found" and self.unit_state(unit["scope"],unit["name"])[0] == "not-found"):
                        raise RuntimeError("SYS_RESTORE: não foi possível restaurar habilitação")
                if unit["previous_active"] and not (self.boot_mode and unit["scope"] == "user"):
                    self.command(unit["scope"], "start", unit["name"])
                    self.command(unit["scope"], "is-active", "--quiet", unit["name"])
                observed, active = self.unit_state(unit["scope"],unit["name"])
                if observed != enabled:
                    raise RuntimeError("Enablement verification failed")
                if not (self.boot_mode and unit["scope"] == "user") and (active == "active") != unit["previous_active"]:
                    raise RuntimeError("SYS_RESTORE: atividade anterior não restaurada")
            except Exception as exc:
                failures.append(unit["name"] + ": " + str(exc))
        try:
            subprocess.run(["loginctl", "enable-linger" if states["linger"] == "yes" else "disable-linger", self.user],
                           check=True, capture_output=True, timeout=15)
        except Exception as exc:
            failures.append("linger: " + str(exc))
        if failures:
            raise RuntimeError("; ".join(failures))


def main():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="action", required=True)
    pack = sub.add_parser("build")
    pack.add_argument("--source", type=Path, default=Path(__file__).parent)
    pack.add_argument("--output", type=Path, required=True)
    deploy = sub.add_parser("deploy")
    deploy.add_argument("--package", type=Path, required=True)
    deploy.add_argument("--sha256", required=True)
    deploy.add_argument("--signature", type=Path)
    deploy.add_argument("--version", required=True)
    deploy.add_argument("--server-version", required=True)
    deploy.add_argument("--user", required=True)
    deploy.add_argument("--env-file", type=Path)
    deploy.add_argument("--adopt-legacy", action="store_true")
    recovery = sub.add_parser("recover")
    recovery.add_argument("--backup", type=Path, required=True)
    recovery.add_argument("--user", required=True)
    resume = sub.add_parser("resume")
    resume.add_argument("--user", required=True)
    boot = sub.add_parser("boot-recover")
    boot.add_argument("--user", required=True)
    args = parser.parse_args()
    if args.action == "build":
        print(build(args.source, args.output))
        return 0
    if os.name != "posix" or os.geteuid() != 0:
        raise RuntimeError("Deployment requires a Linux administrator")
    import pwd
    account = resolve_account(args.user, pwd.getpwnam)
    if args.action == "boot-recover":
        if os.environ.get("SUDO_USER", args.user) not in {"root", args.user}:
            raise RuntimeError("Recovery user mismatch")
        # User units cannot order the system manager's mount jobs. Check the
        # actual system target too; missing mounts/helper fail closed, never skip.
        subprocess.run(["systemctl", "is-active", "--quiet", "local-fs.target"], check=True)
        with deployment_lock("/run/lock/digital-signage-player-deploy.lock"):
            print(boot_recover("/var/backups/digital-signage-player",
                               Layout(account.pw_dir, "/", account.pw_uid, account.pw_gid),
                               SystemServices(args.user, account.pw_uid, "http://127.0.0.1:8765/health", boot_mode=True)))
        return 0
    if args.action == "resume":
        with deployment_lock("/run/lock/digital-signage-player-deploy.lock"):
            resumed = resume_pending("/var/backups/digital-signage-player",
                                     Layout(account.pw_dir, "/", account.pw_uid, account.pw_gid),
                                     SystemServices(args.user, account.pw_uid, "http://127.0.0.1:8765/health", boot_mode=True))
        print("TX_RECOVERED: estado anterior verificado; examine o journal em /var/backups/digital-signage-player. Isso não confirma Player instalado/saudável" if resumed else "TX_IDLE: nenhuma transação pendente")
        return 0
    if args.action == "recover":
        # The generated sudoers rule grants deploy only, never recover.
        if args.backup.parent != Path("/var/backups/digital-signage-player") or args.backup.is_symlink():
            raise ValueError("Invalid backup location")
        info = args.backup.stat()
        if info.st_uid != 0 or info.st_mode & 0o077:
            raise ValueError("Backup must be private and root-owned")
        with deployment_lock("/run/lock/digital-signage-player-deploy.lock"):
            recover(args.backup, Layout(account.pw_dir, "/", account.pw_uid, account.pw_gid),
                    SystemServices(args.user, account.pw_uid, "http://127.0.0.1:8765/health", boot_mode=True))
        print("TX_RECOVERED: arquivos/permissões/serviços anteriores verificados. Consulte transaction.json; inicie o Player pelo recovery gate somente se havia instalação anterior")
        return 0
    maintenance_entry = Path(__file__).resolve().parent == Path("/usr/local/lib/digital-signage-player")
    if account.pw_uid == 0 or (maintenance_entry and os.environ.get("SUDO_USER", args.user) not in {"root", args.user}):
        raise RuntimeError("Invalid target user")
    # The passwordless maintenance entry point is not permission to install
    # arbitrary root code. Infrastructure must approve exact release digests.
    unprivileged = os.environ.get("SUDO_USER") not in {None, "root"}
    require_signature = False
    if unprivileged and maintenance_entry:
        if args.env_file or args.adopt_legacy:
            raise RuntimeError("Migration/configuration requires an administrator")
        approvals = Path("/etc/digital-signage/player-release-allowlist.json")
        safe_target(approvals)
        approved = {}
        if approvals.exists():
            info = approvals.stat()
            if info.st_uid != 0 or info.st_mode & 0o022:
                raise RuntimeError("Release allowlist must be root-owned and not writable by others")
            approved = json.loads(approvals.read_text())
        require_signature = approved.get(args.version) != args.sha256.lower()
        if require_signature and not args.signature:
            raise RuntimeError("Release requires a trusted signature or an administrative digest approval")
    layout = Layout(account.pw_dir, "/", account.pw_uid, account.pw_gid)
    lock_path = Path("/run/lock/digital-signage-player-deploy.lock")
    with deployment_lock(lock_path) as lock_handle:
        backup = Path("/var/backups/digital-signage-player") / uuid.uuid4().hex
        if resume_pending(backup.parent, layout, SystemServices(args.user, account.pw_uid, "http://127.0.0.1:8765/health", boot_mode=True)):
            raise RuntimeError("TX_RECOVERED_RETRY: transação anterior restaurada e verificada; nova instalação NÃO executada. Examine o journal em /var/backups/digital-signage-player; depois solicite nova tentativa pelo painel. Não reutilize código consumido")
        with tempfile.TemporaryDirectory(prefix="signage-release-") as temporary:
            # Copy before validation: no mutable user-owned package is consumed twice.
            package = Path(temporary) / "package.zip"
            if not args.package.is_file() or args.package.stat().st_size > MAX_BYTES:
                raise ValueError("Package is not a bounded regular file")
            shutil.copyfile(args.package, package)
            if args.signature:
                signature = Path(temporary) / "release.sig"
                shutil.copyfile(args.signature, signature)
                verify_release_signature(package, signature)
            elif require_signature:
                raise RuntimeError("Release signature missing")
            payload = Path(temporary) / "payload"
            data, _ = unpack(package, payload, args.sha256, args.version)
            compatible(data, args.server_version, platform.system(), platform.machine(), __import__("sys").version_info)
            env_path = args.env_file or layout.player / "player.env"
            settings = {}
            for line in env_path.read_text().splitlines():
                if line and not line.startswith("#") and "=" in line:
                    key, value = line.split("=", 1)
                    settings[key] = value
            port = int(settings.get("DS_LOCAL_PORT", "8765"))
            if not 1 <= port <= 65535 or settings.get("DS_LOCAL_HOST", "127.0.0.1") != "127.0.0.1":
                raise ValueError("Health must use loopback")
            service = SystemServices(args.user, account.pw_uid, f"http://127.0.0.1:{port}/health")
            service.supervisor = process_identity()
            if service.supervisor is None:
                raise RuntimeError("Cannot establish restart supervisor identity")
            service.restart_window = lambda: restart_window(lock_handle)
            print(deployment(payload, layout, service, backup, args.env_file, args.adopt_legacy))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as error:
        print(str(error), file=__import__("sys").stderr)
        raise SystemExit(1)
