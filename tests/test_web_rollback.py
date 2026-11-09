import json
import pytest
from test_player_release import engine, lab, installed, package


def test_cached_web_blocks_old_release_before_mutation(lab,tmp_path):
    source, env, layout, services = installed(lab,tmp_path)
    (layout.player / "state.json").write_text(json.dumps({"playlist":[{"content":{"content_type":"web"}}]}))
    _, payload, _, _ = package(source,tmp_path)
    with pytest.raises(ValueError,match="Cached web"):
        engine.deployment(payload,layout,services,tmp_path / "attempt")
    assert not (tmp_path / "attempt").exists()


def test_restore_compatible_state_retains_latest_for_supported_player(lab,tmp_path):
    _,_,layout,_ = lab
    layout.player.mkdir(parents=True)
    state = layout.player / "state.json"
    state.write_text('{"playlist":[{"content":{"content_type":"web"}}]}')
    before = state.read_bytes()
    engine.restore_compatible_state(tmp_path,{"previous_version":"3.3.0-rc.1"},layout)
    assert state.read_bytes() == before
    saved = tmp_path / "state-before.json"
    saved.write_text('{"playlist":[{"content":{"content_type":"image"}}]}')
    engine.restore_compatible_state(tmp_path,{"previous_version":"3.2.1-stable","state_before_sha256":engine.digest(saved)},layout)
    assert state.read_bytes() == saved.read_bytes()
