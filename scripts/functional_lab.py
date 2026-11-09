"""Real Player/Firefox qualification with loopback fixtures and a separate HOME."""
import base64
import argparse
import json
import os
from pathlib import Path
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]


def dashboard_observation(samples, seconds):
    """Longest continuously observed display interval; never infer rendered pixels."""
    start, previous, longest, identity = None, None, 0.0, None
    for sample in samples:
        valid = (sample.get("render_state") in {"web_display_started", "web_confirmed"}
                 and sample.get("diagnostics", {}).get("iframe_count") == 1
                 and sample.get("telemetry_fresh") is True)
        key = (sample.get("browser_session"), sample.get("item_started_at"))
        now = sample["elapsed"]
        if not valid:
            start = previous = identity = None
            continue
        if start is None or key != identity or now - previous > 3:
            start = now
        previous, identity = now, key
        longest = max(longest, now - start)
    return longest >= seconds, longest


def dashboard_results(samples, seconds):
    displayed, observed = dashboard_observation(samples, seconds)
    confirmed = any(s.get("render_state") == "web_confirmed" and s.get("telemetry_fresh") for s in samples)
    failures = sorted({s.get("render_state") for s in samples
                       if s.get("render_state") in {"web_error", "web_blocked", "web_unavailable", "web_timeout"}})
    return [
        {"name":"Dashboard display started and observed continuously", "status":"PASS" if displayed else "FAIL",
         "detail":f"{observed:.1f}s observed; {seconds}s required. States: {failures or 'no observed load failure'}. This is not pixel/data validation."},
        {"name":"Optional dashboard postMessage confirmation", "status":"PASS" if confirmed else "NOT TESTED",
         "detail":"Application signalled readiness; business data not verified." if confirmed else "No readiness message observed; absence is not evidence of rendering failure."},
        {"name":"Dashboard visual content and business data", "status":"NOT TESTED", "detail":"Requires human observation; iframe.onload cannot certify rendered data."},
    ]


def configure_real_dashboard(payload, url, seconds, timeout):
    """A dedicated single-item playlist; no synthetic URLs or revision switches."""
    payload["revision"] = "real-dashboard-observation"
    payload["playlist"] = [{"id":1, "position":1, "duration_sec":seconds + timeout + 120,
        "content":{"id":1,"name":"Dashboard observation", "content_type":"web",
                   "url":"/media/fixture.png", "web_url":url, "web_timeout":timeout}}]


def inject_synthetic_faults(payload, origin, elapsed):
    if elapsed > 40 and payload["revision"] == "lab-only":
        payload["playlist"][2]["content"].update(web_url=origin + "/unavailable", web_timeout=10)
        payload["revision"] = "lab-unavailable"
    if elapsed > 70 and payload["revision"] == "lab-unavailable":
        payload["playlist"][2]["content"].update(web_url=origin + "/timeout", web_timeout=2)
        payload["revision"] = "lab-timeout"


