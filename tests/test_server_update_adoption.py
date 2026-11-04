"""Administrative branch transition and isolated preparation; no real services."""
import json
import os
from pathlib import Path
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

import pytest

from test_recovery_operations import lab, OLD, NEW, original_files


def output_override(lab, monkeypatch, *, branch="release", remote="https://example.invalid/repo.git", tip=NEW, dirty=""):
    original = lab.ops.output
    def output(*args):
        if "branch" in args:
            return branch
        if "get-url" in args:
            return remote
        if "FETCH_HEAD" in args:
            return tip
        if "status" in args:
            return dirty
        return original(*args)
    monkeypatch.setattr(lab.ops, "output", output)


@pytest.mark.parametrize("different,allow,success", [(False, False, True), (True, False, False), (True, True, True)])
def test_branch_switch_requires_explicit_authorization(lab, monkeypatch, different, allow, success):
    output_override(lab, monkeypatch, branch="old-branch" if different else "release")
    before = original_files(lab)
    if success:
        lab.ops.update(NEW, "release", allow)
        assert (lab.ops.APP / "identity").read_text() == "new"
        fetch = next(e for e in lab.events if "fetch" in e)
        assert fetch[-1] == "refs/heads/release"
        assert any("checkout" in e and "--detach" in e for e in lab.events)
        assert not any(any(x in e for x in ("pull", "reset", "clean")) for e in lab.events)
    else:
        with pytest.raises(ValueError, match="Branch atual"):
            lab.ops.update(NEW, "release", allow)
        assert original_files(lab) == before and not lab.snapshots


@pytest.mark.parametrize("bad", ["short-sha", "not-tip", "non-https", "dirty", "branch-refspec"])
def test_update_guards_survive_branch_authorization(lab, monkeypatch, bad):
    output_override(lab, monkeypatch, branch="old-branch", tip=OLD if bad == "not-tip" else NEW,
                    remote="git@example.invalid:repo.git" if bad == "non-https" else "https://example.invalid/repo.git",
                    dirty="?? untracked" if bad == "dirty" else "")
    before = original_files(lab)
    with pytest.raises(ValueError):
        lab.ops.update("abcd" if bad == "short-sha" else NEW,
                       "release:other" if bad == "branch-refspec" else "release", True)
    assert original_files(lab) == before


def test_nonexistent_remote_branch_aborts_before_swap(lab, monkeypatch):
    original = lab.ops.run
    def run(*args, **kwargs):
        if "fetch" in args:
            raise subprocess.CalledProcessError(1, ["synthetic missing branch"])
        return original(*args, **kwargs)
    monkeypatch.setattr(lab.ops, "run", run)
    before = original_files(lab)
    with pytest.raises(subprocess.CalledProcessError):
        lab.ops.update(NEW, "missing", True)
    assert original_files(lab) == before and lab.running


def test_transition_recorded_in_operational_journal(lab, monkeypatch, capsys):
    output_override(lab, monkeypatch, branch="redesign-workspace-v4")
    lab.ops.update(NEW, "feat/dashboard-sap-web", True)
    event = next(e for e in lab.events if e[0] == "logger")
    assert event[1:4] == ("--tag", "digital-signage-operations", "--")
    assert "previous_branch=redesign-workspace-v4" in event[-1]
    assert "requested_branch=feat/dashboard-sap-web" in event[-1]
    assert NEW in event[-1] and OLD in event[-1]
    assert "allow_branch_switch=True" in event[-1]
    assert lab.ops.ENV.read_text() not in capsys.readouterr().out


def test_branch_switch_failure_restores_code_and_venv(lab, monkeypatch):
    output_override(lab, monkeypatch, branch="old-branch")
    before = original_files(lab)
    lab.fault = "health"
    with pytest.raises(RuntimeError):
        lab.ops.update(NEW, "release", True)
    assert original_files(lab) == before and lab.running
    assert (lab.ops.VENV / "runtime.txt").read_text() == "old venv"


def test_all_mutable_paths_and_inherited_values_are_isolated(lab, monkeypatch):
    monkeypatch.setenv("DS_UPLOAD_TEMP_DIR", "/var/lib/digital-signage/upload-tmp")
    monkeypatch.setenv("DS_RETENTION_LOCK", "/run/digital-signage/retention.lock")
    monkeypatch.setenv("DS_UNKNOWN_SECRET", "synthetic-secret-never-copy")
    with lab.ops.isolated_test_environment(lab.root) as (root, env):
        for key in ("DS_DB_FILE", "DS_MEDIA_DIR", "DS_RELEASE_DIR", "DS_UPLOAD_TEMP_DIR", "DS_INITIAL_CREDENTIALS_FILE",
                    "DS_RETENTION_LOCK", "HOME", "TMPDIR", "XDG_CACHE_HOME", "XDG_CONFIG_HOME", "XDG_STATE_HOME", "XDG_DATA_HOME", "XDG_RUNTIME_DIR"):
            assert Path(env[key]).is_relative_to(root), key
        assert "DS_UNKNOWN_SECRET" not in env
        assert Path(env["DS_UPLOAD_TEMP_DIR"]).is_dir()
        if os.name == "posix":
            assert root.stat().st_mode & 0o777 == 0o700
    assert not root.exists()


