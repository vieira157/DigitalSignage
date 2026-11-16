#!/usr/bin/python3
"""ds-updater: root A/B updater for the Digital Signage Player (stdlib only).

Runs only as a systemd *system* service (``ds-updater.service`` from
``ds-updater.timer``, and ``ds-updater-boot.service`` once per boot).

Trust model
-----------
* Inputs come from the server (authenticated with the device token over the
  configured base URL) and from root-owned files under /etc/ds-player.
* Nothing is accepted from the Player user: no request files, no sockets,
  no paths, no commands.  The root side only *observes* the user's systemd
  unit (InvocationID/NRestarts/MainPID) and *probes* the Player's HTTP
  /health; those observations can at most confirm or roll back a release
  that was already signed and sealed — never execute anything.
* The CLI takes no arguments besides the sub-command; all paths are fixed.
"""
from __future__ import annotations

import contextlib
import hmac
import json
import os
import re
import secrets
import stat
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

try:
    from player.ab import engine as ab
    from player.ab import package as abpkg
    from player.ab import signature as absig
except ImportError:  # installed layout: /usr/local/lib/ds-updater/{ds_updater.py,ab/}
    from ab import engine as ab  # type: ignore[no-redef]
    from ab import package as abpkg  # type: ignore[no-redef]
    from ab import signature as absig  # type: ignore[no-redef]

UPDATER_VERSION = "1.0.0"
CONFIG_FILE = Path("/etc/ds-player/player.env")
TRUST_KEY = Path("/etc/ds-player/trust/release-public.pem")
OPT_ROOT = Path("/opt/ds-player")
STATE_DIR = Path("/var/lib/ds-player/updater")
PLAYER_UNIT = "ds-player.service"
HEALTH_URL = "http://127.0.0.1:8765/health"
MAX_PACKAGE_BYTES = 64 * 1024 * 1024
MAX_SIGNATURE_BYTES = absig.MAX_SIGNATURE_BYTES
MAX_JSON_BYTES = 1024 * 1024
REQUEST_TIMEOUT = 20
DOWNLOAD_TIMEOUT = 120
TV_ID_RE = re.compile(r"[A-Z0-9][A-Z0-9_.-]{0,63}\Z")
USER_RE = re.compile(r"[a-z_][a-z0-9_-]{0,31}\Z")
FILENAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}\.zip\Z")
SHA_RE = re.compile(r"[0-9a-f]{64}\Z")
ROOT_COMMANDS = ("update_player", "reboot")


class UpdaterError(Exception):
    def __init__(self, code: str, message: str = ""):
        super().__init__(f"{code}: {message}" if message else code)
        self.code = code


# ------------------------------------------------------------------ config

@dataclass(frozen=True)
class Config:
    server_base: str
    tv_id: str
    token: str
    player_user: str
    max_attempts: int = 3
    healthy_probes: int = 3


def _check_root_file(path: Path, enforce_root: bool, *, secret_group_read: bool = True,
                     anchor: Optional[Path] = None) -> None:
    info = os.lstat(path)
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        raise UpdaterError("CONFIG_UNSAFE", f"{path} must be a regular file")
    if enforce_root:
        if info.st_uid != 0 or info.st_mode & 0o022 or (secret_group_read and info.st_mode & 0o004):
            raise UpdaterError("CONFIG_UNSAFE", f"{path} must be root-owned, not writable, not world-readable")
        parents = list(path.parents)
        if anchor is not None:
            if Path(anchor) not in parents:
                raise UpdaterError("CONFIG_UNSAFE", f"{path} outside trust anchor")
            parents = parents[:parents.index(Path(anchor)) + 1]
        for parent in parents:
            pinfo = os.lstat(parent)
            if pinfo.st_uid != 0 or pinfo.st_mode & 0o022:
                raise UpdaterError("CONFIG_UNSAFE", f"{parent} must be root-owned and not writable by others")


def parse_env_file(text: str) -> dict:
    """KEY=VALUE lines only; no shell evaluation, no expansion."""
    values = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        key, sep, value = line.partition("=")
        key = key.strip()
        if not sep or not re.fullmatch(r"[A-Z_][A-Z0-9_]*", key):
            raise UpdaterError("CONFIG_INVALID", "invalid line")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        values[key] = value
    return values


def validate_server_base(value: str) -> str:
    parsed = urllib.parse.urlsplit(value)
    if (parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password
            or parsed.path not in {"", "/"} or parsed.query or parsed.fragment):
        raise UpdaterError("CONFIG_INVALID", "DS_SERVER_BASE must be scheme://host[:port]")
    return f"{parsed.scheme}://{parsed.netloc}"


