"""From-scratch installation kit (scripts/build_ab_kit.py).

Runs the builder inside a throw-away Git repository made from the current
tree (so the test never commits to the real repository) with the session's
synthetic RSA test key. Checks: exact commit, clean-tree rule, deterministic
package, LF checksums, signature verification, private-key refusal, no
overwrite, git bundle cloneable at the same commit.
"""
from pathlib import Path
import hashlib
import json
import shutil
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
GIT = shutil.which("git")
pytestmark = pytest.mark.skipif(not GIT, reason="git ausente: kit NÃO testado")


def run(*args, cwd=None, check=True):
    import os
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    return subprocess.run(list(map(str, args)), cwd=cwd, check=check, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", env=env)


@pytest.fixture
def repo(tmp_path):
    target = tmp_path / "repo"
    target.mkdir()
    files = run(GIT, "-C", ROOT, "ls-files", "-co", "--exclude-standard", "-z").stdout.split("\0")
    for name in filter(None, files):
        source = ROOT / name
        if source.is_file():
            (target / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target / name)
    ident = ["-c", "user.name=kit-test", "-c", "user.email=kit-test@invalid", "-c", "core.autocrlf=false"]
    run(GIT, "init", "-q", "-b", "kit-test", target)
    run(GIT, *ident, "-C", target, "add", "-A")
    run(GIT, *ident, "-C", target, "commit", "-qm", "kit test")
    return target


def build(repo, output, *extra):
    # -I ignores PYTHONIOENCODING; -X utf8 keeps the messages decodable on Windows.
    return run(sys.executable, "-X", "utf8", "-I", repo / "scripts/build_ab_kit.py", "--output", output, "--candidate", *extra,
               cwd=repo, check=False)


def test_kit_from_exact_commit_signed_and_verifiable(repo, tmp_path, rsa_test_key):
    private, public, openssl_dir = rsa_test_key
    openssl = shutil.which("openssl") or str(Path(openssl_dir) / "openssl")
    first = build(repo, tmp_path / "k1", "--public-key", public)
    assert first.returncode == 0, first.stderr
    package = tmp_path / "k1/pacotes/digital-signage-player-3.4.0-ab.4.zip"
    signature = tmp_path / "pkg.sig"
    run(openssl, "dgst", "-sha256", "-sign", private, "-out", signature, package)
    signed = build(repo, tmp_path / "k2", "--public-key", public, "--signature", signature)
    assert signed.returncode == 0, signed.stderr
    kit_dir = tmp_path / "k2"
    kit = json.loads((kit_dir / "KIT.json").read_text(encoding="utf-8"))
    commit = run(GIT, "-C", repo, "rev-parse", "HEAD").stdout.strip()
    assert kit["commit"] == commit and kit["branch"] == "kit-test" and kit["dirty"] is False and kit["signed"] is True
    assert (kit["server_version"], kit["player_version"], kit["player_capabilities"]) == ("2.5.0-rc.1", "3.4.0-ab.4", ["web_direct"])
    # Deterministic package: the signature made for the first build verifies the second.
    assert (kit_dir / "pacotes" / package.name).read_bytes() == package.read_bytes()
    # LF checksums covering every file.
    sums = (kit_dir / "SHA256SUMS").read_bytes()
    assert b"\r" not in sums and b"\r" not in (kit_dir / "KIT.json").read_bytes()
    listed = {}
    for line in sums.decode().splitlines():
        digest, name = line.split("  ", 1)
        listed[name] = digest
    files = {p.relative_to(kit_dir).as_posix() for p in kit_dir.rglob("*") if p.is_file() and p.name != "SHA256SUMS"}
    assert set(listed) == files
    for name, digest in listed.items():
        assert hashlib.sha256((kit_dir / name).read_bytes()).hexdigest() == digest, name
    # Never a private key; the fingerprint is printed, not stored.
    for path in kit_dir.rglob("*"):
        if path.is_file():
            assert b"PRIVATE KEY" not in path.read_bytes()
    assert "Fingerprint" in signed.stdout and "fingerprint" not in json.dumps(kit).lower()
    # git bundle clones to the exact commit; the plain tree has the Player installer.
    clone = tmp_path / "clone"
    run(GIT, "clone", "-q", "-b", "kit-test", kit_dir / kit["source_bundle"], clone)
    assert run(GIT, "-C", clone, "rev-parse", "HEAD").stdout.strip() == commit
    import tarfile
    with tarfile.open(kit_dir / kit["source_tree"]) as archive:
        names = archive.getnames()
    assert "digital-signage-2.5.0-rc.1/bootstrap/install_player.sh" in names
    assert "digital-signage-2.5.0-rc.1/player/ab/engine.py" in names


def test_kit_refusals(repo, tmp_path, rsa_test_key):
    private, public, _ = rsa_test_key
    bad = tmp_path / "bad.sig"
    bad.write_bytes(b"\x00" * 256)
    wrong = build(repo, tmp_path / "a", "--public-key", public, "--signature", bad)
    assert wrong.returncode == 1 and "assinatura não confere" in wrong.stderr
    secret = build(repo, tmp_path / "b", "--public-key", private)
    assert secret.returncode == 1 and "chave privada" in secret.stderr
    unsigned_key = build(repo, tmp_path / "c", "--signature", bad)
    assert unsigned_key.returncode == 1 and "--public-key" in unsigned_key.stderr
    assert build(repo, tmp_path / "d").returncode == 0
    again = build(repo, tmp_path / "d")
    assert again.returncode == 1 and "nunca sobrescreve" in again.stderr
    (repo / "README.md").write_text("alterado\n", encoding="utf-8")
    dirty = build(repo, tmp_path / "e")
    assert dirty.returncode == 1 and "faça o commit" in dirty.stderr
