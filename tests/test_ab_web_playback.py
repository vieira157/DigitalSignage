"""Runs tests/test_ab_web_playback.js (synthetic DOM, A/B runtime page).

Skips only when Node.js is absent; a skip is NOT an approval. Real Firefox
playback is validated on the Debian VM / Raspberry Pi.
"""
from pathlib import Path
import shutil
import subprocess

import pytest


def test_ab_web_playback_synthetic_dom():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js ausente: teste sintético do HTML A/B NÃO executado")
    subprocess.run([node, str(Path(__file__).with_suffix(".js"))], check=True, timeout=30)


def test_ab_page_has_no_fallback_first_rendering():
    page = (Path(__file__).resolve().parents[1] / "player/ab/release/player_local.html").read_text(encoding="utf-8")
    body = page[page.index("function renderWeb("):page.index("function renderCurrent()")]
    # The fallback image may only be created inside the failure handler.
    assert body.count("new Image()") == 1
    assert body.index("new Image()") > body.index("const failed = reason =>")
    assert "WEB_FAILURE_ADVANCE_MS" in body and "const WEB_FAILURE_ADVANCE_MS = 2000;" in page
