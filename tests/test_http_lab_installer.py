"""Execute the real Bash bootstrap with fake network/accounts/services and real RSA.

No installation/network occurs. POSIX trust ownership is checked separately because
the Windows host cannot provide a root-owned /etc directory.
"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import zipfile

import pytest

ROOT=Path(__file__).resolve().parents[1]


def posix(path):
    value=Path(path).resolve().as_posix()
    return "/"+value[0].lower()+value[2:] if os.name=="nt" else value


@pytest.fixture
def shell_lab(tmp_path):
    bash=Path("C:/Program Files/Git/bin/bash.exe") if os.name=="nt" else Path("/bin/bash")
    openssl=shutil.which("openssl") or ("C:/Program Files/Git/usr/bin/openssl.exe" if os.name=="nt" else None)
    if not bash.exists() or not openssl:
        pytest.skip("Bash/OpenSSL unavailable")
    private=tmp_path/"private.pem"
    public=tmp_path/"public.pem"
    def crypto(*args):
        subprocess.run([openssl,*map(str,args)],check=True,capture_output=True,timeout=30)
    crypto("genpkey","-algorithm","RSA","-pkeyopt","rsa_keygen_bits:2048","-out",private)
    crypto("pkey","-in",private,"-pubout","-out",public)
    package=tmp_path/"release.zip"
    with zipfile.ZipFile(package,"w") as archive:
        archive.writestr("player_release.py","# Synthetic deployment engine; intercepted, never executed\n")
        archive.writestr("player_files.json",'{}')
    crypto("dgst","-sha256","-sign",private,"-out",tmp_path/"release.zip.sig",package)
    commands=tmp_path/"bin"
    commands.mkdir()
    shim=tmp_path/"shim.py"
    shim.write_text(r'''
import hashlib,json,os,shutil,sys
from pathlib import Path
sys.stdout.reconfigure(newline='\n')
sys.stderr.reconfigure(newline='\n')
root=Path(os.environ['FIXTURE_ROOT'])
kind,args=sys.argv[1],sys.argv[2:]
with (root/'argv.jsonl').open('a') as log: log.write(json.dumps([kind,*args])+'\n')
mode=os.environ.get('FIXTURE_MODE','ok')
if kind=='getent':
    print('lab:x:1000:1000::'+os.environ['FIXTURE_HOME_POSIX']+':/bin/bash')
elif kind=='id':
    print('0' if '-u' in args else 'lab')
elif kind=='curl':
    url=next(a for a in args if a.startswith(('http://','https://')))
    destination=Path(args[args.index('-o')+1]) if '-o' in args else None
    if url.endswith('/installation'):
        payload=json.loads(Path(args[args.index('--data-binary')+1][1:]).read_text())
        (root/'installation-status.json').write_text(json.dumps(payload))
    elif url.endswith('/health'):
        destination.write_text(json.dumps({'status':'ok','app_version':'2.4.0-rc.3','lab_http_enabled':mode!='server-disabled'}))
    elif url.endswith('/provision'):
        request=json.loads(Path(args[args.index('--data-binary')+1][1:]).read_text())
        assert request['code']=='synthetic-code' and request['lab_http'] is True
        (root/'provision-seen').touch()
        sha=hashlib.sha256((root/'release.zip').read_bytes()).hexdigest()
        if mode=='hash': sha='0'*64
        destination.write_text(json.dumps({'device_token':'synthetic-token','release':{'version':'3.3.0-rc.3','sha256':sha,'url':'/release.zip'}}))
        print('200',end='')
    else:
        assert '-H' in args and args[args.index('-H')+1].startswith('@')
        if url.endswith('.sig') and mode=='missing-signature': sys.exit(22)
        if url.endswith('.sig') and mode=='signature': destination.write_bytes(b'tampered')
        else: shutil.copyfile(root/('release.zip.sig' if url.endswith('.sig') else 'release.zip'),destination)
elif kind=='python3':
    if args[0]=='-':
        code=sys.stdin.read()
        if 'SYS_PREFLIGHT' in code:
            if mode in {'systemd','gui'}: raise SystemExit('SYS_MANAGER' if mode=='systemd' else 'GUI_UNAVAILABLE')
            (root/'preflight-seen').touch()
        elif 'Trust key/path must' in code:
            assert Path(args[1]).is_file()
            (root/'trust-preflight').touch()  # root ownership simulated on Windows
        else:
            sys.argv=args
            exec(compile(code,'bootstrap-inline','exec'),{'__name__':'__main__'})
    else:
        assert args[1]=='deploy' and '--signature' in args
        config=Path(args[args.index('--env-file')+1]).read_text()
        assert 'DS_DEVICE_TOKEN=synthetic-token' in config and 'DS_ENVIRONMENT=lab' in config and 'DS_LAB_ALLOW_HTTP=1' in config
        (root/'deploy-seen').touch()  # never run the downloaded engine/systemd
''',encoding="utf-8")
    for name in ("getent","id","curl","python3"):
        wrapper=commands/name
        wrapper.write_text(f'#!/bin/sh\nexec "{posix(sys.executable)}" "{posix(shim)}" {name} "$@"\n',newline="\n")
        wrapper.chmod(0o755)
    script=tmp_path/"bootstrap.sh"
    functions="\n".join(f'{name}() {{ "{posix(sys.executable)}" "{posix(shim)}" {name} "$@"; }}' for name in ("getent","id","curl","python3"))
    script.write_text((ROOT/"bootstrap/install_player.sh").read_text(encoding="utf-8").replace(
        'TRUST_KEY="/etc/digital-signage/player-release-public.pem"',f'TRUST_KEY="{posix(public)}"').replace(
        'set -Eeuo pipefail','set -Eeuo pipefail\n'+functions,1),encoding="utf-8",newline="\n")
    env=dict(os.environ,DS_ENVIRONMENT="lab",FIXTURE_ROOT=str(tmp_path),FIXTURE_HOME_POSIX=posix(tmp_path/"home"))
    env["PATH"]=posix(commands)+":"+posix(Path(openssl).parent)+":/usr/bin:/bin"
    def run(mode="ok",environment="lab",flag=True):
        return subprocess.run([str(bash),posix(script),"--server","http://lab.invalid:18082","--tv-id","LAB","--player-user","lab",*(["--lab-http"] if flag else [])],
            env=dict(env,DS_ENVIRONMENT=environment,FIXTURE_MODE=mode),input=b"synthetic-code\n",capture_output=True,timeout=40)
    return tmp_path,run


@pytest.mark.parametrize("mode,environment,flag,success", [
    ("ok","lab",True,True), ("systemd","lab",True,False), ("gui","lab",True,False), ("server-disabled","lab",True,False),
    ("ok","production",True,False), ("ok","lab",False,False),
    ("hash","lab",True,False), ("signature","lab",True,False), ("missing-signature","lab",True,False),
])
def test_real_bootstrap_http_gate_and_signature_before_engine(shell_lab,mode,environment,flag,success):
    root,run=shell_lab
    result=run(mode,environment,flag)
    assert (result.returncode==0) == success, (result.stdout+result.stderr).decode(errors="replace")
    assert (root/"deploy-seen").exists() == success
    if mode in {"server-disabled","systemd","gui"} or environment!="lab" or not flag:
        assert not (root/"provision-seen").exists()
    else:
        assert (root/"provision-seen").exists() and (root/"trust-preflight").exists()
    if success: assert json.loads((root/"installation-status.json").read_text())["state"]=="installed"
    arguments=(root/"argv.jsonl").read_text() if (root/"argv.jsonl").exists() else ""
    if mode in {"signature","missing-signature"}:
        assert "/release.zip.sig" in arguments
    if mode=="hash":
        assert b"SHA-256" in result.stderr
    assert "synthetic-code" not in arguments and "synthetic-token" not in arguments
    assert b"synthetic-code" not in result.stdout+result.stderr and b"synthetic-token" not in result.stdout+result.stderr


@pytest.mark.parametrize("uid,mode,symlink", [(1000,0o100644,False),(0,0o100666,False),(0,0o100644,True)])
def test_inline_trust_policy_rejects_unprotected_key(monkeypatch,uid,mode,symlink):
    from types import SimpleNamespace
    source=(ROOT/"bootstrap/install_player.sh").read_text(encoding="utf-8").split("<<'PYTRUST'\n",1)[1].split("\nPYTRUST",1)[0]
    monkeypatch.setattr(sys,"argv",["-","/synthetic/key.pem"])
    monkeypatch.setattr(Path,"lstat",lambda self:SimpleNamespace(st_uid=uid,st_mode=mode))
    monkeypatch.setattr(Path,"is_symlink",lambda self:symlink)
    with pytest.raises(SystemExit):
        exec(source,{"__name__":"__main__"})
