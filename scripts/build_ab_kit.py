"""Build the from-scratch installation kit of the A/B line (server + Player).

The kit is made from ONE exact Git commit (clean tree required) and contains:

    KIT.json                         commit, versions, file list
    SHA256SUMS                       every file of the kit
    LEIA-ME.md                       copy of docs/deploy/INSTALACAO_DO_ZERO.md
    digital-signage-<server>-<commit>.tar.gz
                                     same commit as a plain tree (Player without git)
    digital-signage-<server>-<commit>.bundle
                                     git bundle of the branch: `git clone` gives a real
                                     checkout at the exact commit (server backup/update
                                     read `git rev-parse HEAD`; the Player installer runs
                                     from the same checkout)
    pacotes/digital-signage-player-<player>.zip (+ .sha256)
                                     ab-1 Player package built from the same commit
    pacotes/<package>.zip.sig        only if --signature is given (signed elsewhere)
    chave/release-public.pem         only if --public-key is given

This script NEVER signs and refuses anything that looks like a private key.
Signing is an administrative step done outside the repository:
    openssl dgst -sha256 -sign <privada.pem> -out <pacote>.zip.sig <pacote>.zip
The public-key fingerprint is printed for out-of-band transmission and is NOT
written into the kit (the installer must receive it through another channel).

Usage:
    python scripts/build_ab_kit.py --output DIR [--candidate]
        [--signature PKG.zip.sig --public-key release-public.pem]
"""
from __future__ import annotations

import argparse
import ast
import gzip
import hashlib
import io
import json
import subprocess
import sys
import tarfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from player.ab import package as abpkg  # noqa: E402


class KitError(Exception):
    pass


def git(*args: str) -> str:
    return subprocess.run(["git", "-C", str(ROOT), *args], check=True, capture_output=True, text=True).stdout.strip()


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def committed(commit: str, path: str) -> bytes:
    # cat-file returns the raw blob: no textconv, filters or eol conversion.
    return subprocess.run(["git", "-C", str(ROOT), "cat-file", "blob", f"{commit}:{path}"],
                          check=True, capture_output=True).stdout


TREE_MODES = {"100644": 0o644, "100755": 0o755}


def commit_entries(commit: str) -> list[tuple[str, str, str]]:
    """(mode, blob oid, path) of every file of the commit, from the object database."""
    out = subprocess.run(["git", "-C", str(ROOT), "ls-tree", "-r", "-z", "--full-tree", commit],
                         check=True, capture_output=True).stdout
    entries = []
    for record in filter(None, out.split(b"\0")):
        meta, path = record.split(b"\t", 1)
        mode, kind, oid = meta.decode().split()
        if kind != "blob" or mode not in TREE_MODES and mode != "120000":
            raise KitError(f"entrada não suportada no commit: {mode} {kind} {path.decode(errors='replace')}")
        entries.append((mode, oid, path.decode("utf-8")))
    return entries


def git_blob_oid(data: bytes) -> str:
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def write_source_tree(commit: str, target: Path, prefix: str) -> int:
    """Plain .tar.gz of the commit made from the RAW blobs.

    `git archive` applies checkout conversions (core.autocrlf, core.eol, the
    text/eol attributes, info/attributes): on Windows with core.autocrlf=true
    it turned LF files not covered by an explicit eol=lf rule (e.g. the
    systemd unit ds-player-restart.path) into CRLF. Reading the blobs with
    `git cat-file` returns exactly the committed bytes whatever the Git
    configuration, attributes or OS, so text keeps LF and binaries are never
    touched. Modes (0644/0755) and symlinks come from the tree; owner is
    root:root and mtime is the commit time, so the archive is reproducible.
    """
    entries = commit_entries(commit)
    mtime = int(git("show", "-s", "--format=%ct", commit))
    batch = subprocess.run(["git", "-C", str(ROOT), "cat-file", "--batch"],
                           input="".join(oid + "\n" for _, oid, _ in entries).encode(),
                           check=True, capture_output=True).stdout
    blobs, offset = {}, 0
    for _, oid, _ in entries:
        end = batch.index(b"\n", offset)
        got_oid, kind, size = batch[offset:end].decode().split()
        data = batch[end + 1:end + 1 + int(size)]
        offset = end + 1 + int(size) + 1
        if got_oid != oid or kind != "blob" or git_blob_oid(data) != oid:
            raise KitError(f"blob inconsistente: {oid}")
        blobs[oid] = data
    directories = sorted({"/".join(p.split("/")[:i]) for _, _, p in entries for i in range(1, p.count("/") + 1)})

    def info(name: str, kind: bytes, mode: int, size: int = 0) -> tarfile.TarInfo:
        item = tarfile.TarInfo(prefix + name)
        item.type, item.mode, item.size, item.mtime = kind, mode, size, mtime
        item.uid = item.gid = 0
        item.uname = item.gname = "root"
        return item

    with target.open("wb") as raw, gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=mtime) as zipped, \
            tarfile.open(fileobj=zipped, mode="w", format=tarfile.PAX_FORMAT) as archive:
        archive.addfile(info("", tarfile.DIRTYPE, 0o755))
        for name in directories:
            archive.addfile(info(name + "/", tarfile.DIRTYPE, 0o755))
        for mode, oid, path in sorted(entries, key=lambda e: e[2]):
            data = blobs[oid]
            if mode == "120000":
                link = info(path, tarfile.SYMTYPE, 0o777)
                link.linkname = data.decode("utf-8")
                archive.addfile(link)
            else:
                archive.addfile(info(path, tarfile.REGTYPE, TREE_MODES[mode], len(data)), io.BytesIO(data))
    verify_source_tree(target, prefix, entries)
    return len(entries)


