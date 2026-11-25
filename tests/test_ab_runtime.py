"""Player runtime (derived from 3.2.1-stable) inside a sealed A/B release.

The module is imported exactly as systemd runs it: through
``/opt/ds-player/current/local_player.py`` (real symlink on Linux).
"""
from __future__ import annotations

import importlib.util
import itertools
import json
import os
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from player.ab import engine as ab
from player.ab import package as abpkg
import ab_support as sup

A, B = sup.RUNTIME_VERSION, "3.4.0-ab.40"  # B: synthetic later version
_counter = itertools.count()
_audit = {"active": False, "paths": []}


def _hook(event, args):
    if _audit["active"] and event == "open" and args and isinstance(args[0], (str, bytes, os.PathLike)):
        _audit["paths"].append(os.fsdecode(args[0]))


sys.addaudithook(_hook)


class Runtime:
    def __init__(self, tmp: Path, monkeypatch):
        self.tmp = tmp
        self.layout = ab.Layout(tmp / "opt/ds-player", tmp / "var/lib/ds-player/updater")
        self.symlinks = sup.symlinks_supported(tmp)
        self.pointer = sup.pointer_for(self.layout, tmp)
        self.engine = ab.Engine(self.layout, pointer=self.pointer, enforce_root=False)
        package, _ = sup.build(tmp / "pkgA", A)
        abpkg.safe_extract(package, tmp / "treeA", A)
        self.engine.install_initial(tmp / "treeA")
        self.data = tmp / "var/lib/ds-player/player"
        (tmp / "xdg").mkdir()
        for key, value in {"DS_AB_ROOT": str(self.layout.opt_root), "DS_DATA_DIR": str(self.data),
                           "DS_SERVER_BASE": "", "DS_TV_ID": "TV-LAB01", "DISPLAY": ":97",
                           "XDG_RUNTIME_DIR": str(tmp / "xdg"), "INVOCATION_ID": "inv-test",
                           # Port of its own: never confuse an installed Player's browser with this one.
                           "DS_LOCAL_PORT": "18799"}.items():
            monkeypatch.setenv(key, value)
        monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
        entry = (self.layout.current if self.symlinks else self.layout.releases / A) / "local_player.py"
        spec = importlib.util.spec_from_file_location(f"ds_runtime_{next(_counter)}", entry)
        self.mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.mod)
        self.started = []
        monkeypatch.setattr(self.mod, "start_chromium", lambda reason: self.started.append(reason) or False)

    def switch_to(self, version):
        package, _ = sup.build(self.tmp / f"pkg-{version}", version)
        abpkg.safe_extract(package, self.tmp / f"tree-{version}", version)
        self.engine.prepare_candidate(self.tmp / f"tree-{version}")
        self.engine.activate(version)

    def serve(self):
        self.mod.prepare_runtime()
        server = ThreadingHTTPServer(("127.0.0.1", 0), self.mod.PlayerHandler)
        self.mod.http_server = server
        threading.Thread(target=server.serve_forever, daemon=True).start()
        worker = threading.Thread(target=self.mod.background_worker, name="ds-worker", daemon=True)
        worker.start()
        self.base = f"http://127.0.0.1:{server.server_address[1]}"
        return server, worker

    def get(self, path):
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(self.base + path, timeout=5) as response:
            return response.status, response.read()

    def stop(self, server, worker):
        self.mod.stop_event.set()
        server.shutdown()
        worker.join(5)


@pytest.fixture
def rt(tmp_path, monkeypatch):
    cwd = os.getcwd()
    runtime = Runtime(tmp_path, monkeypatch)
    yield runtime
    os.chdir(cwd)


def test_import_has_no_side_effects(rt):
    assert not rt.data.exists()                       # 3.2.1 created dirs at import; A/B does not
    assert rt.mod.PLAYER_VERSION == A and rt.mod.AB_MANAGED


