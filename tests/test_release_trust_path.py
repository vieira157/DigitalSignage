"""Release trust key location (LAB finding 23/11/2026).

complete-install.sh makes /etc/digital-signage root-only (0700). A trust key
inside it cannot be read by the service (user digital-signage): every release
upload failed with REL_VALIDATION: PermissionError. The key now lives in
/etc/digital-signage-trust (root 0755) and the preflight verifies that the
service can read the configured key.
"""
from pathlib import Path
from types import SimpleNamespace
import re
import sys

import pytest

from test_linux_deployment import load

ROOT = Path(__file__).resolve().parents[1]
EXPECTED = "/etc/digital-signage-trust/player-release-public.pem"
CONFIG_DIR = "/etc/digital-signage/"


def test_every_default_points_outside_the_root_only_config_dir():
    example = (ROOT / "deploy/linux/digital-signage.env.example").read_text(encoding="utf-8")
    configured = re.search(r"(?m)^DS_RELEASE_TRUST_KEY=(.*)$", example).group(1).strip()
    defaults = re.findall(r'DS_RELEASE_TRUST_KEY", "([^"]+)"',
                          (ROOT / "app.py").read_text(encoding="utf-8")
                          + (ROOT / "deploy/release_validation.py").read_text(encoding="utf-8"))
    ops = load(ROOT / "deploy/linux/server_ops.py", "trust_path_ops")
    assert configured == EXPECTED and defaults == [EXPECTED, EXPECTED]
    assert str(ops.DEFAULT_RELEASE_TRUST_KEY).replace("\\", "/") == EXPECTED
    assert not EXPECTED.startswith(CONFIG_DIR)


def test_complete_install_creates_readable_trust_dir_next_to_private_config():
    text = (ROOT / "deploy/linux/complete-install.sh").read_text(encoding="utf-8")
    private = text.index("install -d -o root -g root -m 0700 /etc/digital-signage\n")
    trust = text.index("install -d -o root -g root -m 0755 /etc/digital-signage-trust\n")
    assert private < trust < text.index('install -o root -g root -m 0600 deploy/linux/digital-signage.env.example')


def test_guides_never_place_the_server_key_in_the_config_dir():
    for name in ("INSTALACAO_DO_ZERO.md", "LINUX_SERVER.md", "ASSINATURA_DO_PLAYER.md", "CHECKLIST_HOMOLOGACAO_AB.md"):
        text = (ROOT / "docs/deploy" / name).read_text(encoding="utf-8")
        assert "/etc/digital-signage/player-release-public.pem" not in text, name
        assert EXPECTED in text, name


@pytest.fixture
def preflight(tmp_path, monkeypatch):
    """Server preflight with every system probe stubbed; only the key check is real."""
    ops = load(ROOT / "deploy/linux/server_ops.py", "trust_preflight_ops")
    data = tmp_path / "data"
    for sub in ("media", "releases"):
        (data / sub).mkdir(parents=True)
    for name, value in (("DATA", data), ("ENV", tmp_path / "server.env"), ("BACKUPS", tmp_path),
                        ("APP", ROOT), ("VENV", ROOT / ".venv")):
        monkeypatch.setattr(ops, name, value)
    monkeypatch.setitem(sys.modules, "pwd", SimpleNamespace(getpwnam=lambda name: object()))
    monkeypatch.setitem(sys.modules, "grp", SimpleNamespace(getgrnam=lambda name: object()))
    monkeypatch.setattr(ops, "protected_code", lambda *args: None)
    monkeypatch.setattr(ops.shutil, "which", lambda name: "/usr/bin/" + name)
    monkeypatch.setattr(ops.socket, "getaddrinfo", lambda *args: [])
    monkeypatch.setattr(ops.subprocess, "run", lambda *args, **kwargs: SimpleNamespace(returncode=1))
    unreadable = set()

    def run(*args, **kwargs):
        if args[:5] == ("runuser", "-u", "digital-signage", "--", "/usr/bin/test") and str(args[-1]) in unreadable:
            raise RuntimeError("Permission denied")

    monkeypatch.setattr(ops, "run", run)

    def execute(key, *, readable=True):
        values = {"DS_TRANSPORT": "http", "DS_PUBLIC_BASE_URL": "http://192.0.2.10", "DS_INITIAL_ADMIN_PASSWORD": "x" * 16}
        if key is not None:
            values["DS_RELEASE_TRUST_KEY"] = str(key)
        monkeypatch.setattr(ops, "validate_env", lambda *args: values)
        unreadable.clear()
        if not readable:
            unreadable.add(str(key))
        try:
            ops.preflight("offline")
            failures = ""
        except RuntimeError as exc:
            failures = str(exc)
        return failures

    execute.ops = ops
    return execute


def test_preflight_passes_when_service_reads_the_key(preflight, tmp_path, capsys):
    key = tmp_path / "trust/release-public.pem"
    key.parent.mkdir()
    key.write_text("public")
    failures = preflight(key)
    out = capsys.readouterr().out
    assert "OK: chave de releases legível pelo serviço" in out
    assert "chave de releases" not in failures


def test_preflight_fails_when_service_cannot_read_the_key(preflight, tmp_path, capsys):
    key = tmp_path / "etc-digital-signage/player-release-public.pem"    # e.g. inside the 0700 dir
    key.parent.mkdir()
    key.write_text("public")
    failures = preflight(key, readable=False)
    out = capsys.readouterr().out
    assert "FALHA: chave de releases legível pelo serviço" in out
    assert "chave de releases legível pelo serviço" in failures


def test_preflight_only_warns_when_key_not_installed_yet(preflight, tmp_path, capsys):
    failures = preflight(tmp_path / "absent.pem")
    out = capsys.readouterr().out
    assert "AVISO: chave de releases ausente" in out and "REL_TRUST" in out
    assert "chave de releases" not in failures and "FALHA: chave de releases" not in out


def test_preflight_uses_default_path_without_variable(preflight, tmp_path, monkeypatch, capsys):
    # The real default may exist on the host running the suite (a configured
    # server): point it at an absent path so the result never depends on the host.
    default = tmp_path / "etc/digital-signage-trust/player-release-public.pem"
    monkeypatch.setattr(preflight.ops, "DEFAULT_RELEASE_TRUST_KEY", default)
    preflight(None)
    out = capsys.readouterr().out
    assert f"AVISO: chave de releases ausente ({default})" in out    # default path used and reported
