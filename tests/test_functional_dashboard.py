"""Observation policy and isolated launcher regressions; no external HTTP or Firefox."""
import ast
import inspect
import io
import json
from pathlib import Path
from types import SimpleNamespace
import urllib.parse

import pytest
from scripts import functional_lab as lab


def samples(state="web_display_started", length=61, fresh=True):
    return [{"elapsed":n, "render_state":state, "browser_session":"lab", "item_started_at":1000,
             "telemetry_fresh":fresh, "diagnostics":{"iframe_count":1}} for n in range(length)]


def test_nonintegrated_dashboard_is_not_failed_for_missing_message():
    results = lab.dashboard_results(samples(), 60)
    assert [r["status"] for r in results] == ["PASS", "NOT TESTED", "NOT TESTED"]


def test_optional_readiness_is_preserved():
    assert lab.dashboard_results(samples("web_confirmed"),60)[1]["status"] == "PASS"


@pytest.mark.parametrize("state",["web_loading","web_loaded","web_accessible","web_timeout","web_blocked","web_unavailable"])
def test_load_or_failure_does_not_prove_display(state):
    assert lab.dashboard_results(samples(state),60)[0]["status"] == "FAIL"


def test_stale_or_short_observation_never_passes():
    assert not lab.dashboard_observation(samples(length=60),60)[0]
    assert not lab.dashboard_observation(samples(fresh=False),60)[0]
    data = samples(length=90)
    data[40]["browser_session"] = "restart"
    assert not lab.dashboard_observation(data,60)[0]
    data = samples(length=60) + [{**samples()[0],"elapsed":120}]
    assert not lab.dashboard_observation(data,60)[0]


def test_real_url_not_replaced_by_synthetic_faults():
    payload = {}
    lab.configure_real_dashboard(payload,"http://dashboard.invalid:82/",60,30)
    original = json.dumps(payload,sort_keys=True)
    for elapsed in (41,71,100):
        lab.inject_synthetic_faults(payload,"http://127.0.0.1:1234",elapsed)
    assert json.dumps(payload,sort_keys=True) == original
    assert payload["playlist"][0]["duration_sec"] >= 90
    assert payload["playlist"][0]["content"]["web_timeout"] == 30


def test_synthetic_failure_injection_remains_available():
    payload = {"revision":"lab-only","playlist":[{}, {}, {"content":{}}]}
    lab.inject_synthetic_faults(payload,"http://127.0.0.1:1234",41)
    assert payload["playlist"][2]["content"]["web_url"].endswith("/unavailable")
    lab.inject_synthetic_faults(payload,"http://127.0.0.1:1234",71)
    assert payload["playlist"][2]["content"]["web_url"].endswith("/timeout")
    assert payload["playlist"][2]["content"]["web_timeout"] == 2


def test_relative_work_produces_absolute_launch_and_sixty_second_observation(tmp_path,monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(lab.sys,"platform","linux")
    monkeypatch.setattr(lab.os,"geteuid",lambda:1000,raising=False)
    monkeypatch.setenv("DISPLAY",":0")
    monkeypatch.setenv("DS_DEVICE_TOKEN","must-not-be-inherited")
    monkeypatch.setattr(lab.shutil,"which",lambda name:"/usr/bin/"+name)
    clock = [0.0]
    monkeypatch.setattr(lab.time,"monotonic",lambda:clock[0])
    monkeypatch.setattr(lab.time,"time",lambda:1000+clock[0])
    monkeypatch.setattr(lab.time,"sleep",lambda seconds:clock.__setitem__(0,clock[0]+1))
    monkeypatch.setattr(lab.threading,"Thread",lambda **kw:SimpleNamespace(start=lambda:None))
    captured = {}
    def server(address,handler):
        captured["payload"] = inspect.getclosurevars(handler.do_GET).nonlocals["payload"]
        return SimpleNamespace(server_port=12345,serve_forever=lambda:None,shutdown=lambda:None,server_close=lambda:None)
    monkeypatch.setattr(lab,"ThreadingHTTPServer",server)
    class Socket:
        def __enter__(self): return self
        def __exit__(self,*args): pass
        def bind(self,address): pass
        def getsockname(self): return ("127.0.0.1",18765)
    monkeypatch.setattr(lab.socket,"socket",Socket)
    def launch(command,**kwargs):
        captured.update(command=command,**kwargs)
        return SimpleNamespace(terminate=lambda:None,wait=lambda **kw:None)
    monkeypatch.setattr(lab.subprocess,"Popen",launch)
    monkeypatch.setattr(lab.subprocess,"run",lambda *a,**kw:pytest.fail("No ffmpeg or shell needed for real dashboard"))
    monkeypatch.setattr(lab.os,"kill",lambda *a:pytest.fail("No intentional Firefox interruption in real observation"))
    monkeypatch.setattr(lab,"inject_synthetic_faults",lambda *a:pytest.fail("No fault injection in real observation"))
    def health(*args,**kwargs):
        return io.StringIO(json.dumps({"playback":{"render_state":"web_display_started", "reported_at":1000+clock[0],
            "browser_session":"real-test", "item_started_at":1000, "diagnostics":{"iframe_count":1}},"browser_running":True}))
    monkeypatch.setattr(lab,"urlopen",health)
    result = lab.run_lab(Path("relative/work"),dashboard_url="http://dashboard.invalid:82/")
    assert result[0]["status"] == "PASS"
    assert clock[0] >= 60
    assert Path(captured["command"][1]).is_absolute()
    assert captured["cwd"].is_absolute()
    assert Path(captured["env"]["HOME"]).is_absolute()
    assert "DS_DEVICE_TOKEN" not in captured["env"]
    assert captured["payload"]["playlist"][0]["content"]["web_url"] == "http://dashboard.invalid:82/"
    assert (tmp_path/"relative/work/samples.json").is_file()


def test_direct_command_does_not_run_pytest(tmp_path,monkeypatch):
    monkeypatch.setattr(lab,"run_lab",lambda work,**kwargs:[{"name":"observation","status":"NOT TESTED"}])
    monkeypatch.setattr(lab.subprocess,"run",lambda *a,**kw:pytest.fail("Direct CLI must not run pytest"))
    assert lab.main(["--dashboard-url","http://dashboard.invalid/","--output",str(tmp_path/"direct")]) == 0
    assert json.loads((tmp_path/"direct/report.json").read_text())["mode"] == "real-dashboard"


def test_player_probe_uses_configured_timeout(monkeypatch):
    source = Path(__file__).resolve().parents[1]/"player/local_player.py"
    tree=ast.parse(source.read_text(encoding="utf-8"))
    cls=next(n for n in tree.body if isinstance(n,ast.ClassDef) and n.name=="PlayerHandler")
    method=next(n for n in cls.body if isinstance(n,ast.FunctionDef) and n.name=="_handle_get_or_head")
    captured={}
    def probe(url,timeout): captured.update(url=url,timeout=timeout);return {"status":"accessible"}
    monkeypatch.setitem(lab.sys.modules,"web_content",SimpleNamespace(probe=probe))
    scope={"urllib":SimpleNamespace(parse=urllib.parse),"json":json,
        "load_state":lambda:{"playlist":[{"content":{"content_type":"web","web_url":"http://dashboard.invalid/","web_timeout":30}}]}}
    exec(compile(ast.Module(body=[method],type_ignores=[]),"probe-handler","exec"),scope)
    scope["_handle_get_or_head"](SimpleNamespace(path="/web-probe?url=http%3A%2F%2Fdashboard.invalid%2F",_send_bytes=lambda *a:None))
    assert captured["timeout"] == 30
