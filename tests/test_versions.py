"""Version consistency for the homologation candidate (decision 18/11/2026).

Player 3.4.0 / server 2.5.0, final production release (26/11/2026),
same code as the homologated 3.4.0-ab.6 (ab.5: Raspberry Pi fixes of
24/11/2026, browser restart loop and black gap between items; ab.6: black gap
before a web page, 25/11/2026). Checks code, build output and health
reports agree, that the candidate declares web_direct, and that the planned
sequence ab.2 -> ab.3 (rollback) -> ab.4 -> ab.5 -> ab.6 (real updates) -> 3.4.0
is consistent with the A/B downgrade policy (the final orders above every candidate).
"""
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from player.ab import engine as ab
from player.ab import package as abpkg
import ab_support as sup
from test_security_hardening import ds  # noqa: F401  (fixture re-export)

ROOT = Path(__file__).resolve().parents[1]
PLAYER = "3.4.0"
SERVER = "2.5.0"
USED_PLAYER_NUMBERS = ("3.4.0-ab.1", "3.4.0-ab.2", "3.4.0-ab.3", "3.4.0-ab.4", "3.4.0-ab.5", "3.4.0-ab.6")   # pilot packages already signed


def test_runtime_and_support_declare_candidate_version():
    assert abpkg._declared_player_version(sup.RUNTIME_SRC / "local_player.py") == PLAYER
    assert sup.RUNTIME_VERSION == PLAYER
    assert PLAYER not in USED_PLAYER_NUMBERS


def test_build_manifest_matches_runtime(tmp_path):
    package, digest = sup.build(tmp_path, PLAYER)
    manifest = abpkg.safe_extract(package, tmp_path / "out", PLAYER)
    assert manifest["version"] == PLAYER and manifest["capabilities"] == ["web_direct"]
    assert manifest["package_format"] == "ab-1" and manifest["entrypoint"] == "local_player.py"
    assert set(manifest["target"]["architectures"]) == {"aarch64", "armv7l", "x86_64"}
    assert ab.version_key(SERVER) >= ab.version_key(manifest["min_server_version"])
    with pytest.raises(abpkg.PackageError, match="PKG_VERSION"):
        abpkg.build_package(sup.release_source(tmp_path / "other", PLAYER), tmp_path / "x.zip", "3.4.0-ab.7")


def test_server_reports_candidate_version(ds):
    assert ds.APP_VERSION == SERVER
    health = TestClient(ds.app).get("/health").json()
    assert health["app_version"] == SERVER


def test_homologation_sequence_respects_downgrade_policy():
    key = ab.version_key
    assert key("3.4.0-ab.2") < key("3.4.0-ab.3") < key("3.4.0-ab.4") < key("3.4.0-ab.5") < key("3.4.0-ab.6") < key(PLAYER)
    # min_version rises to the committed release; anything below is refused.
    assert key("3.4.0-ab.6") < key(PLAYER), "a versão final de produção ordena acima de todas as candidatas"
    # The production channel accepts only a final version (no pre-release suffix).
    assert "-" not in PLAYER and "-" not in SERVER