def test_current_is_resolved_once(rt):
    if not rt.symlinks:
        pytest.skip("needs real symlinks (Linux)")
    release_a = Path(os.path.realpath(rt.layout.releases / A))
    assert rt.mod.RELEASE_DIR == release_a and rt.mod.HTML_FILE.parent == release_a
    rt.mod.prepare_runtime()
    assert Path(os.getcwd()) == release_a and rt.mod.POINTER_AT_START == f"releases/{A}"
    rt.switch_to(B)                                   # updater swaps current while A runs
    assert rt.mod.RELEASE_DIR == release_a           # the running session keeps its release
    assert rt.mod.release_changed()


def test_no_file_access_through_current_during_session(rt):
    server, worker = rt.serve()
    try:
        _audit["paths"].clear()
        _audit["active"] = True
        for path in ("/", "/health", "/state", "/health"):
            assert rt.get(path)[0] == 200
        rt.mod.save_state({"playlist": []})
        rt.mod.check_release()
        _audit["active"] = False
        through_current = [p for p in _audit["paths"] if f"{os.sep}current{os.sep}" in p or "/current/" in p]
        assert through_current == [] and _audit["paths"]
    finally:
        _audit["active"] = False
        rt.stop(server, worker)


def test_health_sections_and_http_without_gui(rt):
    server, worker = rt.serve()
    try:
        for _ in range(50):
            if rt.mod.worker_ticks > 1:
                break
            threading.Event().wait(0.1)
        status, body = rt.get("/health")
        health = json.loads(body)
        assert status == 200 and health["http"]["ok"] is True
        assert health["gui"]["available"] is False and health["gui"]["browser_running"] is False
        assert set(health["playback_status"]) >= {"fresh", "state"} and health["playback_status"]["fresh"] is False
        assert health["release"]["version"] == A
        assert health["release"]["release_dir"] == os.path.realpath(rt.layout.releases / A)
        check = health["self_check"]
        assert check["ok"] is True and check["worker_alive"] is True and check["invocation_id"] == "inv-test"
        assert check["pid"] == os.getpid() and check["worker_ticks"] >= 1
        assert rt.started == []                       # no GUI -> Chromium never started
        assert rt.get("/")[1] == (rt.layout.releases / A / "player_local.html").read_bytes()
    finally:
        rt.stop(server, worker)


def test_release_change_requests_controlled_restart(rt):
    if not rt.symlinks:
        pytest.skip("needs real symlinks (Linux)")
    server, worker = rt.serve()
    try:
        rt.switch_to(B)
        rt.mod.check_release()
        worker.join(5)
        assert rt.mod.stop_event.is_set() and not worker.is_alive()
        assert f"releases/{B}" in rt.mod.release_restart_reason
        assert rt.mod.health_sections({})["self_check"]["ok"] is False
    finally:
        rt.stop(server, worker)


def test_unreadable_pointer_does_not_restart(rt):
    rt.mod.CURRENT_LINK = rt.tmp / "does-not-exist"
    assert rt.mod.release_changed() is False


def test_state_schema_versions(rt):
    rt.mod.prepare_runtime()
    state_file = rt.data / "state.json"
    rt.mod.save_state({"playlist": [{"id": 1}]})
    saved = json.loads(state_file.read_text(encoding="utf-8"))
    assert (saved["state_schema"], saved["state_min_reader"], saved["state_writer"]) == (1, 1, A)
    assert not list(rt.data.glob(".state.json.tmp-*"))
    cases = {
        "legacy_321": ({"playlist": [1]}, True),
        "newer_compatible": ({"state_schema": 2, "state_min_reader": 1, "playlist": [1]}, True),
        "newer_incompatible": ({"state_schema": 3, "state_min_reader": 2, "playlist": [1]}, False),
        "bogus_schema": ({"state_schema": "x", "playlist": [1]}, False),
    }
    for label, (content, usable) in cases.items():
        for leftover in rt.data.glob("state.json.unsupported-*"):
            leftover.unlink()
        state_file.write_text(json.dumps(content), encoding="utf-8")
        loaded = rt.mod.load_state()
        assert (loaded is not None) == usable, label
        if not usable:
            assert not state_file.exists()
            aside = list(rt.data.glob("state.json.unsupported-*"))
            assert len(aside) == 1 and json.loads(aside[0].read_text(encoding="utf-8")) == content
    state_file.write_text("{garbage", encoding="utf-8")
    assert rt.mod.load_state() is None


