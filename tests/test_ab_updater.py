"""Root updater against a local HTTP server that mirrors the existing device API.

The fake server reproduces the exact routes/JSON of app.py (asserted by
test_fake_server_mirrors_app_contract): commands queue, ack and release download.
Downloads, SHA-256, RSA signatures, extraction and the A/B engine are real.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from player import ds_updater as up
from player.ab import engine as ab
from player.ab import package as abpkg
from player.ab import signature as absig
import ab_support as sup

A, B, C = sup.RUNTIME_VERSION, "3.4.0-ab.40", "3.4.0-ab.41"  # B, C: synthetic later versions
TV = "TV-LAB01"
pytestmark = pytest.mark.skipif(not sup.openssl(), reason="openssl unavailable")


class FakeServer:
    def __init__(self):
        self.token = "token-" + os.urandom(8).hex()
        self.commands, self.acks, self.files, self.redirects, self.downloads = [], [], {}, set(), []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, body=b"", ctype="application/json", headers=None):
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                for k, v in (headers or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(body)

            def _auth(self):
                if self.headers.get("Authorization") != f"Bearer {outer.token}":
                    self._send(401, b'{"detail":"Credencial do player invalida."}')
                    return False
                return True

            def do_GET(self):
                if not self._auth():
                    return
                m = re.fullmatch(rf"/api/player/{TV}/commands", self.path)
                if m:
                    live = [c for c in outer.commands if c["status"] in {"pending", "dispatched"}][:5]
                    for c in live:
                        c["status"] = "dispatched"
                    body = {"tv_id": TV, "server_time": time.time(), "commands": [
                        {"id": c["id"], "command": c["command"], "args": c["args"], "status": c["status"],
                         "created_at": c["created_at"]} for c in live]}
                    return self._send(200, json.dumps(body).encode())
                m = re.fullmatch(rf"/api/player/{TV}/release/([^/]+)", self.path)
                if m:
                    if self.path in outer.redirects:
                        return self._send(302, headers={"Location": "http://evil.invalid/x.zip"})
                    outer.downloads.append(self.path)
                    data = outer.files.get(self.path)
                    return self._send(200, data, "application/octet-stream") if data is not None else self._send(404)
                self._send(404)

            def do_POST(self):
                if not self._auth():
                    return
                m = re.fullmatch(rf"/api/player/{TV}/commands/(\d+)/ack", self.path)
                if not m:
                    return self._send(404)
                data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                command = next((c for c in outer.commands if c["id"] == int(m.group(1))), None)
                if command is None:
                    return self._send(404)
                if command["status"] not in {"pending", "dispatched", "running"}:
                    return self._send(409, b'{"detail":"encerrado"}')
                command["status"] = data["status"]
                outer.acks.append((command["id"], data["status"], data["progress"], data["message"]))
                self._send(200, json.dumps({"status": "ok", "server_time": time.time()}).encode())

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def publish(self, package: Path, signature: Path | None, *, cid: int, version: str, sha=None,
                url=None, sig_url=None, filename=None):
        filename = filename or package.name
        path = f"/api/player/{TV}/release/{filename}"
        self.files[path] = package.read_bytes()
        if signature is not None:
            self.files[path + ".sig"] = signature.read_bytes()
        import hashlib
        args = {"version": version, "url": url or path, "filename": filename,
                "sha256": sha or hashlib.sha256(package.read_bytes()).hexdigest(),
                "signature_url": (path + ".sig") if signature is not None and sig_url is None else (sig_url or "")}
        self.commands.append({"id": cid, "command": "update_player", "args": args, "status": "pending",
                              "created_at": time.time()})
        return args

    def acks_for(self, cid):
        return [a for a in self.acks if a[0] == cid]

    def close(self):
        self.httpd.shutdown()


class FakeUserManager:
    def __init__(self):
        self.props = {"active": "active", "sub": "running", "pid": 4242, "invocation": "inv-0", "restarts": 0}
        self.available = True

    def show(self):
        return dict(self.props) if self.available else None

    def restart(self):
        n = int(self.props["invocation"].split("-")[1]) + 1
        self.props.update(invocation=f"inv-{n}", pid=4242 + n)


class FakePlayer:
    """What the real runtime reports on /health (see test_ab_runtime for the real one)."""

    def __init__(self, layout, um):
        self.layout, self.um, self.ticks, self.ok, self.version = layout, um, 0, True, None

    def running_version(self):
        return self.version

    def health(self, _url):
        self.ticks += 1
        version = self.version
        return {"http": {"ok": True}, "gui": {"available": False},
                "release": {"version": version,
                            "release_dir": os.path.realpath(self.layout.releases / version)},
                "self_check": {"ok": self.ok, "pid": self.um.props["pid"],
                               "invocation_id": self.um.props["invocation"], "worker_ticks": self.ticks}}

    def proc(self, pid):
        return 1000, os.path.realpath(self.layout.releases / self.version)


class Lab:
    def __init__(self, tmp: Path, *, key=True):
        self.tmp = tmp
        self.server = FakeServer()
        self.keys = sup.Keys(tmp / "keys")
        self.layout = ab.Layout(tmp / "opt/ds-player", tmp / "var/lib/ds-player/updater")
        self.pointer = sup.pointer_for(self.layout, tmp)
        package, _ = sup.build(tmp / "pkgA", A)
        tree = tmp / "treeA"
        abpkg.safe_extract(package, tree, A)
        ab.Engine(self.layout, pointer=self.pointer, enforce_root=False).install_initial(tree)
        self.um = FakeUserManager()
        self.player = FakePlayer(self.layout, self.um)
        self.player.version = A
        self.logs = []
        self.reboots = []
        self.config = up.Config(self.server.base, TV, self.server.token, "dsplayer", 3, 3)
        auth = (absig.OpenSSLRsaSha256Authenticator(self.keys.public, openssl=self.keys.tool, require_root_owned=False)
                if key else absig.UnconfiguredAuthenticator())
        prober = up.Prober(self.layout, 1000, fetch=self.player.health, proc_reader=self.player.proc)
        self.updater = up.Updater(self.config, layout=self.layout, authenticator=auth, user_manager=self.um,
                                  prober=prober, enforce_root=False, pointer=self.pointer,
                                  runner=lambda cmd, **kw: self.reboots.append(cmd), log=self.logs.append)

    def release(self, version, cid, **kw):
        package, _ = sup.build(self.tmp / f"pkg-{version}-{cid}", version)
        return self.server.publish(package, self.keys.sign(package), cid=cid, version=version, **kw)

    def player_follows_pointer(self):
        """Emulates ds-player-restart.path: a new invocation of the pointed release."""
        kind, version = self.pointer.read()
        if version != self.player.version:
            self.player.version = version
            self.um.restart()

    def state(self):
        return self.updater.engine.status()


@pytest.fixture
def lab(tmp_path):
    lab = Lab(tmp_path)
    yield lab
    lab.server.close()


def test_fake_server_mirrors_app_contract():
    app = (sup.ROOT / "app.py").read_text(encoding="utf-8")
    for route in ('@app.get("/api/player/{tv_id}/commands")',
                  '@app.post("/api/player/{tv_id}/commands/{command_id}/ack")',
                  '@app.get("/api/player/{tv_id}/release/{filename}")'):
        assert route in app
    block = app[app.index("def release_command_args"):app.index("@app.post(\"/releases/{release_id}/deploy\")")]
    for key in ('"version"', '"url": f"/api/player/{tv_id}/release/{rel[\'filename\']}"', '"sha256"',
                '"filename"', '"signature_url"'):
        assert key in block
    assert 'return {"tv_id": tv_id, "server_time": now, "commands": commands}' in app
    assert 'status not in {"running", "done", "failed"}' in app


def test_update_commit_cycle(lab):
    lab.release(B, 11)
    result = lab.updater.tick()
    assert (result.outcome, result.active) == (ab.Outcome.TRIAL_IN_PROGRESS, B)
    assert [a[1:3] for a in lab.server.acks_for(11)] == [("running", 10), ("running", 60)]
    lab.player_follows_pointer()                   # path unit restarts the Player
    for _ in range(4):
        result = lab.updater.tick()
    assert (result.outcome, result.active) == (ab.Outcome.STABLE, B)
    assert lab.server.acks_for(11)[-1][1] == "done"
    state = lab.state()["state"]
    assert (state["active"], state["previous"], state["golden"], state["min_version"]) == (B, A, A, B)


def test_crash_loop_rolls_back_and_acks_failure(lab):
    lab.release(B, 12)
    lab.updater.tick()
    lab.player_follows_pointer()
    outcomes = []
    for _ in range(4):
        lab.player.ok = False                       # never healthy
        lab.um.restart()                            # crash -> Restart=always
        outcomes.append(lab.updater.tick().outcome)
    assert ab.Outcome.STABLE == outcomes[-1]
    state = lab.state()["state"]
    assert state["active"] == A and state["rejected"] == [B]
    assert lab.pointer.read() == ("ok", A)
    assert lab.server.acks_for(12)[-1][1] == "failed"
    assert any("attempts_exhausted" in line for line in lab.logs)


def test_boot_counts_before_player_and_is_not_double_counted(lab):
    lab.release(B, 13)
    lab.updater.tick()
    lab.player_follows_pointer()
    lab.updater.tick()                              # observed start #1
    assert lab.state()["pending"]["attempts"] == 1
    # Reboot: boot unit runs before user sessions, then the Player starts once.
    assert lab.updater.boot().outcome == ab.Outcome.BOOT_ATTEMPT
    assert lab.state()["pending"]["attempts"] == 2
    lab.um.restart()
    lab.updater.tick()
    assert lab.state()["pending"]["attempts"] == 2  # prepaid by boot()


def test_health_needs_progress_identity_and_candidate(lab):
    lab.release(B, 14)
    lab.updater.tick()
    lab.player_follows_pointer()
    lab.player.health = lambda url: {"http": {"ok": True}, "release": {"version": B, "release_dir": os.path.realpath(lab.layout.releases / B)},
                                     "self_check": {"ok": True, "pid": lab.um.props["pid"],
                                                    "invocation_id": "someone-else", "worker_ticks": 1}}
    lab.updater.prober.fetch = lab.player.health
    for _ in range(5):
        lab.updater.tick()
    assert lab.state()["pending"]["to"] == B          # never confirmed
    assert json.loads((lab.layout.state_dir / "probe.json").read_text())["last_reason"] == "process_identity_mismatch"


def test_frozen_worker_is_not_confirmed(lab):
    lab.release(B, 15)
    lab.updater.tick()
    lab.player_follows_pointer()
    original = lab.player.health

    def frozen(url):
        value = original(url)
        value["self_check"]["worker_ticks"] = 7
        return value
    lab.updater.prober.fetch = frozen
    for _ in range(5):
        lab.updater.tick()
    assert lab.state()["pending"]["to"] == B
    assert json.loads((lab.layout.state_dir / "probe.json").read_text())["last_reason"] == "worker_not_progressing"


def test_confirms_without_gui(lab):
    lab.release(B, 16)
    lab.updater.tick()
    lab.player_follows_pointer()
    for _ in range(4):
        lab.updater.tick()
    assert lab.state()["state"]["active"] == B      # FakePlayer reports gui.available = False


def test_user_manager_unavailable_is_explicit(lab):
    lab.release(B, 17)
    lab.updater.tick()
    lab.player_follows_pointer()
    lab.um.available = False
    for _ in range(4):
        assert lab.updater.tick().outcome == ab.Outcome.TRIAL_IN_PROGRESS
    assert any("user manager indisponível" in line for line in lab.logs)


@pytest.mark.parametrize("case,code", [
    ("downgrade", "DOWNGRADE"), ("same", "SAME_VERSION"), ("bad_sha", "PKG_SHA256"),
    ("foreign_url", "CMD_INVALID"), ("other_tv_url", "CMD_INVALID"), ("no_signature", "SIG_MISSING"),
    ("wrong_key", "PKG_SIGNATURE"), ("redirect", "NET_REDIRECT"), ("traversal_name", "CMD_INVALID"),
])
def test_refused_updates(lab, case, code):
    if case == "downgrade":
        lab.release("3.3.9", 20)
    elif case == "same":
        lab.release(A, 20)
    elif case == "bad_sha":
        lab.release(B, 20, sha="0" * 64)
    elif case == "foreign_url":
        lab.release(B, 20, url="http://evil.invalid/x.zip")
    elif case == "other_tv_url":
        lab.release(B, 20, url="/api/player/TV-OTHER/release/x.zip")
    elif case == "no_signature":
        package, _ = sup.build(lab.tmp / "nosig", B)
        lab.server.publish(package, None, cid=20, version=B)
    elif case == "wrong_key":
        other = sup.Keys(lab.tmp / "other-keys")
        package, _ = sup.build(lab.tmp / "wk", B)
        lab.server.publish(package, other.sign(package), cid=20, version=B)
    elif case == "redirect":
        args = lab.release(B, 20)
        lab.server.redirects.add(args["url"])
    elif case == "traversal_name":
        lab.release(B, 20, filename="..%2f..%2fetc.zip")
    result = lab.updater.tick()
    assert (result.outcome, result.active) == (ab.Outcome.STABLE, A)
    assert lab.server.acks_for(20)[-1][1] == "failed" and code in lab.server.acks_for(20)[-1][3]
    assert sorted(p.name for p in lab.layout.releases.iterdir() if not p.name.startswith(".")) == [A]
    assert not list((lab.layout.state_dir / "work").glob("*")) if (lab.layout.state_dir / "work").exists() else True
    if case in {"downgrade", "same", "foreign_url", "other_tv_url", "no_signature", "traversal_name"}:
        assert lab.server.downloads == []           # refused before any download


def test_oversized_download_is_refused(lab, monkeypatch):
    monkeypatch.setattr(up, "MAX_PACKAGE_BYTES", 1024)
    lab.release(B, 21)
    lab.updater.tick()
    assert "NET_LIMIT" in lab.server.acks_for(21)[-1][3]


def test_activation_blocked_until_key_is_provisioned(tmp_path):
    lab = Lab(tmp_path, key=False)
    try:
        lab.release(B, 22)
        lab.updater.tick()
        assert "KEY_NOT_PROVISIONED" in lab.server.acks_for(22)[-1][3]
        assert lab.server.downloads == []
        assert isinstance(up.load_authenticator(tmp_path / "absent.pem", enforce_root=False),
                          absig.UnconfiguredAuthenticator)
    finally:
        lab.server.close()


def test_prune_keeps_active_previous_golden(lab):
    for cid, version in ((31, B), (32, C)):
        lab.release(version, cid)
        lab.updater.tick()
        lab.player_follows_pointer()
        for _ in range(4):
            lab.updater.tick()
    state = lab.state()["state"]
    assert (state["active"], state["previous"], state["golden"]) == (C, B, A)
    assert lab.updater.engine.prune() == []          # A is still the golden release
    lab.updater.engine.promote_golden(C)
    assert lab.updater.engine.prune() == [A]
    assert sorted(p.name for p in lab.layout.releases.iterdir() if not p.name.startswith(".")) == [B, C]


def test_reboot_command_is_root_side(lab):
    lab.server.commands.append({"id": 40, "command": "reboot", "args": {}, "status": "pending", "created_at": 0})
    lab.updater.tick()
    assert lab.reboots == [["systemctl", "reboot"]] and lab.server.acks_for(40)[-1][1] == "done"


def test_no_user_to_root_channel():
    """The updater has no input from the Player user: fixed CLI, fixed paths."""
    source = (sup.ROOT / "player/ds_updater.py").read_text(encoding="utf-8")
    assert "/var/lib/ds-player/player" not in source and "sudo" not in source
    assert not re.search(r"\b(eval|exec)\(", source) and "shell=True" not in source
    assert up.main(["tick", "--extra"]) == 2 and up.main(["--url=http://x"]) == 2
    for unit in ("ds-updater.service", "ds-updater-boot.service"):
        text = (sup.ROOT / "player/ab/systemd/system" / unit).read_text(encoding="utf-8")
        exec_lines = [l for l in text.splitlines() if l.startswith("ExecStart=")]
        assert exec_lines == [f"ExecStart=/usr/bin/python3 -B -E -s /usr/local/lib/ds-updater/ds_updater.py "
                              f"{'tick' if unit == 'ds-updater.service' else 'boot'}"]
    runtime = (sup.ROOT / "player/ab/release/local_player.py").read_text(encoding="utf-8")
    assert "sudo" not in runtime.replace("sem sudo", "") and "player_updater" not in runtime
    assert '"/var/lib/ds-player/updater' not in runtime


def test_config_parsing_is_literal(tmp_path):
    env = tmp_path / "player.env"
    env.write_text("DS_SERVER_BASE=http://10.0.0.5:8000\nDS_TV_ID=tv-lab01\nDS_DEVICE_TOKEN=$(reboot)\n"
                   "DS_PLAYER_USER=dsplayer\n", encoding="utf-8")
    config = up.load_config(env, enforce_root=False)
    assert config.token == "$(reboot)" and config.tv_id == "TV-LAB01"
    env.write_text("DS_SERVER_BASE=http://10.0.0.5:8000/x?y\nDS_TV_ID=T\nDS_DEVICE_TOKEN=t\nDS_PLAYER_USER=u\n")
    with pytest.raises(up.UpdaterError, match="CONFIG_INVALID"):
        up.load_config(env, enforce_root=False)
    env.write_text("DS_SERVER_BASE=http://h\nDS_TV_ID=T\nDS_DEVICE_TOKEN=t\nDS_PLAYER_USER=root\n")
    with pytest.raises(up.UpdaterError, match="CONFIG_INVALID"):
        up.load_config(env, enforce_root=False)


@pytest.mark.skipif(sys.platform != "linux", reason="real /proc identity needs Linux")
def test_probe_reads_real_proc_identity(lab):
    lab.release(B, 50)
    lab.updater.tick()
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"],
                             cwd=lab.layout.releases / B)
    try:
        prober = up.Prober(lab.layout, os.getuid(), fetch=lab.player.health)
        lab.um.props["pid"] = child.pid
        lab.player.version = B
        ok, reason, _ = prober.probe(B, lab.um.show())
        assert (ok, reason) == (True, "ok")
        assert prober.probe(A, lab.um.show())[1] in {"pid_cwd_not_candidate", "release_mismatch"}
        assert up.Prober(lab.layout, os.getuid() + 1, fetch=lab.player.health).probe(B, lab.um.show())[1] == "pid_not_player_user"
    finally:
        child.kill()
        child.wait()