def load_config(path: Path = CONFIG_FILE, *, enforce_root: bool = True, anchor: Optional[Path] = None) -> Config:
    _check_root_file(path, enforce_root, anchor=anchor)
    if os.lstat(path).st_size > 64 * 1024:
        raise UpdaterError("CONFIG_INVALID", "config too large")
    values = parse_env_file(path.read_text(encoding="utf-8"))
    tv_id = values.get("DS_TV_ID", "").strip().upper()
    user = values.get("DS_PLAYER_USER", "").strip()
    token = values.get("DS_DEVICE_TOKEN", "").strip()
    if not TV_ID_RE.fullmatch(tv_id):
        raise UpdaterError("CONFIG_INVALID", "DS_TV_ID")
    if not USER_RE.fullmatch(user) or user == "root":
        raise UpdaterError("CONFIG_INVALID", "DS_PLAYER_USER")
    if not token or len(token) > 512 or any(c.isspace() for c in token):
        raise UpdaterError("CONFIG_INVALID", "DS_DEVICE_TOKEN")
    attempts = int(values.get("DS_AB_MAX_ATTEMPTS", "3"))
    probes = int(values.get("DS_AB_HEALTHY_PROBES", "3"))
    if not 1 <= attempts <= 20 or not 1 <= probes <= 100:
        raise UpdaterError("CONFIG_INVALID", "attempt/probe policy")
    return Config(validate_server_base(values.get("DS_SERVER_BASE", "")), tv_id, token, user, attempts, probes)


def load_authenticator(key: Path = TRUST_KEY, *, enforce_root: bool = True, anchor: Optional[Path] = None):
    """Administratively provisioned key, or a refusing authenticator."""
    if not os.path.lexists(key):
        return absig.UnconfiguredAuthenticator()
    _check_root_file(key, enforce_root, secret_group_read=False, anchor=anchor)
    return absig.OpenSSLRsaSha256Authenticator(key, require_root_owned=enforce_root)


# ------------------------------------------------------------------ server

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise UpdaterError("NET_REDIRECT", f"redirect refused ({code})")


class Server:
    """Existing device API (app.py): commands, ack and release download."""

    def __init__(self, config: Config, opener=None):
        self.config = config
        self.opener = opener or urllib.request.build_opener(_NoRedirect())

    def _url(self, path: str) -> str:
        if not path.startswith("/api/player/") or "//" in path or ".." in path.split("?")[0].split("/"):
            raise UpdaterError("NET_PATH", "unexpected path")
        return self.config.server_base + path

    def _open(self, path: str, *, data: Optional[bytes] = None, timeout=REQUEST_TIMEOUT):
        headers = {"Authorization": f"Bearer {self.config.token}",
                   "User-Agent": f"DigitalSignageUpdater/{UPDATER_VERSION}"}
        if data is not None:
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(self._url(path), data=data, headers=headers,
                                         method="POST" if data is not None else "GET")
        try:
            return self.opener.open(request, timeout=timeout)
        except urllib.error.HTTPError as exc:
            raise UpdaterError("NET_HTTP", f"HTTP {exc.code}") from exc
        except (urllib.error.URLError, OSError) as exc:
            raise UpdaterError("NET_UNREACHABLE", str(getattr(exc, "reason", exc))[:200]) from exc

    def _json(self, response) -> dict:
        with response:
            raw = response.read(MAX_JSON_BYTES + 1)
        if len(raw) > MAX_JSON_BYTES:
            raise UpdaterError("NET_LIMIT", "response too large")
        try:
            value = json.loads(raw.decode("utf-8")) if raw else {}
        except (UnicodeDecodeError, ValueError) as exc:
            raise UpdaterError("NET_JSON", "invalid JSON") from exc
        if not isinstance(value, dict):
            raise UpdaterError("NET_JSON", "JSON object expected")
        return value

    def tv_path(self, suffix: str = "") -> str:
        return f"/api/player/{urllib.parse.quote(self.config.tv_id, safe='')}{suffix}"

    def commands(self) -> list:
        data = self._json(self._open(self.tv_path("/commands")))
        commands = data.get("commands")
        return [c for c in commands if isinstance(c, dict)] if isinstance(commands, list) else []

    def ack(self, command_id: int, status: str, progress: int, message: str, result: Optional[dict] = None) -> None:
        body = json.dumps({"status": status, "progress": int(progress), "message": message[:1000],
                           "result": result or {}}).encode("utf-8")
        self._json(self._open(self.tv_path(f"/commands/{int(command_id)}/ack"), data=body))

    def download(self, path: str, destination: Path, limit: int) -> str:
        import hashlib
        digest = hashlib.sha256()
        total = 0
        response = self._open(path, timeout=DOWNLOAD_TIMEOUT)
        with response:
            declared = response.headers.get("Content-Length")
            if declared and declared.isdigit() and int(declared) > limit:
                raise UpdaterError("NET_LIMIT", "declared size above limit")
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
            with os.fdopen(os.open(destination, flags, 0o600), "wb") as out:
                for block in iter(lambda: response.read(1024 * 1024), b""):
                    total += len(block)
                    if total > limit:
                        raise UpdaterError("NET_LIMIT", "download above limit")
                    digest.update(block)
                    out.write(block)
                out.flush()
                os.fsync(out.fileno())
            if declared and declared.isdigit() and int(declared) != total:
                raise UpdaterError("NET_INCOMPLETE", "size differs from Content-Length")
        if total == 0:
            raise UpdaterError("NET_INCOMPLETE", "empty download")
        return digest.hexdigest()


