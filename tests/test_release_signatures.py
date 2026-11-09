import os
from pathlib import Path
import shutil
import subprocess
from types import SimpleNamespace

import pytest
from test_player_release import engine


def test_real_signature_rejects_tampering(tmp_path,monkeypatch):
    executable = shutil.which("openssl")
    if not executable and Path("C:/Program Files/Git/usr/bin/openssl.exe").exists():
        executable = "C:/Program Files/Git/usr/bin/openssl.exe"
    if not executable:
        pytest.skip("OpenSSL unavailable")
    monkeypatch.setenv("PATH",str(Path(executable).parent)+os.pathsep+os.environ.get("PATH",""))
    private,key,signature,package = (tmp_path/name for name in ("private.pem","public.pem","package.sig","package.zip"))
    def run(*args):
        subprocess.run([executable,*map(str,args)],check=True,capture_output=True,timeout=30)
    run("genpkey","-algorithm","RSA","-pkeyopt","rsa_keygen_bits:2048","-out",private)
    run("pkey","-in",private,"-pubout","-out",key)
    package.write_bytes(b"synthetic release archive")
    run("dgst","-sha256","-sign",private,"-out",signature,package)
    # Simulate administrator ownership, without any privileged filesystem operation.
    real_stat = Path.stat
    monkeypatch.setattr(Path,"stat",lambda p,*a,**kw: SimpleNamespace(st_uid=0,st_mode=0o100644) if p==key
                        else SimpleNamespace(st_uid=0,st_mode=0o40700) if p==key.parent else real_stat(p,*a,**kw))
    engine.verify_release_signature(package,signature,key)
    package.write_bytes(b"tampered")
    with pytest.raises(subprocess.CalledProcessError):
        engine.verify_release_signature(package,signature,key)