def test_failed_preparation_preserves_private_evidence_without_printing_secrets(lab, capsys):
    with pytest.raises(RuntimeError):
        with lab.ops.isolated_test_environment(lab.root) as (root, env):
            raise RuntimeError(env["DS_INITIAL_ADMIN_PASSWORD"])
    assert root.is_dir()
    data = json.loads((root / "failure.json").read_text())
    assert data == {"status": "failed", "error_type": "RuntimeError"}
    assert env["DS_INITIAL_ADMIN_PASSWORD"] not in capsys.readouterr().out
    assert env["DS_INITIAL_ADMIN_PASSWORD"] not in (root / "failure.json").read_text()


def test_parallel_test_environments_have_distinct_identifiers(lab):
    from threading import Barrier
    barrier = Barrier(2)
    def prepare(_):
        with lab.ops.isolated_test_environment(lab.root) as (root, env):
            barrier.wait(timeout=10)
            assert root.exists()
            return root, env["DS_UPLOAD_TEMP_DIR"]
    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = list(pool.map(prepare, range(2)))
    assert first[0] != second[0] and first[1] != second[1]
    assert not first[0].exists() and not second[0].exists()


@pytest.mark.parametrize("fails", [False, True])
def test_update_executor_wires_private_paths_and_preserves_failure_log(lab, monkeypatch, capsys, fails):
    original = lab.ops.run
    observed = {}
    private_environment = lab.ops.isolated_test_environment
    monkeypatch.setattr(lab.ops, "isolated_test_environment", lambda: private_environment(lab.root))
    def run(*args, **kwargs):
        if "pytest" in args:
            env = kwargs["env"]
            root = Path(env["DS_DB_FILE"]).parent
            observed.update(root=root, password=env["DS_INITIAL_ADMIN_PASSWORD"])
            assert Path(env["DS_UPLOAD_TEMP_DIR"]).is_relative_to(root)
            assert Path(args[args.index("--basetemp") + 1]).is_relative_to(root)
            Path(env["DS_UPLOAD_TEMP_DIR"], "synthetic.part").write_bytes(b"test upload")
            kwargs["stdout"].write("synthetic pytest diagnostic\n")
            if fails:
                raise subprocess.CalledProcessError(1, ["synthetic-pytest"])
        return original(*args, **kwargs)
    monkeypatch.setattr(lab.ops, "run", run)
    if fails:
        with pytest.raises(subprocess.CalledProcessError):
            lab.ops.update(NEW, "release")
        assert (observed["root"] / "failure.json").is_file()
        assert (observed["root"] / "pytest.log").read_text() == "synthetic pytest diagnostic\n"
    else:
        lab.ops.update(NEW, "release")
        assert not observed["root"].exists()
    assert observed["password"] not in capsys.readouterr().out


def test_preparatory_upload_runs_inside_private_root(lab):
    # Controlled subprocess exercises the existing real upload test. No app import
    # occurs in this process and the operational upload directory is never used.
    with lab.ops.isolated_test_environment(lab.root) as (root, env):
        guard = """import os,sys; from pathlib import Path
root=Path(sys.argv.pop(1)).resolve()
def audit(event,args):
    if event == 'open' and isinstance(args[0], (str,bytes,os.PathLike)):
        if args[2] & (os.O_WRONLY|os.O_RDWR|os.O_CREAT|os.O_TRUNC):
            path=Path(os.fsdecode(args[0])).resolve()
            if path != Path(os.devnull).resolve() and not path.is_relative_to(root):
                raise PermissionError('Test write escaped private root')
    if event == 'sqlite3.connect' and str(args[0]) != ':memory:':
        if not Path(args[0]).resolve().is_relative_to(root):
            raise PermissionError('Test database escaped private root')
sys.addaudithook(audit)
import pytest
raise SystemExit(pytest.main(sys.argv[1:]))
"""
        result = subprocess.run([sys.executable, "-c", guard, str(root), "-q", "-p", "no:cacheprovider",
                                 "--basetemp", str(root / "pytest"),
                                 "tests/test_permissions.py::test_owned_upload_can_be_renamed_and_foreign_media_cannot"],
                                cwd=Path(__file__).resolve().parents[1], env=env,
                                capture_output=True, text=True, timeout=90)
        assert result.returncode == 0, result.stdout + result.stderr
        assert Path(env["DS_UPLOAD_TEMP_DIR"]).is_relative_to(root)
        assert not list(Path(env["DS_UPLOAD_TEMP_DIR"]).iterdir())
