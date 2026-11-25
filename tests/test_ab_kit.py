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
    # Copies made on Windows lose the executable bit: keep the repository's modes.
    executables = [line.split("\t", 1)[1] for line in run(GIT, "-C", ROOT, "ls-files", "-s").stdout.splitlines()
                   if line.startswith("100755 ")]
    if executables:
        run(GIT, "-C", target, "update-index", "--chmod=+x", "--", *executables)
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
    package = tmp_path / "k1/pacotes/digital-signage-player-3.4.0-ab.5.zip"
    signature = tmp_path / "pkg.sig"
    run(openssl, "dgst", "-sha256", "-sign", private, "-out", signature, package)
    signed = build(repo, tmp_path / "k2", "--public-key", public, "--signature", signature)
    assert signed.returncode == 0, signed.stderr
    kit_dir = tmp_path / "k2"
    kit = json.loads((kit_dir / "KIT.json").read_text(encoding="utf-8"))
    commit = run(GIT, "-C", repo, "rev-parse", "HEAD").stdout.strip()
    assert kit["commit"] == commit and kit["branch"] == "kit-test" and kit["dirty"] is False and kit["signed"] is True
    assert (kit["server_version"], kit["player_version"], kit["player_capabilities"]) == ("2.5.0-rc.1", "3.4.0-ab.5", ["web_direct"])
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


# --- Line endings (regression: git archive + core.autocrlf=true on Windows) ---

LINUX_TEXT = (".sh", ".service", ".timer", ".path", ".py", ".example", ".template", ".conf",
              ".html", ".js", ".json", ".md", ".txt", ".toml", ".ini")
LINUX_FILES = {  # path -> required tar mode
    "player/ab/systemd/user/ds-player-restart.path": 0o644,
    "player/ab/systemd/user/ds-player-restart.service": 0o644,
    "player/ab/systemd/user/ds-player.service": 0o644,
    "player/ab/systemd/system/ds-updater.service": 0o644,
    "player/ab/systemd/system/ds-updater.timer": 0o644,
    "player/ab/systemd/system/ds-updater-boot.service": 0o644,
    "bootstrap/install_player.sh": 0o755,
    "deploy/linux/complete-install.sh": 0o755,
    "deploy/linux/update-server.sh": 0o755,
    "deploy/linux/backup-server.sh": 0o755,
    "deploy/linux/restore-server.sh": 0o755,
    "deploy/linux/preflight-server.sh": 0o755,
    "deploy/linux/digital-signage.env.example": 0o644,
    "deploy/linux/nginx-digital-signage.conf.template": 0o644,
    "player/ds_updater.py": 0o644,
}


def run_bytes(*args):
    return subprocess.run(list(map(str, args)), check=True, capture_output=True).stdout


def blob(repo, path):
    return run_bytes(GIT, "-C", repo, "cat-file", "blob", f"HEAD:{path}")


def hostile_line_endings(repo):
    """Windows-like conversion settings, local to the throw-away repository
    (never the machine's own Git configuration): autocrlf, eol and an
    info/attributes rule that converts every text file to CRLF on export."""
    run(GIT, "-C", repo, "config", "core.autocrlf", "true")
    run(GIT, "-C", repo, "config", "core.eol", "crlf")
    info = Path(run(GIT, "-C", repo, "rev-parse", "--git-path", "info/attributes").stdout.strip())
    info = info if info.is_absolute() else repo / info
    info.parent.mkdir(parents=True, exist_ok=True)
    info.write_text("* text eol=crlf\n*.png binary\n", encoding="utf-8")