def run_lab(work, *, dashboard_url=None, observation_seconds=60, web_timeout=30):
    work = Path(work).expanduser().resolve()
    if observation_seconds < 60 or not 1 <= web_timeout <= 60:
        raise ValueError("Observation must be at least 60 seconds; loading timeout must be 1..60 seconds")
    if dashboard_url:
        sys.path.insert(0, str(ROOT / "player"))
        from web_content import origin as validated_origin
        dashboard_origin = validated_origin(dashboard_url)
    if sys.platform != "linux" or not shutil.which("firefox-esr") or (not dashboard_url and not shutil.which("ffmpeg")):
        return [{"name":"Firefox functional lab", "status":"BLOCKED", "detail":"Requires Linux, Firefox ESR and a graphical session" + ("; synthetic media also requires ffmpeg" if not dashboard_url else "")}]
    if not os.environ.get("DISPLAY") and not os.environ.get("WAYLAND_DISPLAY"):
        return [{"name":"Firefox functional lab", "status":"BLOCKED", "detail":"Run in the Debian graphical user session"}]
    if os.geteuid() == 0:
        return [{"name":"Firefox functional lab", "status":"BLOCKED", "detail":"Run as the normal graphical user, never root"}]
    work.mkdir(parents=True, exist_ok=False)
    home = work / "home"
    player = home / "DigitalSignagePlayer"
    shutil.copytree(ROOT / "player", player, ignore=shutil.ignore_patterns("__pycache__"))
    png = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVQIHWP4z8DwHwAFgAI/ScL/nwAAAABJRU5ErkJggg==")
    clip = work / "fixture.mp4"
    if not dashboard_url:
        subprocess.run(["ffmpeg","-nostdin","-v","error","-f","lavfi","-i","testsrc2=size=640x360:rate=25",
                        "-t","4","-c:v","libx264","-pix_fmt","yuv420p","-movflags","+faststart",str(clip)],check=True,timeout=30)
    payload = {}
    offline = False
    class Fixture(BaseHTTPRequestHandler):
        def log_message(self, *args): pass
        def do_GET(self):
            status, kind = 200, "application/json"
            if self.path == "/dashboard":
                kind = "text/html"
                body = b"<!doctype html><h1 id='ready'>LAB dashboard</h1><script>document.body.style.background='green';setTimeout(()=>parent.postMessage({type:'digital-signage-ready'},'*'),100);</script>"
            elif self.path == "/timeout":
                time.sleep(4)
                body, kind = b"<h1>Delayed fixture</h1>", "text/html"
            elif self.path == "/unavailable" or offline:
                status, body = 503, b"unavailable"
            elif self.path.endswith(".png"):
                body, kind = png, "image/png"
            elif self.path.endswith(".mp4"):
                body, kind = clip.read_bytes(), "video/mp4"
            elif self.path == "/api/player/LAB":
                body = json.dumps(payload).encode()
            else:
                body = b'{"commands":[]}'
            self.send_response(status); self.send_header("Content-Type",kind)
            self.send_header("Content-Length",str(len(body))); self.end_headers()
            try: self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError): pass
        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length","0")))
            self.send_response(200); self.end_headers(); self.wfile.write(b'{}')
    server = ThreadingHTTPServer(("127.0.0.1",0),Fixture)
    threading.Thread(target=server.serve_forever,daemon=True).start()
    origin = f"http://127.0.0.1:{server.server_port}"
    def item(index, kind, **extra):
        return {"id":index,"position":index,"duration_sec":3,"content":{"id":index,"name":f"LAB {index}","content_type":kind,
                "url":"/media/fixture.mp4" if kind=="video" else "/media/fixture.png",**extra}}
    payload.update(playlist_id=1,revision="lab-only",app_version="2.4.0-rc.1",playlist=[item(1,"image"),item(2,"video"),
        item(3,"web",web_url=origin+"/dashboard",web_timeout=10),item(4,"image")])
    if dashboard_url:
        configure_real_dashboard(payload, dashboard_url, observation_seconds, web_timeout)
    with socket.socket() as port_socket:
        port_socket.bind(("127.0.0.1",0)); port = port_socket.getsockname()[1]
    env = {k:v for k,v in os.environ.items() if not k.startswith("DS_")}
    for key in list(env):
        if key.lower().endswith("_proxy"):
            env.pop(key)
    env["NO_PROXY"] = "127.0.0.1,localhost"
    env.update(HOME=str(home),DS_SERVER_BASE=origin,DS_TV_ID="LAB",DS_LOCAL_PORT=str(port),
               DS_WEB_ALLOWED_ORIGINS=origin + ("," + dashboard_origin if dashboard_url else ""))
    samples, killed, restarted = [], False, False
    killed_pids, killed_session = set(), None
    profile = str(home / ".mozilla/firefox-digital-signage-test")
    def owned_pids():
        found = []
        for entry in Path("/proc").glob("[0-9]*/cmdline"):
            try:
                if profile.encode() in entry.read_bytes().split(b"\0"):
                    found.append(int(entry.parent.name))
            except OSError: pass
        return found
    with (work / "player.log").open("w") as log:
        proc = subprocess.Popen([sys.executable,str(player / "local_player.py")],env=env,cwd=player,stdout=log,stderr=subprocess.STDOUT)
        started = time.monotonic()
        try:
            limit = observation_seconds + web_timeout + 90 if dashboard_url else 110
            while time.monotonic()-started < limit:
                elapsed = time.monotonic()-started
                if not dashboard_url:
                    inject_synthetic_faults(payload, origin, elapsed)
                try:
                    with urlopen(f"http://127.0.0.1:{port}/health",timeout=2) as response:
                        health = json.load(response)
                    live = health.get("playback",{})
                    samples.append({**live, "elapsed":elapsed,
                                    "telemetry_fresh":0 <= time.time() - float(live.get("reported_at") or 0) < 3})
                    if dashboard_url and dashboard_observation(samples, observation_seconds)[0]:
                        break
                    pids = owned_pids()
                    if not dashboard_url and elapsed > 55 and not killed and pids:
                        killed_pids = set(pids)
                        killed_session = live.get("browser_session")
                        for pid in pids: os.kill(pid,signal.SIGTERM)
                        killed = True
                    if (killed and pids and killed_pids.isdisjoint(pids) and health.get("browser_running")
                            and live.get("browser_session") and live.get("browser_session") != killed_session):
                        restarted = True
                    if not dashboard_url and elapsed > 85: offline = True
                except (OSError,ValueError): pass
                time.sleep(.4)
        finally:
            proc.terminate()
            try: proc.wait(timeout=5)
            except subprocess.TimeoutExpired: proc.kill(); proc.wait()
            for pid in owned_pids():
                try: os.kill(pid,signal.SIGTERM)
                except ProcessLookupError: pass
            server.shutdown(); server.server_close()
    (work / "samples.json").write_text(json.dumps(samples,indent=2), encoding="utf-8")
    if dashboard_url:
        return dashboard_results(samples, observation_seconds)
    checks = []
    def check(name, passed): checks.append({"name":name,"status":"PASS" if passed else "FAIL"})
    images = [s for s in samples if s.get("content_type")=="image" and s.get("render_state")=="visible"]
    videos = [s for s in samples if s.get("content_type")=="video"]
    check("Real image decode and contain sizing", bool(images) and all(s.get("diagnostics",{}).get("image_width",0)>0 and s.get("diagnostics",{}).get("object_fit")=="contain" for s in images))
    check("Real MP4 progress and muted decode", any(s.get("playback_position",0)>2 for s in videos) and not any(s.get("video_error") or s.get("video_play_error") for s in videos) and any(s.get("diagnostics",{}).get("video_muted") for s in videos))
    check("MP4 ended and replayed", any(s.get("diagnostics",{}).get("completed_video_count",0)>=2 for s in samples))
    check("Web JavaScript confirmed through message", any(s.get("render_state")=="web_confirmed" for s in samples))
    check("Unavailable web fallback", any(s.get("render_state")=="web_unavailable" for s in samples))
    check("Web loading timeout fallback", any(s.get("render_state")=="web_timeout" for s in samples))
    check("No iframe during image/video", bool(images and videos) and all(s.get("diagnostics",{}).get("iframe_count")==0 for s in images+videos))
    check("Repeated mixed cycle", len({s.get("item_started_at") for s in images if s.get("content_id")==4})>=2)
    transitions = []
    for sample in samples:
        key = (sample.get("browser_session"), sample.get("item_started_at"), sample.get("content_id"))
        if key[1] and (not transitions or key != transitions[-1]): transitions.append(key)
    durations = [b[1]-a[1] for a,b in zip(transitions,transitions[1:]) if a[0]==b[0] and a[2]==1 and b[2]==2]
    check("Configured image duration before video", bool(durations) and all(2.5<=value<=5 for value in durations))
    check("Browser recovery by real watchdog", killed and restarted)
    check("Cached playback with fixture network unavailable", any(s.get("elapsed",0)>95 and s.get("content_type")=="video" and s.get("playback_position",0)>1 for s in samples))
    checks.append({"name":"Visual fidelity and long-term process stability","status":"NOT TESTED"})
    return checks


