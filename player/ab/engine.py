"""A/B release state machine (stdlib only, no network, no systemd).

The engine owns exactly three things and never touches anything else:

* ``<opt_root>/releases/<version>/``  immutable, sealed release trees;
* ``<opt_root>/current``              relative symlink ``releases/<version>``;
* ``<state_dir>/ab_state.json`` and ``<state_dir>/pending.json``.

Player data (token, configuration, cache, ``state.json``) live elsewhere and
are never read, moved or deleted here.  See CONTRACT.md for the full contract.

Rollback is decided only by counted start attempts and explicit health
confirmation; wall-clock time is never a criterion.
"""
from __future__ import annotations

import contextlib
import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import stat
import sys
import time
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Callable, Optional

SCHEMA = 1
SEAL_NAME = "AB_SEAL.json"
MANIFEST_NAME = "manifest.json"
MAX_JSON_BYTES = 1024 * 1024
MAX_FILES = 4096
MAX_TOTAL_BYTES = 64 * 1024 * 1024
MAX_DEPTH = 16
DEFAULT_MAX_ATTEMPTS = 3
# Same grammar as the existing packages (e.g. 3.2.1-stable,
# 3.2.3-cache-retention-7d, 3.3.0-rc.4), bounded so it is always a safe
# single path component.
VERSION_RE = re.compile(r"\d{1,6}\.\d{1,6}\.\d{1,6}(?:-[A-Za-z0-9][A-Za-z0-9.-]{0,47})?\Z")
SHA256_RE = re.compile(r"[0-9a-f]{64}\Z")
TXID_RE = re.compile(r"[0-9a-f]{32}\Z")
PHASES = ("activating", "rolling_back", "committing")


class Outcome:
    EMPTY = "EMPTY"                          # nothing installed yet
    INSTALLED = "INSTALLED"                  # initial install done
    STABLE = "STABLE"                        # committed release active and valid
    PREPARED = "PREPARED"                    # candidate sealed under releases/
    TRIAL_STARTED = "TRIAL_STARTED"          # candidate activated, awaiting boots
    TRIAL_IN_PROGRESS = "TRIAL_IN_PROGRESS"  # candidate active, not confirmed
    BOOT_ATTEMPT = "BOOT_ATTEMPT"            # one start attempt counted
    COMMITTED = "COMMITTED"                  # candidate confirmed healthy
    ROLLED_BACK = "ROLLED_BACK"              # candidate abandoned
    ABORTED_BEFORE_SWAP = "ABORTED_BEFORE_SWAP"
    PENDING_DISCARDED = "PENDING_DISCARDED"  # invalid pending.json set aside
    RECOVERED = "RECOVERED"                  # pointer repaired to a known-good release
    STATE_MISSING = "STATE_MISSING"          # releases exist but no ab_state.json
    STATE_INVALID = "STATE_INVALID"          # ab_state.json unreadable/invalid
    UNRECOVERABLE = "UNRECOVERABLE"          # no valid release to point to


class EngineError(Exception):
    def __init__(self, code: str, message: str = ""):
        super().__init__(f"{code}: {message}" if message else code)
        self.code = code


@dataclass(frozen=True)
class Result:
    outcome: str
    active: Optional[str]
    detail: str = ""
    txid: Optional[str] = None


@dataclass(frozen=True)
class Layout:
    """Filesystem roots.  Production: /opt/ds-player and /var/lib/ds-player/updater.

    ``state_dir`` must be root-owned and not writable by the player user; the
    player's own data directory is a *different* directory.
    """
    opt_root: Path
    state_dir: Path

    @property
    def releases(self) -> Path:
        return self.opt_root / "releases"

    @property
    def current(self) -> Path:
        return self.opt_root / "current"

    @property
    def state_file(self) -> Path:
        return self.state_dir / "ab_state.json"

    @property
    def pending_file(self) -> Path:
        return self.state_dir / "pending.json"

    @property
    def invalid_pending_file(self) -> Path:
        return self.state_dir / "pending.invalid.json"


# ---------------------------------------------------------------- validation

