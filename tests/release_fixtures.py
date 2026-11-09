"""Real RSA signatures for server tests; no operational keys."""
import os
from pathlib import Path
import subprocess
from player.player_release import build


def sign_bytes(data):
    import tempfile
    with tempfile.TemporaryDirectory() as directory:
        source=Path(directory)/"payload.zip"
        signature=Path(directory)/"payload.sig"
        source.write_bytes(data)
        subprocess.run(["openssl","dgst","-sha256","-sign",os.environ["DS_TEST_PRIVATE_KEY"],"-out",str(signature),str(source)],check=True,capture_output=True)
        return signature.read_bytes()


def seed_release(ds):
    import json
    root=Path(__file__).resolve().parents[1]/"player"
    version=json.loads((root/"manifest.json").read_text(encoding="utf-8"))["version"]
    package=ds.RELEASE_DIR/"seed.zip"
    sha=build(root,package)
    Path(str(package)+".sig").write_bytes(sign_bytes(package.read_bytes()))
    with ds.get_db() as conn:
        identity=conn.execute("INSERT INTO player_releases(version,channel,filename,sha256,size_bytes,status,created_at) VALUES(?,'lab','seed.zip',?,?,'stable',1)",(version,sha,package.stat().st_size)).lastrowid
        conn.execute("UPDATE tv_monitor_settings SET recommended_player_version=?",(version,))
    return identity
