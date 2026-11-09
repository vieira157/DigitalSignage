from pathlib import Path
import shutil
import subprocess
import pytest


def test_synthetic_browser_lifecycle():
    node=shutil.which("node")
    if not node:
        pytest.skip("Optional Node.js synthetic DOM checks; real Firefox is tested by functional_lab")
    subprocess.run([node,str(Path(__file__).with_suffix(".js"))],check=True,timeout=20)