def validate_version(value) -> str:
    if not isinstance(value, str) or not VERSION_RE.fullmatch(value) or value.endswith((".", "-")):
        raise EngineError("INVALID_VERSION", repr(value)[:80])
    return value


def version_key(value: str):
    validate_version(value)
    main, _, suffix = value.partition("-")
    return (tuple(map(int, main.split("."))), not bool(suffix),
            tuple((0, int(p), "") if p.isdigit() else (1, 0, p) for p in suffix.split(".")) if suffix else ())


def safe_relative(name) -> str:
    if (not isinstance(name, str) or not name or "\\" in name or ":" in name
            or "\x00" in name or len(name) > 255):
        raise EngineError("UNSAFE_PATH", repr(name)[:80])
    parts = name.split("/")
    if PurePosixPath(name).is_absolute() or any(p in {"", ".", ".."} for p in parts) or len(parts) > MAX_DEPTH:
        raise EngineError("UNSAFE_PATH", repr(name)[:80])
    return name


def same_digest(a: str, b: str) -> bool:
    return (isinstance(a, str) and isinstance(b, str) and bool(SHA256_RE.fullmatch(a))
            and bool(SHA256_RE.fullmatch(b)) and hmac.compare_digest(a, b))


# ------------------------------------------------------- durable primitives

def fsync_dir(path: Path) -> None:
    if os.name != "posix":
        return  # Windows cannot open directories for fsync; targets are Linux.
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _replace(src: Path, dst: Path) -> None:
    # Windows scanners may hold a closed handle for a moment during local
    # tests; Linux never retries.
    for attempt in range(20 if os.name == "nt" else 1):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if os.name != "nt" or attempt == 19:
                raise
            time.sleep(0.02)


def write_json_atomic(path: Path, value: dict) -> None:
    """tmp in same dir -> write -> flush -> fsync -> replace -> fsync(dir)."""
    data = (json.dumps(value, indent=2, sort_keys=True) + "\n").encode("utf-8")
    tmp = path.with_name(f".{path.name}.tmp-{secrets.token_hex(8)}")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    fd = os.open(tmp, flags, 0o644)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        _replace(tmp, path)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp)
        raise
    fsync_dir(path.parent)


def read_json(path: Path):
    """Return (dict, None) or (None, 'missing'|'invalid').  Never follows symlinks."""
    if os.path.islink(path):
        return None, "invalid"
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        return None, "missing"
    except OSError:
        return None, "invalid"
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_JSON_BYTES:
            return None, "invalid"
        with os.fdopen(fd, "rb", closefd=False) as stream:
            raw = stream.read(MAX_JSON_BYTES + 1)
    finally:
        os.close(fd)
    try:
        value = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None, "invalid"
    return (value, None) if isinstance(value, dict) else (None, "invalid")


def remove_durable(path: Path) -> None:
    with contextlib.suppress(FileNotFoundError):
        os.unlink(path)
    fsync_dir(path.parent)


def _force_rmtree(path: Path) -> None:
    """Remove an engine-owned temporary tree whose entries are read-only."""
    def fix(func, target, _info):
        parent = os.path.dirname(target)
        with contextlib.suppress(OSError):
            os.chmod(parent, 0o700)
        with contextlib.suppress(OSError):
            os.chmod(target, 0o700)
        func(target)
    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=fix)
    else:  # Debian 12 / Raspberry Pi OS Bookworm ship Python 3.11
        shutil.rmtree(path, onerror=fix)


