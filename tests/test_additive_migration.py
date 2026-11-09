import importlib.util
from pathlib import Path
import shutil
import sqlite3

import pytest

spec = importlib.util.spec_from_file_location("additive_ops", Path(__file__).resolve().parents[1] / "deploy/linux/server_ops.py")
ops = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ops)


@pytest.mark.parametrize("change,allowed", [
    ("ALTER TABLE contents ADD COLUMN web_url TEXT", True),
    ("DELETE FROM contents", False),
    ("UPDATE contents SET name='changed'", False),
    ("DROP TABLE contents", False),
])
def test_migration_preserves_previous_data(tmp_path, change, allowed):
    before, after = tmp_path / "before.db", tmp_path / "after.db"
    with sqlite3.connect(before) as conn:
        conn.execute("CREATE TABLE contents(id INTEGER PRIMARY KEY,name TEXT)")
        conn.execute("INSERT INTO contents VALUES(1,'preserved')")
    shutil.copyfile(before, after)
    with sqlite3.connect(after) as conn:
        conn.execute(change)
    if allowed:
        ops.verify_additive_migration(before, after)
    else:
        with pytest.raises(ValueError):
            ops.verify_additive_migration(before, after)
