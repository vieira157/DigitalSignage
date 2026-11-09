import os
from pathlib import Path
import shutil
import subprocess
import pytest


@pytest.fixture(scope="session")
def rsa_test_key(tmp_path_factory):
    directory=tmp_path_factory.mktemp("release-trust")
    executable=shutil.which("openssl") or "C:/Program Files/Git/usr/bin/openssl.exe"
    private,public=directory/"private.pem",directory/"public.pem"
    subprocess.run([executable,"genpkey","-algorithm","RSA","-pkeyopt","rsa_keygen_bits:2048","-out",str(private)],check=True,capture_output=True)
    subprocess.run([executable,"pkey","-in",str(private),"-pubout","-out",str(public)],check=True,capture_output=True)
    return private,public,Path(executable).parent


@pytest.fixture
def trusted_lab(monkeypatch,rsa_test_key):
    private,public,directory=rsa_test_key
    monkeypatch.setenv("PATH",str(directory)+os.pathsep+os.environ.get("PATH",""))
    monkeypatch.setenv("DS_RELEASE_TRUST_KEY",str(public))
    monkeypatch.setenv("DS_TEST_PRIVATE_KEY",str(private))
    monkeypatch.setenv("DS_ENVIRONMENT","lab")
    monkeypatch.setenv("DS_LAB_ALLOW_HTTP","1")
    monkeypatch.setenv("DS_PLAYER_SERVER_BASE","http://192.0.2.20:18082")
    # Signature execution is real; POSIX root ownership is separately tested.
    import player.player_release as engine
    if os.name=="posix":
        from types import SimpleNamespace
        original=Path.stat
        monkeypatch.setattr(Path,"stat",lambda p,*a,**kw: SimpleNamespace(st_uid=0,st_mode=0o100644) if p==public else SimpleNamespace(st_uid=0,st_mode=0o40755) if p==public.parent else original(p,*a,**kw))
