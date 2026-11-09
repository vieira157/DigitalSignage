"""Build a catalog-only candidate package; never publishes or installs it."""
import argparse
from pathlib import Path
import sys
import json
import shutil
import tempfile
import subprocess

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "player"))
from player_release import build, compatible, manifest

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--server-version", required=True)
    parser.add_argument("--target-os", default="linux")
    parser.add_argument("--architecture", default="aarch64")
    parser.add_argument("--python-version", default="3.10")
    parser.add_argument("--signing-key", type=Path, help="Offline private key; never included in package")
    args = parser.parse_args()
    if (ROOT / "bootstrap/install_player.sh").read_bytes() != (ROOT / "player/install_player.sh").read_bytes():
        raise SystemExit("Bootstrap and packaged installer differ; synchronize before release")
    metadata, _, _ = manifest(ROOT / "player", verify=False)
    compatible(metadata, args.server_version, args.target_os, args.architecture,
               tuple(map(int, args.python_version.split("."))))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="build-", dir=args.output.parent) as temporary:
        if not Path(temporary).resolve().is_relative_to(args.output.parent.resolve()):
            raise ValueError("Build staging escaped the artifact directory")
        source = Path(temporary) / "player"
        source.mkdir()
        _, cat, names = manifest(ROOT / "player", verify=False)
        for name in names:
            target = source / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / "player" / name, target)
        metadata["target"]["architectures"] = [args.architecture]
        (source / "manifest.json").write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")
        print(build(source, args.output))
    if args.signing_key:
        subprocess.run(["openssl", "dgst", "-sha256", "-sign", str(args.signing_key),
                        "-out", str(args.output) + ".sig", str(args.output)], check=True)