def verify_source_tree(target: Path, prefix: str, entries) -> None:
    """Every file of the archive must be byte-identical to its commit blob."""
    expected = {path: (mode, oid) for mode, oid, path in entries}
    seen = set()
    with tarfile.open(target) as archive:
        for member in archive.getmembers():
            # tarfile drops the trailing slash of directory names ("p/" -> "p").
            if not (member.name + "/").startswith(prefix) or ".." in member.name.split("/"):
                raise KitError(f"membro fora do prefixo: {member.name}")
            if member.isdir():
                continue
            name = member.name[len(prefix):]
            mode, oid = expected.get(name, (None, None))
            if member.issym():
                ok = mode == "120000" and git_blob_oid(member.linkname.encode("utf-8")) == oid
            else:
                ok = (member.isfile() and mode in TREE_MODES and member.mode == TREE_MODES[mode]
                      and git_blob_oid(archive.extractfile(member).read()) == oid)
            if not ok:
                raise KitError(f"arquivo do código diverge do commit: {name}")
            seen.add(name)
    if seen != set(expected):
        raise KitError("o arquivo do código não contém exatamente os arquivos do commit")


def literal(source: bytes, name: str):
    tree = ast.parse(source.decode("utf-8"))
    values = [ast.literal_eval(n.value) for n in tree.body if isinstance(n, ast.Assign)
              and any(isinstance(t, ast.Name) and t.id == name for t in n.targets)]
    if len(values) != 1:
        raise KitError(f"{name} ausente ou duplicado")
    return values[0]


def refuse_private(path: Path) -> None:
    data = path.read_bytes()[:65536]
    if b"PRIVATE KEY" in data or "private" in path.name.lower() or path.suffix.lower() == ".key":
        raise KitError(f"recusado: {path.name} parece chave privada")


def public_key_fingerprint(path: Path) -> str:
    der = subprocess.run(["openssl", "pkey", "-pubin", "-in", str(path), "-outform", "DER"],
                         check=True, capture_output=True).stdout
    return hashlib.sha256(der).hexdigest()


