"""A/B installer transport options (--http / --lab-http / HTTPS).

Only argument validation, which happens before any file, key, network or
system change; runs with bash and --test-root on any host that has bash.
The /health declaration check and the real installation run on the Debian VM.
"""
from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]
INSTALLER = ROOT / "bootstrap/install_player.sh"


def bash():
    found = shutil.which("bash")
    if not found:
        pytest.skip("bash ausente: validação de argumentos do instalador NÃO executada")
    return found


def posix(path: Path) -> str:
    text = str(path).replace("\\", "/")
    return "/" + text[0].lower() + text[2:] if len(text) > 1 and text[1] == ":" else text


def run(tmp_path, server, *flags):
    root = tmp_path / "root"
    root.mkdir(exist_ok=True)
    return subprocess.run([bash(), posix(INSTALLER), "--server", server, "--tv-id", "TV01", "--player-user", "pi",
                           "--test-root", posix(root), *flags],
                          capture_output=True, text=True, timeout=60)


@pytest.mark.parametrize("server,flags,message", [
    ("http://srv.invalid", [], "HTTP exige --http"),
    ("https://srv.invalid", ["--http"], "exigem servidor http://"),
    ("https://srv.invalid", ["--lab-http"], "exigem servidor http://"),
    ("http://srv.invalid", ["--http", "--lab-http"], "nunca os dois"),
    ("ftp://srv.invalid", ["--http"], "scheme://host"),
])
def test_transport_options_are_refused_before_any_change(tmp_path, server, flags, message):
    result = run(tmp_path, server, *flags)
    assert result.returncode != 0
    assert message in result.stderr, result.stderr
    assert list((tmp_path / "root").iterdir()) == [], "nada foi gravado"


@pytest.mark.parametrize("server,flags", [
    ("http://srv.invalid", ["--http"]),
    ("http://srv.invalid:8000", ["--lab-http"]),
    ("https://srv.invalid", []),
])
def test_valid_transport_passes_to_next_check(tmp_path, server, flags):
    # The next validation is the presence of package/signature/key files.
    result = run(tmp_path, server, *flags)
    assert result.returncode != 0 and "arquivo ausente" in result.stderr, result.stderr
    assert list((tmp_path / "root").iterdir()) == []


def test_http_mode_checks_server_declaration_before_reading_the_code():
    text = INSTALLER.read_text(encoding="utf-8")
    check = text.index("<<'PYTRANSPORT'")
    prompt = text.index('read -rsp "Código de provisionamento: "')
    assert check < prompt, "transporte conferido antes de solicitar o código"
    block = text[check:text.index("\nPYTRANSPORT\n")]
    assert 'health.get("transport") != "http"' in block and 'health.get("lab_http_enabled") is True' in block
    assert "NoRedirect" in block
