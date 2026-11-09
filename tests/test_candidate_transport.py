"""Transport/installer safety contracts with local stubs, never remote requests."""
import io
import os
from pathlib import Path
import subprocess
from types import SimpleNamespace

import pytest
from player import player_updater as updater

ROOT = Path(__file__).resolve().parents[1]


def test_release_download_token_stays_on_configured_origin(tmp_path, monkeypatch):
    captured = []
    args = SimpleNamespace(server_base="https://lab.invalid", url="/api/player/TV-A/release/lab.zip", device_token="synthetic")
    def open_request(request, **kwargs):
        captured.append(request)
        return io.BytesIO(b"package")
    monkeypatch.setattr(updater.urllib.request, "build_opener", lambda *handlers: SimpleNamespace(open=open_request))
    destination = tmp_path / "download.zip"
    updater.download(args, destination)
    assert destination.read_bytes() == b"package"
    assert captured[0].get_header("Authorization") == "Bearer synthetic"
    args.url = "https://another.invalid/package.zip"
    with pytest.raises(ValueError, match="configured server"):
        updater.download(args, tmp_path / "forbidden.zip")
    assert len(captured) == 1 and not (tmp_path / "forbidden.zip").exists()


def test_release_and_ack_redirects_refused(tmp_path, monkeypatch):
    args = SimpleNamespace(server_base="https://lab.invalid", url="/release.zip", device_token="synthetic")
    def opener(*handlers):
        with pytest.raises(ValueError, match="redirects"):
            handlers[0].redirect_request(None, None, 302, "", {}, "https://another.invalid/")
        return SimpleNamespace(open=lambda *a, **kw: io.BytesIO(b"package"))
    monkeypatch.setattr(updater.urllib.request, "build_opener", opener)
    updater.download(args, tmp_path / "download.zip")
    updater.request_json(args.server_base, "TV-A", args.device_token, "1", {"status":"running"})


@pytest.mark.parametrize("kind", ["http", "argument-code"])
def test_installer_rejects_http_and_code_arguments_without_network(tmp_path, kind):
    bash = Path("C:/Program Files/Git/bin/bash.exe") if os.name == "nt" else Path("/bin/bash")
    if not bash.exists():
        pytest.skip("Bash unavailable")
    def posix(path):
        value = path.resolve().as_posix()
        return "/" + value[0].lower() + value[2:] if os.name == "nt" else value
    commands = tmp_path / "commands"
    commands.mkdir()
    # Account discovery and executable checks are synthetic. Any curl call leaves evidence.
    marker = tmp_path / "network-attempt"
    bodies = {"getent": "printf '%s\\n' 'lab:x:1000:1000::" + posix(tmp_path / "home") + ":/bin/bash'",
              "python3": "exit 99", "curl": "touch '" + posix(marker) + "'; exit 99"}
    for name, body in bodies.items():
        path = commands / name
        path.write_text("#!/bin/sh\n" + body + "\n", newline="\n")
        path.chmod(0o755)
    env = dict(os.environ, PATH=posix(commands) + ":/usr/bin:/bin")
    extra = ["--code", "synthetic-secret"] if kind == "argument-code" else []
    result = subprocess.run([str(bash), posix(ROOT / "bootstrap/install_player.sh"), "--server", "http://lab.invalid",
                             "--tv-id", "TEST", "--player-user", "lab", *extra], env=env, input=b"", capture_output=True, timeout=15)
    assert result.returncode != 0
    assert not marker.exists()
    assert b"synthetic-secret" not in result.stdout + result.stderr
    assert (b"HTTPS" if kind == "http" else b"--code") in result.stderr