def build(output: Path, *, candidate: bool, signature: Path | None, public_key: Path | None,
          allow_dirty: bool = False) -> dict:
    status = git("status", "--porcelain")
    if status and not allow_dirty:
        raise KitError("árvore Git com alterações: faça o commit antes de gerar o kit")
    commit = git("rev-parse", "HEAD")
    short = commit[:7]
    branch = git("branch", "--show-current")
    if not branch:
        raise KitError("HEAD destacado: gere o kit a partir de uma branch")
    runtime = committed(commit, "player/ab/release/local_player.py")
    player = literal(runtime, "PLAYER_VERSION")
    capabilities = list(literal(runtime, "PLAYER_CAPABILITIES"))
    server = literal(committed(commit, "app.py"), "APP_VERSION")
    if output.exists() and any(output.iterdir()):
        raise KitError(f"{output} já existe e não está vazio: o kit nunca sobrescreve artefatos")
    (output / "pacotes").mkdir(parents=True, exist_ok=True)

    source = output / f"digital-signage-{server}-{short}.bundle"
    # Only committed history (no working tree, local data, venv, DB or secrets).
    subprocess.run(["git", "-C", str(ROOT), "bundle", "create", str(source.resolve()), branch],
                   check=True, capture_output=True)
    subprocess.run(["git", "-C", str(ROOT), "bundle", "verify", str(source.resolve())], check=True, capture_output=True)
    # Same commit as a plain tree for Player machines without git, from the raw
    # blobs (never `git archive`: it applies core.autocrlf/eol conversions).
    tree = output / f"digital-signage-{server}-{short}.tar.gz"
    write_source_tree(commit, tree, f"digital-signage-{server}/")

    package = output / "pacotes" / f"digital-signage-player-{player}.zip"
    with_tree = output / ".release-src"
    # Build from the committed runtime, not from the working tree.
    with_tree.mkdir()
    for name in ("local_player.py", "player_local.html"):
        (with_tree / name).write_bytes(committed(commit, f"player/ab/release/{name}"))
    digest = abpkg.build_package(with_tree, package, player,
                                 channel="candidate" if candidate else "stable",
                                 status="draft" if candidate else "stable")
    for item in with_tree.iterdir():
        item.unlink()
    with_tree.rmdir()
    # Kit text files always use LF: they are checked with sha256sum/json on Linux.
    (output / "pacotes" / (package.name + ".sha256")).write_bytes(f"{digest}  {package.name}\n".encode())
    manifest = abpkg.read_manifest(package)

    fingerprint = None
    if public_key is not None:
        refuse_private(public_key)
        (output / "chave").mkdir()
        target = output / "chave" / "release-public.pem"
        target.write_bytes(public_key.read_bytes())
        fingerprint = public_key_fingerprint(target)
    if signature is not None:
        refuse_private(signature)
        if public_key is None:
            raise KitError("--signature exige --public-key para verificar a assinatura")
        target = output / "pacotes" / (package.name + ".sig")
        target.write_bytes(signature.read_bytes())
        check = subprocess.run(["openssl", "dgst", "-sha256", "-verify", str(output / "chave/release-public.pem"),
                                "-signature", str(target), str(package)], capture_output=True, text=True)
        if check.returncode != 0:
            raise KitError("assinatura não confere com o pacote gerado deste commit")

    (output / "LEIA-ME.md").write_bytes(committed(commit, "docs/deploy/INSTALACAO_DO_ZERO.md"))
    kit = {
        "kit_format": 1,
        "commit": commit,
        "branch": branch,
        "dirty": bool(status),
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "server_version": server,
        "player_version": player,
        "player_capabilities": capabilities,
        "package": {"file": "pacotes/" + package.name, "sha256": digest,
                    "channel": manifest["channel"], "status": manifest["status"],
                    "min_server_version": manifest["min_server_version"],
                    "architectures": manifest["target"]["architectures"]},
        "signed": signature is not None,
        "source_bundle": source.name,
        "source_tree": tree.name,
    }
    (output / "KIT.json").write_bytes((json.dumps(kit, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))
    files = sorted(p for p in output.rglob("*") if p.is_file() and p.name != "SHA256SUMS")
    (output / "SHA256SUMS").write_bytes(
        "".join(f"{sha256(p)}  {p.relative_to(output).as_posix()}\n" for p in files).encode("utf-8"))
    kit["public_key_fingerprint"] = fingerprint
    return kit


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--candidate", action="store_true", help="pacote candidato (canal pilot/lab)")
    parser.add_argument("--signature", type=Path, help="assinatura .zip.sig produzida fora do repositório")
    parser.add_argument("--public-key", type=Path, help="chave PÚBLICA de releases do ambiente")
    parser.add_argument("--allow-dirty", action="store_true", help="somente testes locais; o kit fica marcado dirty")
    args = parser.parse_args(argv)
    try:
        kit = build(args.output, candidate=args.candidate, signature=args.signature,
                    public_key=args.public_key, allow_dirty=args.allow_dirty)
    except (KitError, abpkg.PackageError, subprocess.CalledProcessError) as exc:
        print(f"ERRO: {exc}", file=sys.stderr)
        return 1
    print(json.dumps({k: kit[k] for k in ("commit", "server_version", "player_version", "signed", "dirty")}))
    print("SHA-256 do pacote:", kit["package"]["sha256"])
    if kit["public_key_fingerprint"]:
        print("Fingerprint da chave pública (transmitir FORA do kit):", kit["public_key_fingerprint"])
    if not kit["signed"]:
        print("Pacote NÃO assinado: assine fora do repositório e gere o kit novamente com --signature.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