def test_root_commands_are_ignored_by_player(rt, monkeypatch):
    acks, spawned = [], []
    monkeypatch.setattr(rt.mod, "ack_command", lambda *a, **k: acks.append(a))
    monkeypatch.setattr(rt.mod.subprocess, "Popen", lambda *a, **k: spawned.append(a))
    for name in ("update_player", "reboot"):
        rt.mod.execute_command({"id": 7, "command": name, "args": {"url": "/x", "sha256": "0" * 64}})
    assert acks == [] and spawned == []
    rt.mod.execute_command({"id": 8, "command": "restart_player", "args": {}})
    assert acks[-1][:2] == (8, "done") and rt.mod.stop_event.is_set()


def test_heartbeat_reports_compatibility_telemetry(rt, monkeypatch):
    sent = []
    monkeypatch.setattr(rt.mod, "post_json", lambda url, payload: sent.append((url, payload)))
    rt.mod.prepare_runtime()
    rt.mod.send_heartbeat()
    url, payload = sent[-1]
    assert url.endswith("/api/tv/heartbeat") and payload["tv_id"] == "TV-LAB01"
    assert payload["player_version"] == A and payload["ab_release"] == A
    assert payload["architecture"] and payload["python_version"] == f"{sys.version_info[0]}.{sys.version_info[1]}"


def test_runtime_data_lives_outside_release(rt):
    rt.mod.prepare_runtime()
    rt.mod.save_state({"playlist": []})
    assert (rt.data / "state.json").is_file() and (rt.data / "media").is_dir()
    assert rt.engine.verify_release(A) == (True, "")   # release untouched, still sealed


def test_session_survives_pointer_swaps_under_load(rt):
    """The ENOENT seen when walking *through* a symlink being renamed must not
    reach the adopted design: the session only uses the resolved release."""
    if not rt.symlinks:
        pytest.skip("needs real symlinks (Linux)")
    rt.switch_to(B)
    rt.engine.record_boot_attempt()
    # The controlled restart on pointer change is covered by
    # test_release_change_requests_controlled_restart; here the session must
    # keep serving while the pointer flips underneath it.
    rt.mod.release_changed = lambda: False
    server, worker = rt.serve()
    pointer, stop, failures, requests = ab.SymlinkPointer(rt.layout), threading.Event(), [], [0]

    def client():
        while not stop.is_set():
            for path in ("/", "/health", "/state"):
                try:
                    status, _ = rt.get(path)
                    if status != 200:
                        failures.append((path, status))
                except Exception as exc:  # noqa: BLE001
                    failures.append((path, repr(exc)))
                requests[0] += 1

    clients = [threading.Thread(target=client) for _ in range(3)]
    try:
        _audit["paths"].clear()
        _audit["active"] = True
        for thread in clients:
            thread.start()
        for i in range(2000):
            pointer.swap(A if i % 2 == 0 else B)
        stop.set()
        for thread in clients:
            thread.join(10)
        _audit["active"] = False
        assert failures == [] and requests[0] > 100
        assert [p for p in _audit["paths"] if "/current/" in p] == []
    finally:
        stop.set()
        _audit["active"] = False
        rt.stop(server, worker)


def _fake_which(available):
    return lambda name: f"/usr/bin/{name}" if name in available else None


def test_firefox_is_default_with_kiosk_profile(rt, monkeypatch):
    monkeypatch.setattr(rt.mod.shutil, "which", _fake_which({"firefox-esr", "chromium"}))
    kind, path = rt.mod.browser_executable()
    assert (kind, path) == ("firefox", "/usr/bin/firefox-esr")
    command = rt.mod.browser_command(kind, path)
    profile = rt.data / "firefox-profile"
    assert command == [path, "--kiosk", "--no-remote", "--new-instance", "--profile", str(profile),
                       rt.mod.BROWSER_URL]
    prefs = (profile / "user.js").read_text(encoding="utf-8")
    assert 'user_pref("media.autoplay.default", 0);' in prefs
    assert 'user_pref("browser.sessionstore.resume_from_crash", false);' in prefs


