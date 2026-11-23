"""Player capability ``web_direct`` (runtime, heartbeat, /health, signed manifest).

The server decides URL-without-fallback compatibility by declared capability,
never by version number. These tests pin the Player side of that contract.
"""
from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest

from player.ab import package as abpkg
import ab_support as sup
from test_ab_runtime import A, rt  # noqa: F401  (fixture re-export)

ROOT = Path(__file__).resolve().parents[1]


def test_runtime_declares_web_direct_only_with_fixed_render_web():
    source = (sup.RUNTIME_SRC / "local_player.py").read_text(encoding="utf-8")
    declared = abpkg._declared_capabilities(sup.RUNTIME_SRC / "local_player.py")
    assert declared == ("web_direct",) and source.count("PLAYER_CAPABILITIES = ") == 1
    # Coupling: web_direct may only ship with the fixed renderWeb() of this page.
    page = (sup.RUNTIME_SRC / "player_local.html").read_text(encoding="utf-8")
    body = page[page.index("function renderWeb("):page.index("function renderCurrent()")]
    assert body.count("new Image()") == 1 and body.index("new Image()") > body.index("const failed = reason =>")
    assert "Página indisponível no momento." in body and "WEB_FAILURE_ADVANCE_MS" in body


def test_heartbeat_declares_capabilities(rt, monkeypatch):
    sent = []
    monkeypatch.setattr(rt.mod, "post_json", lambda url, payload: sent.append(payload))
    rt.mod.prepare_runtime()
    rt.mod.send_heartbeat()
    assert sent[-1]["capabilities"] == ["web_direct"]
    assert sent[-1]["player_version"] == A        # capability is independent of the version field


def test_health_declares_capabilities(rt):
    server, worker = rt.serve()
    try:
        for _ in range(50):
            if rt.mod.worker_ticks > 1:
                break
            threading.Event().wait(0.1)
        status, body = rt.get("/health")
        health = json.loads(body)
        assert status == 200
        assert health["capabilities"] == ["web_direct"]
        assert health["release"]["capabilities"] == ["web_direct"]
    finally:
        rt.stop(server, worker)


def test_builder_copies_runtime_capabilities_into_signed_manifest(tmp_path):
    package, _ = sup.build(tmp_path, A)
    manifest = abpkg.safe_extract(package, tmp_path / "out", A)
    assert manifest["capabilities"] == ["web_direct"]
    assert abpkg.manifest_capabilities(manifest) == {"web_direct"}


def test_runtime_without_constant_builds_without_capabilities(tmp_path):
    source = sup.release_source(tmp_path, A)
    path = source / "local_player.py"
    text = path.read_text(encoding="utf-8")
    start = text.index("PLAYER_CAPABILITIES = ")
    path.write_text(text[:start] + text[text.index("\n", start) + 1:], encoding="utf-8")
    abpkg.build_package(source, tmp_path / "legacy.zip", A)
    manifest = abpkg.safe_extract(tmp_path / "legacy.zip", tmp_path / "out", A)
    assert manifest["capabilities"] == [] and abpkg.manifest_capabilities(manifest) == set()


def test_template_manifest_cannot_inject_capabilities(tmp_path):
    source = sup.release_source(tmp_path, A)
    text = (source / "local_player.py").read_text(encoding="utf-8")
    (source / "local_player.py").write_text(
        text.replace('PLAYER_CAPABILITIES = ("web_direct",)', "PLAYER_CAPABILITIES = ()"), encoding="utf-8")
    (source / "manifest.json").write_text(json.dumps({"capabilities": ["web_direct"]}), encoding="utf-8")
    abpkg.build_package(source, tmp_path / "x.zip", A)
    assert abpkg.read_manifest(tmp_path / "x.zip")["capabilities"] == []


def test_existing_ab_packages_have_no_capability():
    # 3.4.0-ab.1/2/3 manifests predate the field: absent means none.
    legacy = sup.ab_manifest("3.4.0-ab.2", {"local_player.py": b'PLAYER_VERSION = "3.4.0-ab.2"\n'})
    assert "capabilities" not in legacy
    assert abpkg.manifest_capabilities(abpkg.validate_manifest(legacy)) == set()
    assert abpkg.manifest_capabilities({"version": "3.3.0-rc.6"}) == set()   # RC manifest


@pytest.mark.parametrize("value", ["web_direct", ["Web_Direct"], ["web_direct", "web_direct"],
                                   [1], ["a" * 40], ["x-y"], [""], ["c%d" % i for i in range(33)]])
def test_malformed_capabilities_are_refused(value):
    manifest = sup.ab_manifest(A, {"local_player.py": b"x"})
    manifest["capabilities"] = value
    with pytest.raises(abpkg.PackageError, match="PKG_CAPABILITIES"):
        abpkg.validate_manifest(manifest)


def test_unknown_future_capability_is_accepted_by_format():
    manifest = sup.ab_manifest(A, {"local_player.py": b"x"})
    manifest["capabilities"] = ["web_direct", "future_feature"]
    assert abpkg.manifest_capabilities(abpkg.validate_manifest(manifest)) == {"web_direct", "future_feature"}