# ------------------------------------------------- observation and probing

class UserManager:
    """Read-only view of the Player's *user* unit via ``systemctl --user -M``.

    Requires systemd >= 248 and a running user manager (linger enabled).
    Returns None when unavailable; callers treat that explicitly.
    """
    PROPERTIES = ("ActiveState", "SubState", "MainPID", "InvocationID", "NRestarts")

    def __init__(self, user: str, runner: Callable = subprocess.run):
        self.user = user
        self.runner = runner

    def show(self) -> Optional[dict]:
        command = ["systemctl", "--user", "-M", f"{self.user}@", "show", PLAYER_UNIT]
        for prop in self.PROPERTIES:
            command += ["-p", prop]
        try:
            done = self.runner(command, capture_output=True, text=True, timeout=15, check=False)
        except (OSError, subprocess.TimeoutExpired):
            return None
        if done.returncode != 0:
            return None
        values = dict(line.split("=", 1) for line in done.stdout.splitlines() if "=" in line)
        try:
            return {"active": values.get("ActiveState", ""), "sub": values.get("SubState", ""),
                    "pid": int(values.get("MainPID") or 0), "invocation": values.get("InvocationID", ""),
                    "restarts": int(values.get("NRestarts") or 0)}
        except ValueError:
            return None


class Prober:
    """Independent administrative health probe (no GUI/playback requirement)."""

    def __init__(self, layout: ab.Layout, player_uid: int, *, health_url: str = HEALTH_URL,
                 proc_root: Path = Path("/proc"), fetch: Optional[Callable] = None,
                 proc_reader: Optional[Callable] = None):
        self.layout = layout
        self.player_uid = player_uid
        self.health_url = health_url
        self.proc_root = proc_root
        self.fetch = fetch or self._fetch
        self.proc_reader = proc_reader or self._proc_identity

    def _proc_identity(self, pid: int):
        """(owner uid, realpath of cwd) of a process, read by root from /proc."""
        proc = self.proc_root / str(pid)
        return os.stat(proc).st_uid, os.path.realpath(os.readlink(proc / "cwd"))

    def _fetch(self, url: str) -> dict:
        opener = urllib.request.build_opener(_NoRedirect(), urllib.request.ProxyHandler({}))
        with opener.open(url, timeout=3) as response:
            raw = response.read(MAX_JSON_BYTES + 1)
        value = json.loads(raw.decode("utf-8"))
        if not isinstance(value, dict):
            raise ValueError("health must be an object")
        return value

    def probe(self, version: str, unit: Optional[dict]):
        """Return (ok, reason, worker_ticks)."""
        if unit is None:
            return False, "user_manager_unavailable", None
        if unit["active"] != "active" or unit["sub"] != "running" or unit["pid"] <= 0:
            return False, f"unit_{unit['active']}_{unit['sub']}", None
        expected_dir = os.path.realpath(self.layout.releases / version)
        try:
            uid, cwd = self.proc_reader(unit["pid"])
        except OSError:
            return False, "pid_unreadable", None
        if uid != self.player_uid:
            return False, "pid_not_player_user", None
        if cwd != expected_dir:
            return False, "pid_cwd_not_candidate", None
        try:
            health = self.fetch(self.health_url)
        except Exception as exc:  # noqa: BLE001 - any failure is "unhealthy"
            return False, "http_unavailable:" + type(exc).__name__, None
        release = health.get("release") if isinstance(health.get("release"), dict) else {}
        check = health.get("self_check") if isinstance(health.get("self_check"), dict) else {}
        http = health.get("http") if isinstance(health.get("http"), dict) else {}
        if http.get("ok") is not True:
            return False, "http_not_ok", None
        if release.get("version") != version or release.get("release_dir") != expected_dir:
            return False, "release_mismatch", None
        if check.get("pid") != unit["pid"] or not unit["invocation"] \
                or not hmac.compare_digest(str(check.get("invocation_id", "")), unit["invocation"]):
            return False, "process_identity_mismatch", None
        if check.get("ok") is not True:
            return False, "self_check_failed", None
        ticks = check.get("worker_ticks")
        if type(ticks) is not int:
            return False, "worker_ticks_invalid", None
        return True, "ok", ticks