def test_kit_keeps_linux_line_endings_under_autocrlf(repo, tmp_path):
    import tarfile
    hostile_line_endings(repo)
    # The scenario reproduces the original defect: this exact configuration
    # makes `git archive` (the former implementation) emit CRLF for the unit.
    archived = run_bytes(GIT, "-C", repo, "archive", "--format=tar", "HEAD",
                         "player/ab/systemd/user/ds-player-restart.path")
    assert b"\r\n" in archived, "cenário não reproduz a conversão CRLF do git archive"

    result = build(repo, tmp_path / "k")
    assert result.returncode == 0, result.stderr
    kit_dir = tmp_path / "k"
    kit = json.loads((kit_dir / "KIT.json").read_bytes())
    tree = {}
    for line in run_bytes(GIT, "-C", repo, "ls-tree", "-r", "-z", "HEAD").split(b"\0"):
        if line:
            meta, path = line.split(b"\t", 1)
            tree[path.decode()] = meta.split()[0].decode()
    prefix = "digital-signage-2.5.0-rc.1/"
    files = {}
    with tarfile.open(kit_dir / kit["source_tree"]) as archive:
        for member in archive.getmembers():
            assert (member.name + "/").startswith(prefix) and ".." not in member.name.split("/")
            assert member.uid == member.gid == 0
            if member.isfile():
                files[member.name[len(prefix):]] = (member.mode, archive.extractfile(member).read())
    # Exactly the files of the commit, byte for byte, with the commit's modes.
    assert set(files) == set(tree)
    for path, (mode, data) in files.items():
        assert data == blob(repo, path), path
        assert mode == (0o755 if tree[path] == "100755" else 0o644), path
    # Linux text files: LF only, no NUL.
    linux = [p for p in files if p.endswith(LINUX_TEXT) or p.split("/")[-1] in {".gitignore", ".gitattributes"}]
    assert len(linux) > 100
    for path in linux:
        assert b"\r" not in files[path][1] and b"\0" not in files[path][1], path
    for path, mode in LINUX_FILES.items():
        got_mode, data = files[path]
        assert got_mode == mode and data and b"\r" not in data, path
        if path.endswith(".sh"):
            assert data.startswith(b"#!"), path
    unit = files["player/ab/systemd/user/ds-player-restart.path"][1]
    assert b"\n[Path]\nPathChanged=/opt/ds-player/current\nUnit=ds-player-restart.service\n" in unit
    # Binary content untouched (a PNG legitimately contains CR LF bytes).
    png = files["static/images/arvedi-logo.png"][1]
    assert png.startswith(b"\x89PNG\r\n\x1a\n") and png == blob(repo, "static/images/arvedi-logo.png")
    # Kit text and guide are the committed bytes; checksums cover everything.
    assert (kit_dir / "LEIA-ME.md").read_bytes() == blob(repo, "docs/deploy/INSTALACAO_DO_ZERO.md")
    for name in ("SHA256SUMS", "KIT.json", "pacotes/digital-signage-player-3.4.0-ab.5.zip.sha256"):
        assert b"\r" not in (kit_dir / name).read_bytes(), name
    for line in (kit_dir / "SHA256SUMS").read_text(encoding="utf-8").splitlines():
        digest, name = line.split("  ", 1)
        assert hashlib.sha256((kit_dir / name).read_bytes()).hexdigest() == digest, name
    assert kit["commit"] == run(GIT, "-C", repo, "rev-parse", "HEAD").stdout.strip() and kit["dirty"] is False
    assert (kit["player_version"], kit["player_capabilities"], kit["signed"]) == ("3.4.0-ab.5", ["web_direct"], False)
    # Player package: verified extraction, committed runtime bytes, metadata.
    from player.ab import package as abpkg
    package = kit_dir / kit["package"]["file"]
    assert hashlib.sha256(package.read_bytes()).hexdigest() == kit["package"]["sha256"]
    manifest = abpkg.safe_extract(package, tmp_path / "x", "3.4.0-ab.5")
    assert manifest["capabilities"] == ["web_direct"] and manifest["package_format"] == "ab-1"
    assert set(manifest["target"]["architectures"]) == {"aarch64", "armv7l", "x86_64"}
    for name in ("local_player.py", "player_local.html"):
        data = (tmp_path / "x" / name).read_bytes()
        assert data == blob(repo, f"player/ab/release/{name}") and b"\r" not in data, name
    # Bundle: clone at the exact commit with the identical tree.
    clone = tmp_path / "clone"
    run(GIT, "clone", "-q", "-b", "kit-test", kit_dir / kit["source_bundle"], clone)
    assert run(GIT, "-C", clone, "rev-parse", "HEAD").stdout == run(GIT, "-C", repo, "rev-parse", "HEAD").stdout
    assert run(GIT, "-C", clone, "rev-parse", "HEAD^{tree}").stdout == run(GIT, "-C", repo, "rev-parse", "HEAD^{tree}").stdout
    # Reproducible: a second build of the same commit gives identical artifacts.
    again = build(repo, tmp_path / "k2")
    assert again.returncode == 0, again.stderr
    for name in (kit["source_tree"], kit["package"]["file"]):
        assert (tmp_path / "k2" / name).read_bytes() == (kit_dir / name).read_bytes(), name
    # Existing output directory is still refused (never overwritten).
    refused = build(repo, tmp_path / "k")
    assert refused.returncode == 1 and "nunca sobrescreve" in refused.stderr


def test_source_tree_verification_detects_converted_file(repo, tmp_path):
    """The builder's own check rejects an archive whose file differs from its blob."""
    import importlib.util
    import io
    import tarfile
    spec = importlib.util.spec_from_file_location("kitbuilder", repo / "scripts/build_ab_kit.py")
    builder = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(builder)
    builder.ROOT = repo
    commit = run(GIT, "-C", repo, "rev-parse", "HEAD").stdout.strip()
    entries = builder.commit_entries(commit)
    target = tmp_path / "src.tar.gz"
    assert builder.write_source_tree(commit, target, "p/") == len(entries)
    bad = tmp_path / "bad.tar.gz"
    with tarfile.open(target) as src, tarfile.open(bad, "w:gz") as dst:
        for member in src.getmembers():
            data = src.extractfile(member).read() if member.isfile() else None
            if member.name == "p/player/ab/systemd/user/ds-player-restart.path":
                data = data.replace(b"\n", b"\r\n")
                member.size = len(data)
            dst.addfile(member, io.BytesIO(data) if data is not None else None)
    with pytest.raises(builder.KitError, match="diverge do commit"):
        builder.verify_source_tree(bad, "p/", entries)