def test_browser_preference_and_fallback(rt, monkeypatch):
    monkeypatch.setattr(rt.mod.shutil, "which", _fake_which({"firefox", "chromium"}))
    monkeypatch.setattr(rt.mod, "PREFERRED_BROWSER", "chromium")
    assert rt.mod.browser_executable() == ("chromium", "/usr/bin/chromium")
    monkeypatch.setattr(rt.mod, "PREFERRED_BROWSER", "firefox")
    monkeypatch.setattr(rt.mod.shutil, "which", _fake_which({"chromium-browser"}))
    assert rt.mod.browser_executable() == ("chromium", "/usr/bin/chromium-browser")
    monkeypatch.setattr(rt.mod.shutil, "which", _fake_which(set()))
    assert rt.mod.browser_executable() == ("firefox", None)
    assert rt.mod.gui_status()["available"] is False


def test_firefox_process_is_recognized(rt, tmp_path, monkeypatch):
    proc = tmp_path / "proc"
    (proc / "123").mkdir(parents=True)
    (proc / "123" / "cmdline").write_bytes(
        b"/usr/lib/firefox-esr/firefox-esr\0--kiosk\0" + rt.mod.BROWSER_URL.encode() + b"\0")
    (proc / "124").mkdir()
    (proc / "124" / "cmdline").write_bytes(b"/usr/lib/firefox-esr/firefox-esr\0-contentproc\0")
    real_path = rt.mod.Path
    monkeypatch.setattr(rt.mod, "Path", lambda p, *a: real_path(proc) if p == "/proc" else real_path(p, *a))
    assert rt.mod.signage_chromium_pids() == [123]


# web content (display only) ------------------------------------------------
class _Site:
    """Local HTTP site; ``headers`` lets a test emulate frame-blocking sites."""

    def __init__(self, headers=None, redirect=None):
        from http.server import BaseHTTPRequestHandler
        outer = self
        self.headers, self.redirect = headers or {}, redirect

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                if outer.redirect:
                    self.send_response(302)
                    self.send_header("Location", outer.redirect)
                    self.end_headers()
                    return
                body = b"<html><body>site</body></html>"
                self.send_response(200)
                for key, value in outer.headers.items():
                    self.send_header(key, value)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}/"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()


def _web_state(*urls):
    return {"playlist": [{"content": {"content_type": "web", "web_url": u, "web_timeout": 5}} for u in urls]}


@pytest.mark.parametrize("url", ["javascript:alert(1)", "file:///etc/passwd", "http://user:pw@host/",
                                 "http://host/#x", "http://ho st/", "ftp://host/", None, "http://" + "a" * 3000])
def test_invalid_web_urls_are_refused(rt, url):
    with pytest.raises(ValueError):
        rt.mod.web_origin(url)


def test_web_origins_come_from_synced_playlist(rt, monkeypatch):
    state = _web_state("http://192.0.2.10:8000/", "https://example.com/a?b=1", "javascript:bad")
    assert rt.mod.allowed_web_origins(state) == {"http://192.0.2.10:8000", "https://example.com:443"}
    assert rt.mod.frame_policy(state) == ("frame-src http://192.0.2.10:8000 https://example.com:443; "
                                          "object-src 'none'; base-uri 'none'")
    assert rt.mod.frame_policy({}) .startswith("frame-src 'none';")
    monkeypatch.setenv("DS_WEB_ALLOWED_ORIGINS", "http://192.0.2.10:8000")
    assert rt.mod.allowed_web_origins(state) == {"http://192.0.2.10:8000"}   # device restriction


def test_sync_refuses_invalid_web_item(rt):
    with pytest.raises(ValueError):
        rt.mod.rewrite_urls_to_local(_web_state("javascript:alert(1)"))
    assert rt.mod.rewrite_urls_to_local(_web_state("http://192.0.2.10:8000/"))["playlist"]