# ------------------------------------------------------------------ updater

class Updater:
    def __init__(self, config: Config, *, layout: Optional[ab.Layout] = None, server=None,
                 authenticator=None, user_manager=None, prober=None, enforce_root: Optional[bool] = None,
                 pointer=None, runner: Callable = subprocess.run, log: Callable = print,
                 trust_anchor: Optional[Path] = None):
        self.config = config
        self.layout = layout or ab.Layout(OPT_ROOT, STATE_DIR)
        self.enforce_root = (os.geteuid() == 0) if enforce_root is None else enforce_root
        self.engine = ab.Engine(self.layout, pointer=pointer, max_attempts=config.max_attempts,
                                enforce_root=self.enforce_root, trust_anchor=trust_anchor)
        self.server = server or Server(config)
        self.authenticator = authenticator if authenticator is not None else load_authenticator(
            enforce_root=self.enforce_root)
        self.user_manager = user_manager or UserManager(config.player_user, runner)
        if prober is None:
            import pwd
            prober = Prober(self.layout, pwd.getpwnam(config.player_user).pw_uid)
        self.prober = prober
        self.runner = runner
        self.log = log

    # -- small persistent records (root-only directory)
    def _record(self, name: str) -> dict:
        value, _ = ab.read_json(self.layout.state_dir / name)
        return value or {}

    def _save(self, name: str, value: dict) -> None:
        ab.write_json_atomic(self.layout.state_dir / name, value)

    @property
    def work_dir(self) -> Path:
        return self.layout.state_dir / "work"

    @contextlib.contextmanager
    def _tick_lock(self):
        self.layout.state_dir.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.layout.state_dir / ".updater.lock", os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
        try:
            try:
                if os.name == "posix":
                    import fcntl
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                else:
                    import msvcrt
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                raise UpdaterError("LOCKED", "another updater run is active") from exc
            yield
        finally:
            os.close(fd)

    # -- jobs (server command <-> engine transaction)
    def _finish_jobs(self, result: ab.Result) -> None:
        jobs = self._record("jobs.json")
        if not jobs:
            return
        status = self.engine.status()
        pending = status.get("pending") or {}
        for txid, job in list(jobs.items()):
            if pending.get("txid") == txid:
                continue  # still in trial
            state = status.get("state") or {}
            committed = state.get("active") == job["version"]
            try:
                self.server.ack(job["command_id"], "done" if committed else "failed", 100,
                                f"Release {job['version']} confirmada" if committed
                                else f"Release {job['version']} revertida ({result.detail or result.outcome})")
            except UpdaterError as exc:
                self.log(f"[UPDATER] ack pendente para #{job['command_id']}: {exc}")
                continue  # retried next tick
            jobs.pop(txid)
        self._save("jobs.json", jobs)

    # -- start accounting
    def _observe_starts(self, result: ab.Result) -> ab.Result:
        if result.outcome != ab.Outcome.TRIAL_IN_PROGRESS:
            return result
        unit = self.user_manager.show()
        observer = self._record("observer.json")
        if observer.get("txid") != result.txid:
            observer = {"txid": result.txid, "invocation": None, "restarts": None, "prepaid": 0}
        if unit is None:
            self.log("[UPDATER] user manager indisponível; tentativas contadas apenas no boot")
            self._save("observer.json", observer)
            return result
        new_starts = 0
        changed = bool(unit["invocation"]) and unit["invocation"] != observer["invocation"]
        delta = unit["restarts"] - observer["restarts"] if observer["restarts"] is not None else 0
        if observer["invocation"] is not None or observer["prepaid"]:
            new_starts = max(1 if changed else 0, max(delta, 0))
        if new_starts and observer["prepaid"]:
            used = min(observer["prepaid"], new_starts)
            observer["prepaid"] -= used
            new_starts -= used
        observer.update(invocation=unit["invocation"] or observer["invocation"], restarts=unit["restarts"])
        self._save("observer.json", observer)
        for _ in range(new_starts):
            result = self.engine.record_boot_attempt()
            self.log(f"[UPDATER] início observado · {result.outcome} {result.detail}")
            if result.outcome != ab.Outcome.BOOT_ATTEMPT:
                return result
        return self.engine.reconcile() if new_starts else result

    def _probe_and_confirm(self, result: ab.Result) -> ab.Result:
        if result.outcome != ab.Outcome.TRIAL_IN_PROGRESS:
            return result
        pending = self.engine.status().get("pending") or {}
        if pending.get("attempts", 0) < 1:
            return result  # the candidate has not been (observed) started yet
        unit = self.user_manager.show()
        ok, reason, ticks = self.prober.probe(pending["to"], unit)
        record = self._record("probe.json")
        key = [result.txid, unit["invocation"] if unit else None]
        if record.get("key") != key:
            record = {"key": key, "streak": 0, "ticks": None}
        if ok and record["ticks"] is not None and ticks <= record["ticks"]:
            ok, reason = False, "worker_not_progressing"
        record["streak"] = record["streak"] + 1 if ok else 0
        record["ticks"] = ticks if ok else record["ticks"]
        record["last_reason"] = reason
        self._save("probe.json", record)
        self.log(f"[UPDATER] sonda {pending['to']}: {reason} · {record['streak']}/{self.config.healthy_probes}")
        if record["streak"] >= self.config.healthy_probes:
            return self.engine.confirm_healthy(pending["to"], result.txid)
        return result

    # -- update
    def _precheck(self, version: str) -> None:
        state = (self.engine.status() or {}).get("state") or {}
        if not state:
            raise UpdaterError("NOT_INITIALIZED")
        if version == state["active"]:
            raise UpdaterError("SAME_VERSION", version)
        if version in state["rejected"]:
            raise UpdaterError("REJECTED_VERSION", version)
        if ab.version_key(version) < ab.version_key(state["min_version"]):
            raise UpdaterError("DOWNGRADE", f"{version} < {state['min_version']}")

    def validate_update_args(self, args) -> dict:
        if not isinstance(args, dict):
            raise UpdaterError("CMD_INVALID", "args")
        try:
            version = ab.validate_version(args.get("version"))
        except ab.EngineError as exc:
            raise UpdaterError("CMD_INVALID", "version") from exc
        filename = args.get("filename")
        sha = str(args.get("sha256") or "").lower()
        if not isinstance(filename, str) or not FILENAME_RE.fullmatch(filename) or not SHA_RE.fullmatch(sha):
            raise UpdaterError("CMD_INVALID", "filename/sha256")
        expected = self.server.tv_path(f"/release/{filename}")
        if args.get("url") != expected:
            raise UpdaterError("CMD_INVALID", "url is not the server's release path for this TV")
        if not args.get("signature_url"):
            raise UpdaterError("SIG_MISSING", "release has no signature")
        if args.get("signature_url") != expected + ".sig":
            raise UpdaterError("CMD_INVALID", "signature_url")
        return {"version": version, "filename": filename, "sha256": sha, "url": expected,
                "signature_url": expected + ".sig"}

    def apply_update(self, args) -> ab.Result:
        spec = self.validate_update_args(args)
        self._precheck(spec["version"])
        if isinstance(self.authenticator, absig.UnconfiguredAuthenticator):
            raise UpdaterError("KEY_NOT_PROVISIONED", "release trust key not installed by the administrator")
        self.work_dir.mkdir(mode=0o700, exist_ok=True)
        work = self.work_dir / secrets.token_hex(8)
        os.mkdir(work, 0o700)
        try:
            package, signature = work / "package.zip", work / "package.zip.sig"
            digest = self.server.download(spec["url"], package, MAX_PACKAGE_BYTES)
            if not ab.same_digest(digest, spec["sha256"]):
                raise UpdaterError("PKG_SHA256", "package digest differs from the server record")
            self.server.download(spec["signature_url"], signature, MAX_SIGNATURE_BYTES)
            try:
                self.authenticator.verify(package, signature)
            except absig.AuthenticationError as exc:
                raise UpdaterError("PKG_SIGNATURE", str(exc)) from exc
            try:
                abpkg.safe_extract(package, work / "tree", spec["version"])
            except abpkg.PackageError as exc:
                raise UpdaterError(exc.code, str(exc)) from exc
            self.engine.prepare_candidate(work / "tree")
            result = self.engine.activate(spec["version"])
        finally:
            ab._force_rmtree(work)
        # The running Player is the previous release; its next start counts.
        unit = self.user_manager.show()
        self._save("observer.json", {"txid": result.txid, "invocation": unit["invocation"] if unit else None,
                                     "restarts": unit["restarts"] if unit else None, "prepaid": 0})
        return result

    def _handle_commands(self) -> None:
        try:
            commands = self.server.commands()
        except UpdaterError as exc:
            self.log(f"[UPDATER] servidor indisponível: {exc}")
            return
        jobs = self._record("jobs.json")
        busy = {job["command_id"] for job in jobs.values()}
        for command in commands:
            name, command_id = command.get("command"), command.get("id")
            if name not in ROOT_COMMANDS or type(command_id) is not int or command_id in busy:
                continue
            if name == "reboot":
                self.server.ack(command_id, "done", 100, "Reinício solicitado pelo updater")
                self.runner(["systemctl", "reboot"], check=False, timeout=30)
                return
            try:
                self.server.ack(command_id, "running", 10, "Updater: validando release")
                result = self.apply_update(command.get("args"))
            except (UpdaterError, ab.EngineError) as exc:
                self.log(f"[UPDATER] update #{command_id} recusado: {exc}")
                with contextlib.suppress(UpdaterError):
                    self.server.ack(command_id, "failed", 100, str(exc))
                return
            jobs[result.txid] = {"command_id": command_id, "version": result.active}
            self._save("jobs.json", jobs)
            with contextlib.suppress(UpdaterError):
                self.server.ack(command_id, "running", 60, f"Release {result.active} ativada; aguardando confirmação de saúde")
            return  # one update per run

    # -- entry points
    def boot(self) -> ab.Result:
        """Before the user manager starts the Player (ds-updater-boot.service)."""
        with self._tick_lock():
            if self.work_dir.exists():
                ab._force_rmtree(self.work_dir)
            result = self.engine.reconcile()
            if result.outcome == ab.Outcome.TRIAL_IN_PROGRESS:
                result = self.engine.record_boot_attempt()
                if result.outcome == ab.Outcome.BOOT_ATTEMPT:
                    # This boot's first observed Player start is already counted.
                    self._save("observer.json", {"txid": result.txid, "invocation": None,
                                                 "restarts": None, "prepaid": 1})
            # Offline by design: runs before user sessions; server acks wait for tick().
            self.log(f"[UPDATER] boot · {result.outcome} {result.active or ''} {result.detail}")
            return result

    def tick(self) -> ab.Result:
        with self._tick_lock():
            result = self.engine.reconcile()
            result = self._observe_starts(result)
            result = self._probe_and_confirm(result)
            self._finish_jobs(result)
            if result.outcome == ab.Outcome.STABLE:
                self._handle_commands()
                removed = self.engine.prune()
                if removed:
                    self.log(f"[UPDATER] releases removidas: {', '.join(removed)}")
            result = self.engine.reconcile()
            self.log(f"[UPDATER] tick · {result.outcome} {result.active or ''} {result.detail}")
            return result


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if len(argv) != 1 or argv[0] not in {"boot", "tick", "status"}:
        print("uso: ds_updater.py boot|tick|status", file=sys.stderr)
        return 2
    if os.geteuid() != 0:
        print("ds-updater deve ser executado como root (unit de sistema)", file=sys.stderr)
        return 3
    try:
        updater = Updater(load_config())
        if argv[0] == "status":
            print(json.dumps(updater.engine.status(), indent=2, sort_keys=True))
            return 0
        result = updater.boot() if argv[0] == "boot" else updater.tick()
    except (UpdaterError, ab.EngineError) as exc:
        print(f"[UPDATER] {exc}", file=sys.stderr)
        return 1
    return 0 if result.outcome not in {ab.Outcome.UNRECOVERABLE, ab.Outcome.STATE_INVALID,
                                        ab.Outcome.STATE_MISSING} else 1


if __name__ == "__main__":
    sys.exit(main())