def file_digest(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def inventory(root: Path) -> dict:
    """Map of safe relative POSIX path -> Path for every regular file.

    Symlinks, devices, FIFOs, sockets, excessive depth/count/size are refused.
    """
    found: dict = {}
    total = 0
    stack = [(root, "")]
    while stack:
        directory, prefix = stack.pop()
        with os.scandir(directory) as entries:
            for entry in entries:
                rel = prefix + entry.name
                safe_relative(rel)
                if entry.is_symlink():
                    raise EngineError("UNSAFE_SOURCE", "symlink: " + rel)
                if entry.is_dir(follow_symlinks=False):
                    stack.append((Path(entry.path), rel + "/"))
                    continue
                if not entry.is_file(follow_symlinks=False):
                    raise EngineError("UNSAFE_SOURCE", "special file: " + rel)
                total += entry.stat(follow_symlinks=False).st_size
                found[rel] = Path(entry.path)
                if len(found) > MAX_FILES or total > MAX_TOTAL_BYTES:
                    raise EngineError("LIMIT", "release too large")
    lowered = [k.casefold() for k in found]
    if len(set(lowered)) != len(lowered):
        raise EngineError("UNSAFE_SOURCE", "case-colliding names")
    return found


# ------------------------------------------------------------------ pointer

class SymlinkPointer:
    """``current`` -> ``releases/<version>``, swapped by rename(2)."""

    def __init__(self, layout: Layout):
        self.current = layout.current

    def read(self):
        """Return (kind, version); kind in ok|missing|foreign."""
        try:
            target = os.readlink(self.current)
        except FileNotFoundError:
            return "missing", None
        except OSError:
            return ("foreign", None) if os.path.lexists(self.current) else ("missing", None)
        target = str(target).replace("\\", "/")
        prefix = "releases/"
        if not target.startswith(prefix):
            return "foreign", None
        version = target[len(prefix):]
        try:
            validate_version(version)
        except EngineError:
            return "foreign", None
        return "ok", version

    def is_replaceable(self) -> bool:
        return os.path.islink(self.current) or not os.path.lexists(self.current)

    def swap(self, version: str) -> None:
        validate_version(version)
        tmp = self.current.with_name(f".current.tmp-{secrets.token_hex(8)}")
        os.symlink(f"releases/{version}", tmp, target_is_directory=True)
        try:
            _replace(tmp, self.current)
        except BaseException:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(tmp)
            raise
        fsync_dir(self.current.parent)

    def temporaries(self):
        return list(self.current.parent.glob(".current.tmp-*"))


# ------------------------------------------------------------------- engine

class Engine:
    def __init__(self, layout: Layout, *, pointer=None, max_attempts: int = DEFAULT_MAX_ATTEMPTS,
                 enforce_root: Optional[bool] = None, fault: Optional[Callable[[str], None]] = None,
                 trust_anchor: Optional[Path] = None):
        if not 1 <= int(max_attempts) <= 100:
            raise EngineError("INVALID_POLICY", "max_attempts")
        self.layout = layout
        # Parents are checked up to and including the anchor (default: "/").
        # Only tests set it, to a root-owned base below a world-writable /tmp.
        self.trust_anchor = Path(trust_anchor) if trust_anchor is not None else None
        self.pointer = pointer if pointer is not None else SymlinkPointer(layout)
        self.max_attempts = int(max_attempts)
        geteuid = getattr(os, "geteuid", None)
        self.enforce_root = (geteuid is not None and geteuid() == 0) if enforce_root is None else enforce_root
        self._fault = fault

    # -- helpers
    def _checkpoint(self, name: str) -> None:
        if self._fault is not None:
            self._fault(name)

    @contextlib.contextmanager
    def _locked(self):
        self.layout.state_dir.mkdir(parents=True, exist_ok=True)
        self.layout.releases.mkdir(parents=True, exist_ok=True)
        if self.enforce_root:
            self._check_trusted_dirs()
        path = self.layout.state_dir / ".lock"
        fd = os.open(path, os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
        try:
            try:
                if os.name == "posix":
                    import fcntl
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                else:
                    import msvcrt
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                raise EngineError("LOCKED", "another engine instance is running") from exc
            yield
        finally:
            os.close(fd)

    def _check_trusted_dirs(self) -> None:
        for directory in (self.layout.state_dir, self.layout.releases, self.layout.opt_root):
            chain = [directory, *directory.parents]
            if self.trust_anchor is not None:
                if self.trust_anchor not in chain:
                    raise EngineError("UNTRUSTED_DIR", f"{directory} outside trust anchor")
                chain = chain[:chain.index(self.trust_anchor) + 1]
            for path in chain:
                info = os.lstat(path)
                if stat.S_ISLNK(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
                    raise EngineError("UNTRUSTED_DIR", str(path))

    def _load_state(self):
        value, problem = read_json(self.layout.state_file)
        if problem:
            return None, problem
        try:
            if value.get("schema") != SCHEMA:
                raise EngineError("STATE_INVALID", "schema")
            for key in ("active", "golden", "min_version"):
                validate_version(value.get(key))
            if value.get("previous") is not None:
                validate_version(value["previous"])
            rejected = value.get("rejected")
            if not isinstance(rejected, list) or len(rejected) > 1000:
                raise EngineError("STATE_INVALID", "rejected")
            for item in rejected:
                validate_version(item)
        except EngineError:
            return None, "invalid"
        return value, None

    def _require_state(self) -> dict:
        state, problem = self._load_state()
        if problem == "missing":
            raise EngineError("STATE_MISSING")
        if problem:
            raise EngineError("STATE_INVALID")
        return state

    def _load_pending(self, state: dict):
        value, problem = read_json(self.layout.pending_file)
        if problem:
            return None, problem
        try:
            if value.get("schema") != SCHEMA or not isinstance(value.get("txid"), str) \
                    or not TXID_RE.fullmatch(value["txid"]):
                raise EngineError("PENDING_INVALID")
            src, dst = validate_version(value.get("from")), validate_version(value.get("to"))
            phase, attempts, limit = value.get("phase"), value.get("attempts"), value.get("max_attempts")
            if src == dst or phase not in PHASES:
                raise EngineError("PENDING_INVALID")
            if type(attempts) is not int or type(limit) is not int or not 0 <= attempts <= 1000 or not 1 <= limit <= 100:
                raise EngineError("PENDING_INVALID")
            # An activation can only start from the committed release.
            if phase == "activating" and src != state["active"]:
                raise EngineError("PENDING_INVALID")
            if phase == "committing" and state["active"] not in (src, dst):
                raise EngineError("PENDING_INVALID")
        except EngineError:
            return None, "invalid"
        return value, None

    def release_dir(self, version: str) -> Path:
        return self.layout.releases / validate_version(version)

    def verify_release(self, version: str):
        """Return (True, '') or (False, reason).  Full re-hash of the tree."""
        try:
            root = self.release_dir(version)
            if os.path.islink(root) or not root.is_dir():
                return False, "missing"
            seal, problem = read_json(root / SEAL_NAME)
            if problem or seal.get("schema") != SCHEMA or seal.get("version") != version \
                    or not isinstance(seal.get("files"), dict):
                return False, "seal_invalid"
            files = inventory(root)
            files.pop(SEAL_NAME, None)
            if set(files) != set(seal["files"]) or MANIFEST_NAME not in files:
                return False, "inventory_mismatch"
            manifest, problem = read_json(files[MANIFEST_NAME])
            if problem or manifest.get("version") != version:
                return False, "manifest_mismatch"
            for name, path in files.items():
                if not same_digest(file_digest(path), seal["files"][name]):
                    return False, "hash_mismatch:" + name
            bad = self._writable_entries(root)
            if bad:
                return False, "writable:" + bad
        except (EngineError, OSError) as exc:
            return False, "error:" + str(exc)[:120]
        return True, ""

    def _writable_entries(self, root: Path) -> str:
        for path in [root, *root.rglob("*")]:
            info = os.lstat(path)
            if self.enforce_root and info.st_uid != 0:
                return path.name
            if stat.S_ISDIR(info.st_mode):
                if os.name == "posix" and info.st_mode & 0o222:
                    return path.name
            elif info.st_mode & 0o222:
                return path.name
        return ""

    def _valid(self, version) -> bool:
        return version is not None and self.verify_release(version)[0]

    # -- staging
    def _read_source_manifest(self, source: Path):
        files = inventory(source)
        if MANIFEST_NAME not in files:
            raise EngineError("INVALID_MANIFEST", "manifest.json missing")
        if SEAL_NAME in files:
            raise EngineError("INVALID_MANIFEST", "reserved name " + SEAL_NAME)
        manifest, problem = read_json(files[MANIFEST_NAME])
        if problem:
            raise EngineError("INVALID_MANIFEST", problem)
        try:
            version = validate_version(manifest.get("version"))
        except EngineError as exc:
            raise EngineError("INVALID_MANIFEST", "version") from exc
        hashes = {name: file_digest(path) for name, path in files.items()}
        declared = manifest.get("files")
        # Packages built by the existing builder declare {path: sha256};
        # 3.2.1-stable declares none, so the seal is computed here after the
        # caller authenticated the package (see CONTRACT.md).
        if declared is not None:
            if not isinstance(declared, dict) or set(declared) != set(hashes) - {MANIFEST_NAME}:
                raise EngineError("INVALID_MANIFEST", "inventory differs from package")
            for name, value in declared.items():
                safe_relative(name)
                if not same_digest(str(value).lower(), hashes[name]):
                    raise EngineError("HASH_MISMATCH", name)
        return version, files, hashes

    def _stage(self, source: Path) -> str:
        source = Path(source)
        if os.path.islink(source) or not source.is_dir():
            raise EngineError("UNSAFE_SOURCE", "source must be a real directory")
        version, files, hashes = self._read_source_manifest(source)
        dest = self.release_dir(version)
        if os.path.lexists(dest):
            ok, reason = self.verify_release(version)
            if ok and self._seal(dest)["files"] == hashes:
                return version  # idempotent re-prepare of the identical release
            raise EngineError("RELEASE_EXISTS", f"{version} present and differs/invalid ({reason or 'content'})")
        staging = self.layout.releases / f".staging-{version}-{secrets.token_hex(6)}"
        os.mkdir(staging, 0o700)
        try:
            dirs = {staging}
            for name in sorted(files):
                target = staging.joinpath(*name.split("/"))
                for parent in reversed(target.relative_to(staging).parents):
                    if str(parent) != ".":
                        d = staging / parent
                        if not d.exists():
                            os.mkdir(d, 0o700)
                        dirs.add(d)
                executable = bool(os.lstat(files[name]).st_mode & 0o100)
                if not same_digest(self._copy(files[name], target), hashes[name]):
                    raise EngineError("HASH_MISMATCH", "source changed during copy: " + name)
                os.chmod(target, 0o555 if executable else 0o444)
            seal = {"schema": SCHEMA, "version": version, "files": {k: hashes[k] for k in sorted(hashes)}}
            write_json_atomic(staging / SEAL_NAME, seal)
            os.chmod(staging / SEAL_NAME, 0o444)
            if self.enforce_root:
                for path in [*dirs, *staging.rglob("*")]:
                    os.lchown(path, 0, 0)
            for d in sorted(dirs, key=lambda p: len(p.parts), reverse=True):
                fsync_dir(d)
                os.chmod(d, 0o555)
            self._checkpoint("prepare:before_rename")
            for attempt in range(20 if os.name == "nt" else 1):
                try:
                    os.rename(staging, dest)  # Linux: single attempt, never retried
                    break
                except PermissionError:
                    if os.name != "nt" or attempt == 19:
                        raise
                    time.sleep(0.05)  # Windows scanners briefly hold new files
            fsync_dir(self.layout.releases)
        except BaseException:
            if staging.exists():
                _force_rmtree(staging)
            raise
        ok, reason = self.verify_release(version)
        if not ok:
            raise EngineError("RELEASE_INVALID", reason)
        return version

    @staticmethod
    def _seal(root: Path) -> dict:
        value, _ = read_json(root / SEAL_NAME)
        return value or {}

    @staticmethod
    def _copy(src: Path, dst: Path) -> str:
        h = hashlib.sha256()
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
        out = os.open(dst, flags, 0o600)
        try:
            with open(src, "rb") as reader, os.fdopen(out, "wb", closefd=False) as writer:
                for block in iter(lambda: reader.read(1024 * 1024), b""):
                    h.update(block)
                    writer.write(block)
                writer.flush()
                os.fsync(writer.fileno())
        finally:
            os.close(out)
        return h.hexdigest()

    def _cleanup_temporaries(self) -> None:
        for path in self.layout.releases.glob(".staging-*"):
            _force_rmtree(path)
        for path in self.pointer.temporaries():
            with contextlib.suppress(FileNotFoundError):
                os.unlink(path)
        for path in self.layout.state_dir.glob(".*.tmp-*"):
            with contextlib.suppress(FileNotFoundError):
                os.unlink(path)

    def _check_candidate_policy(self, state: dict, version: str) -> None:
        if version == state["active"]:
            raise EngineError("SAME_VERSION", version)
        if version in state["rejected"]:
            raise EngineError("REJECTED_VERSION", version)
        if version_key(version) < version_key(state["min_version"]):
            raise EngineError("DOWNGRADE", f"{version} < min {state['min_version']}")

    # -- public API
    def install_initial(self, source: Path) -> Result:
        with self._locked():
            _, problem = self._load_state()
            if problem != "missing":
                raise EngineError("ALREADY_INITIALIZED")
            has_release = any(not p.name.startswith(".") for p in self.layout.releases.iterdir())
            if (self.pointer.read()[0] != "missing" or has_release
                    or os.path.lexists(self.layout.pending_file)):
                raise EngineError("STATE_MISSING", "existing installation without engine state")
            self._cleanup_temporaries()
            version = self._stage(source)
            # State first: a crash before the pointer leaves a repairable
            # "pointer missing" situation, never an untracked release.
            write_json_atomic(self.layout.state_file, {
                "schema": SCHEMA, "active": version, "previous": None, "golden": version,
                "min_version": version, "rejected": []})
            self._checkpoint("install:after_state")
            self.pointer.swap(version)
            return Result(Outcome.INSTALLED, version)

    def prepare_candidate(self, source: Path) -> Result:
        """Seal an already-authenticated, extracted release tree under releases/."""
        with self._locked():
            state = self._require_state()
            if os.path.lexists(self.layout.pending_file):
                raise EngineError("PENDING_EXISTS")
            version, _, _ = self._read_source_manifest(Path(source))
            self._check_candidate_policy(state, version)
            self._stage(source)
            return Result(Outcome.PREPARED, state["active"], detail=version)

    def activate(self, version: str) -> Result:
        with self._locked():
            validate_version(version)
            reconciled = self._reconcile()
            if reconciled.outcome != Outcome.STABLE:
                raise EngineError("NOT_STABLE", reconciled.outcome)
            state = self._require_state()
            self._check_candidate_policy(state, version)
            ok, reason = self.verify_release(version)
            if not ok:
                raise EngineError("RELEASE_INVALID", reason)
            pending = {"schema": SCHEMA, "txid": secrets.token_hex(16), "from": state["active"],
                       "to": version, "phase": "activating", "attempts": 0,
                       "max_attempts": self.max_attempts}
            self._checkpoint("activate:before_pending")
            write_json_atomic(self.layout.pending_file, pending)
            self._checkpoint("activate:after_pending")
            self.pointer.swap(version)
            self._checkpoint("activate:after_swap")
            return Result(Outcome.TRIAL_STARTED, version, txid=pending["txid"])

    def record_boot_attempt(self) -> Result:
        """Call once per player start, *before* the player runs."""
        with self._locked():
            result = self._reconcile()
            if result.outcome != Outcome.TRIAL_IN_PROGRESS:
                return result
            state = self._require_state()
            pending, _ = self._load_pending(state)
            pending["attempts"] += 1
            if pending["attempts"] > pending["max_attempts"]:
                return self._rollback(state, pending, "attempts_exhausted")
            write_json_atomic(self.layout.pending_file, pending)
            return Result(Outcome.BOOT_ATTEMPT, pending["to"],
                          detail=f"{pending['attempts']}/{pending['max_attempts']}", txid=pending["txid"])

    def confirm_healthy(self, version: str, txid: str) -> Result:
        with self._locked():
            validate_version(version)
            result = self._reconcile()
            if result.outcome != Outcome.TRIAL_IN_PROGRESS:
                if result.outcome in (Outcome.ROLLED_BACK, Outcome.RECOVERED, Outcome.UNRECOVERABLE):
                    return result
                raise EngineError("NO_PENDING", result.outcome)
            state = self._require_state()
            pending, _ = self._load_pending(state)
            if pending["to"] != version or not isinstance(txid, str) \
                    or not hmac.compare_digest(pending["txid"].encode(), txid.encode()):
                raise EngineError("TX_MISMATCH")
            if pending["attempts"] < 1:
                raise EngineError("NOT_STARTED", "no counted start attempt")
            return self._commit(state, pending)

    def reconcile(self) -> Result:
        with self._locked():
            return self._reconcile()

    def promote_golden(self, version: str) -> Result:
        with self._locked():
            result = self._reconcile()
            state = self._require_state()
            if result.outcome != Outcome.STABLE or version != state["active"]:
                raise EngineError("NOT_STABLE", "golden must be the committed active release")
            state["golden"] = version
            write_json_atomic(self.layout.state_file, state)
            return Result(Outcome.STABLE, version, detail="golden")

    def raise_min_version(self, version: str) -> Result:
        with self._locked():
            state = self._require_state()
            if version_key(version) < version_key(state["min_version"]):
                raise EngineError("DOWNGRADE", "min_version is monotonic")
            state["min_version"] = version
            write_json_atomic(self.layout.state_file, state)
            return Result(Outcome.STABLE, state["active"], detail="min_version=" + version)

    def prune(self) -> list:
        """Delete sealed releases that are not active, previous, golden or current.

        Runs only when reconciliation reports STABLE (no transaction in
        flight), so a pending candidate can never be removed.  Unknown
        entries (names that are not valid versions, symlinks, files) are
        left untouched.
        """
        with self._locked():
            result = self._reconcile()
            if result.outcome != Outcome.STABLE:
                return []
            state = self._require_state()
            kind, current = self.pointer.read()
            keep = {state["active"], state.get("previous"), state["golden"], current}
            removed = []
            for path in sorted(self.layout.releases.iterdir()):
                if path.name.startswith(".") or path.name in keep:
                    continue
                try:
                    validate_version(path.name)
                except EngineError:
                    continue
                if os.path.islink(path) or not path.is_dir():
                    continue
                _force_rmtree(path)
                removed.append(path.name)
            if removed:
                fsync_dir(self.layout.releases)
            return removed

    def status(self) -> dict:
        state, sp = self._load_state()
        pending, pp = (self._load_pending(state) if state else (None, None))
        kind, current = self.pointer.read()
        return {"state": state, "state_problem": sp, "pending": pending, "pending_problem": pp,
                "pointer": kind, "current": current}

    # -- transitions (lock held)
    def _commit(self, state: dict, pending: dict) -> Result:
        pending["phase"] = "committing"
        write_json_atomic(self.layout.pending_file, pending)
        self._checkpoint("confirm:after_phase")
        state.update(previous=state["active"], active=pending["to"])
        if version_key(pending["to"]) > version_key(state["min_version"]):
            state["min_version"] = pending["to"]
        write_json_atomic(self.layout.state_file, state)
        self._checkpoint("confirm:after_state")
        remove_durable(self.layout.pending_file)
        return Result(Outcome.COMMITTED, pending["to"], txid=pending["txid"])

    def _rollback(self, state: dict, pending: dict, reason: str) -> Result:
        if pending["phase"] != "rolling_back":
            pending.update(phase="rolling_back", reason=reason)
            write_json_atomic(self.layout.pending_file, pending)
        self._checkpoint("rollback:after_phase")
        reason = pending.get("reason", reason)
        order = [pending["from"], state.get("previous"), state["golden"]]
        target = next((v for v in order if v and v != pending["to"] and self._valid(v)), None)
        if target is None:
            return Result(Outcome.UNRECOVERABLE, None, detail="rollback: no valid release", txid=pending["txid"])
        if not self.pointer.is_replaceable():
            return Result(Outcome.UNRECOVERABLE, None, detail="pointer path is not a symlink")
        if self.pointer.read() != ("ok", target):
            self.pointer.swap(target)
        self._checkpoint("rollback:after_swap")
        if reason != "pointer_lost" and pending["to"] not in state["rejected"]:
            state["rejected"].append(pending["to"])
        state["active"] = target
        write_json_atomic(self.layout.state_file, state)
        self._checkpoint("rollback:after_state")
        remove_durable(self.layout.pending_file)
        return Result(Outcome.ROLLED_BACK, target, detail=f"{reason}; rejected={pending['to']}"
                      if reason != "pointer_lost" else reason, txid=pending["txid"])

    def _recover(self, state: dict, reason: str) -> Result:
        kind, current = self.pointer.read()
        order = [state["active"], state.get("previous"), state["golden"]]
        target = next((v for v in dict.fromkeys(order) if v and self._valid(v)), None)
        if target is None:
            return Result(Outcome.UNRECOVERABLE, None, detail=reason + "; no valid release")
        if not self.pointer.is_replaceable():
            # Never delete an unknown object at the pointer path.
            return Result(Outcome.UNRECOVERABLE, None, detail=reason + "; pointer path is not a symlink")
        if (kind, current) != ("ok", target):
            self.pointer.swap(target)
        if target != state["active"]:
            state["active"] = target
            write_json_atomic(self.layout.state_file, state)
        return Result(Outcome.RECOVERED, target, detail=f"{reason}; target={target}")

    def _reconcile(self) -> Result:
        self._cleanup_temporaries()
        state, problem = self._load_state()
        kind, current = self.pointer.read()
        if problem == "missing":
            has_releases = any(p.is_dir() and not p.name.startswith(".") for p in self.layout.releases.iterdir())
            if kind == "missing" and not has_releases and not os.path.lexists(self.layout.pending_file):
                return Result(Outcome.EMPTY, None)
            return Result(Outcome.STATE_MISSING, current, detail="releases present without ab_state.json")
        if problem:
            return Result(Outcome.STATE_INVALID, current, detail="ab_state.json unreadable; no action taken")

        pending, pproblem = self._load_pending(state)
        if pproblem == "invalid":
            _replace(self.layout.pending_file, self.layout.invalid_pending_file)
            fsync_dir(self.layout.state_dir)
            if kind == "ok" and current == state["active"] and self._valid(current):
                return Result(Outcome.PENDING_DISCARDED, current,
                              detail="invalid pending.json kept as pending.invalid.json")
            return self._recover(state, "pending_invalid")

        detail = ""
        if pending is not None:
            phase, src, dst = pending["phase"], pending["from"], pending["to"]
            if phase == "rolling_back":
                return self._rollback(state, pending, pending.get("reason", "resumed"))
            if phase == "activating":
                if kind == "ok" and current == dst:
                    if self._valid(dst):
                        return Result(Outcome.TRIAL_IN_PROGRESS, dst,
                                      detail=f"{pending['attempts']}/{pending['max_attempts']}",
                                      txid=pending["txid"])
                    return self._rollback(state, pending, "candidate_invalid")
                if kind == "ok" and current == src:
                    # Interrupted before the swap: the candidate never ran.
                    remove_durable(self.layout.pending_file)
                    if self._valid(src):
                        return Result(Outcome.ABORTED_BEFORE_SWAP, src, detail="candidate kept, not rejected")
                    detail = "aborted_before_swap"
                else:
                    return self._rollback(state, pending, "pointer_lost")
            if phase == "committing":
                if state["active"] == dst:
                    remove_durable(self.layout.pending_file)
                    if kind == "ok" and current == dst and self._valid(dst):
                        return Result(Outcome.COMMITTED, dst, detail="resumed", txid=pending["txid"])
                    detail = "commit_resumed"
                elif kind == "ok" and current == dst and self._valid(dst):
                    return self._commit(state, pending)
                else:
                    return self._rollback(state, pending, "commit_inconsistent")

        if kind == "ok" and current == state["active"]:
            ok, why = self.verify_release(current)
            if ok:
                return Result(Outcome.STABLE, current, detail=detail)
            return self._recover(state, (detail + "; " if detail else "") + "active_invalid:" + why)
        reason = {"missing": "pointer_missing", "foreign": "pointer_foreign"}.get(kind, "pointer_mismatch")
        return self._recover(state, (detail + "; " if detail else "") + reason)