def main(argv=None):
    parser = argparse.ArgumentParser(description="Direct Firefox test; no pytest, installation or operational commands")
    parser.add_argument("--dashboard-url", help="Observe this real URL separately, without fault injection")
    parser.add_argument("--duration", type=int, default=60, help="Continuous observation after display starts; minimum 60 seconds")
    parser.add_argument("--web-timeout", type=int, default=30, help="Real dashboard loading timeout, 1..60 seconds; no handshake deadline")
    parser.add_argument("--output", type=Path, help="New isolated output directory (relative paths are resolved before launching Player)")
    args = parser.parse_args(argv)
    if args.duration < 60 or not 1 <= args.web_timeout <= 60:
        parser.error("--duration must be >=60 and --web-timeout must be 1..60")
    output = (args.output or ROOT / "test-results" / ("firefox-" + uuid.uuid4().hex[:12])).expanduser().resolve()
    output.mkdir(parents=True, exist_ok=False)
    try:
        results = run_lab(output / "functional", dashboard_url=args.dashboard_url,
                          observation_seconds=args.duration, web_timeout=args.web_timeout)
    except Exception as exc:
        results = [{"name":"Firefox functional test", "status":"FAIL", "detail":type(exc).__name__ + ": " + str(exc)}]
    report = {"mode":"real-dashboard" if args.dashboard_url else "synthetic-faults", "production_approved":False,
              "observation_seconds":args.duration if args.dashboard_url else None, "web_timeout":args.web_timeout if args.dashboard_url else None,
              "results":results}
    (output / "report.json").write_text(json.dumps(report,indent=2,ensure_ascii=False),encoding="utf-8")
    lines = ["# Firefox functional qualification", "", "| Check | Status | Detail |", "|---|---|---|"]
    lines.extend(f"| {r['name']} | {r['status']} | {r.get('detail','')} |" for r in results)
    (output / "report.md").write_text("\n".join(lines)+"\n", encoding="utf-8")
    print(output / "report.md")
    return int(any(r["status"] in {"FAIL", "BLOCKED"} for r in results))


if __name__ == "__main__":
    raise SystemExit(main())
