"""Export reviewed source paths only; never include operational DB, secrets or media."""
import argparse
import ast
import hashlib
import json
from pathlib import Path
import zipfile

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output",type=Path,required=True)
    parser.add_argument("--artifacts",type=Path,help="Explicit lab artifacts directory; never private signing keys")
    args = parser.parse_args()
    paths = {ROOT / name for name in ("app.py","stability_monitor.py","requirements.txt","requirements-dev.txt","requirements-constraints.txt","README.md","bootstrap/install_player.sh")}
    for directory in ("templates","static","deploy","scripts","tests","docs"):
        paths.update(p for p in (ROOT / directory).rglob("*") if p.is_file() and not p.is_symlink()
                     and "__pycache__" not in p.parts and p.suffix not in {".pyc",".log",".sqlite",".db",".zip",".pem",".env"})
    catalog = json.loads((ROOT / "player/player_files.json").read_text())
    paths.update(ROOT / "player" / e["path"] for e in catalog["files"])
    sources = {p.relative_to(ROOT).as_posix():p for p in sorted(paths)}
    if args.artifacts:
        for path in args.artifacts.iterdir():
            if not path.is_file() or path.is_symlink() or path.suffix not in {".zip",".sha256",".sig",".md",".json",".xml",".pem"}:
                raise ValueError("Unexpected laboratory artifact")
            if "private" in path.name.lower() or (path.suffix == ".pem" and path.name != "LAB-ONLY-public.pem"):
                raise ValueError("Private/unexpected key must never be distributed")
            sources["lab-artifacts/" + path.name] = path
    inventory = {name:hashlib.sha256(path.read_bytes()).hexdigest() for name,path in sources.items()}
    args.output.parent.mkdir(parents=True,exist_ok=True)
    with zipfile.ZipFile(args.output,"x",zipfile.ZIP_DEFLATED) as archive:
        for name in inventory:
            archive.write(sources[name],name)
        player_version = json.loads((ROOT / "player/manifest.json").read_text(encoding="utf-8"))["version"]
        tree = ast.parse((ROOT / "app.py").read_text(encoding="utf-8"))
        server_version = next(ast.literal_eval(n.value) for n in tree.body if isinstance(n, ast.Assign)
                              and any(isinstance(t, ast.Name) and t.id == "APP_VERSION" for t in n.targets))
        archive.writestr("candidate-source-manifest.json",json.dumps({"server_version":server_version,"player_version":player_version,
            "status":"candidate","production_approved":False,"files":inventory},indent=2))
    checksum = hashlib.sha256(args.output.read_bytes()).hexdigest()
    Path(str(args.output)+".sha256").write_text(checksum+"  "+args.output.name+"\n")
    print(checksum)


if __name__ == "__main__":
    main()
