"""Build a catalog-only candidate package; never publishes or installs it."""
import argparse
from pathlib import Path
import sys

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
    args = parser.parse_args()
    if (ROOT / "bootstrap/install_player.sh").read_bytes() != (ROOT / "player/install_player.sh").read_bytes():
        raise SystemExit("Bootstrap and packaged installer differ; synchronize before release")
    metadata, _, _ = manifest(ROOT / "player", verify=False)
    compatible(metadata, args.server_version, args.target_os, args.architecture,
               tuple(map(int, args.python_version.split("."))))
    print(build(ROOT / "player", args.output))