def test_web_probe_and_csp_over_real_http(rt):
    ok, blocked = _Site(), _Site(headers={"X-Frame-Options": "DENY"})
    elsewhere = _Site(redirect="http://203.0.113.9:81/")
    server, worker = rt.serve()
    try:
        rt.mod.current_state = _web_state(ok.url, blocked.url, elsewhere.url)

        def probe(url):
            status, body = rt.get("/web-probe?url=" + urllib.parse.quote(url, safe=""))
            return status, json.loads(body)

        assert probe(ok.url) == (200, {"status": "accessible", "url": ok.url})
        assert probe(blocked.url) == (200, {"status": "blocked"})
        assert probe(elsewhere.url) == (200, {"status": "unavailable"})   # redirect outside playlist
        try:
            rt.get("/web-probe?url=" + urllib.parse.quote("http://203.0.113.9:81/", safe=""))
            raise AssertionError("arbitrary URL must be refused")
        except urllib.error.HTTPError as exc:
            assert exc.code == 403
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(rt.base + "/", timeout=5) as response:
            policy = response.headers["Content-Security-Policy"]
        assert rt.mod.web_origin(ok.url) in policy and "object-src 'none'" in policy
    finally:
        rt.stop(server, worker)
        for site in (ok, blocked, elsewhere):
            site.close()


def test_new_web_origin_restarts_browser_after_sync(rt, monkeypatch):
    rt.mod.prepare_runtime()
    restarts = []
    monkeypatch.setattr(rt.mod, "browser_running", lambda: True)
    monkeypatch.setattr(rt.mod, "restart_browser", lambda reason: restarts.append(reason))
    data = _web_state("http://192.0.2.10:8000/")
    monkeypatch.setattr(rt.mod, "fetch_json", lambda url: data if not url.endswith("/cache-manifest") else {})
    monkeypatch.setattr(rt.mod, "SERVER_BASE", "http://192.0.2.1:8000")
    rt.mod.served_web_origins.clear()
    assert rt.mod.sync_once() is True
    assert restarts == ["nova origem web: http://192.0.2.10:8000"]
    rt.mod.served_web_origins.update({"http://192.0.2.10:8000"})   # page reloaded with new CSP
    assert rt.mod.sync_once() is True and len(restarts) == 1



def test_slow_browser_is_not_restarted_again_for_the_same_origin(rt, monkeypatch):
    """Raspberry Pi (24/11/2026): Firefox takes > SYNC_INTERVAL to request the page.

    3.4.0-ab.4 restarted it on every sync because served_web_origins only
    changes when the page is delivered: endless open/blank/close loop.
    """
    rt.mod.prepare_runtime()
    monkeypatch.setattr(rt.mod, "browser_running", lambda: True)
    monkeypatch.setattr(rt.mod, "stop_signage_chromium", lambda: None)
    monkeypatch.setattr(rt.mod.time, "sleep", lambda seconds: None)
    data = _web_state("http://192.0.2.10:8000/")
    monkeypatch.setattr(rt.mod, "fetch_json", lambda url: data if not url.endswith("/cache-manifest") else {})
    monkeypatch.setattr(rt.mod, "SERVER_BASE", "http://192.0.2.1:8000")
    rt.mod.served_web_origins.clear()
    rt.mod.browser_started_web_origins.clear()
    for _ in range(5):                                  # page never requested meanwhile
        assert rt.mod.sync_once() is True
    assert rt.started == ["watchdog: nova origem web: http://192.0.2.10:8000"]
    other = _web_state("http://192.0.2.20:8000/")      # a different site still reloads once
    monkeypatch.setattr(rt.mod, "fetch_json", lambda url: other if not url.endswith("/cache-manifest") else {})
    for _ in range(3):
        assert rt.mod.sync_once() is True
    assert rt.started[1:] == ["watchdog: nova origem web: http://192.0.2.20:8000"]

def test_page_renders_web_items():
    page = (sup.RUNTIME_SRC / "player_local.html").read_text(encoding="utf-8")
    assert 'content.content_type === "web"' in page and "function renderWeb(" in page
    assert 'setAttribute("sandbox", "allow-scripts allow-same-origin")' in page
    assert page.count("if (webCleanup) { webCleanup(); webCleanup = null; }") == 2
