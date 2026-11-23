"""R04: a never-published playlist must not become a publication on restart.

The v1.3 migration (legacy playlists -> published version 1) runs once, only for
a database that predates ``playlist_publications``. Restart = re-importing the
application module against the same isolated database.
"""
import importlib.util
import sqlite3
import time
from pathlib import Path

from test_security_hardening import ds  # noqa: F401  (fixture re-export)


def restart(ds):
    spec = importlib.util.spec_from_file_location("restart_app_%d" % time.monotonic_ns(), Path(ds.__file__))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def new_draft(db, name="Rascunho novo"):
    conn = sqlite3.connect(db)
    content = conn.execute("INSERT INTO contents(name, filename, content_type, created_at) "
                           "VALUES ('img','uploads/active.png','image',?)", (time.time(),)).lastrowid
    pid = conn.execute("INSERT INTO playlists(name, created_at) VALUES (?, ?)", (name, time.time())).lastrowid
    conn.execute("INSERT INTO playlist_items(playlist_id, content_id, position, duration_sec) VALUES (?,?,1,10)",
                 (pid, content))
    conn.commit(); conn.close()
    return pid


def publications(db, pid):
    conn = sqlite3.connect(db)
    try:
        return conn.execute("SELECT count(*) FROM playlist_publications WHERE playlist_id=?", (pid,)).fetchone()[0]
    finally:
        conn.close()


def test_new_draft_is_not_published_by_restart(ds):
    db = ds.DB_FILE
    pid = new_draft(db)
    assert publications(db, pid) == 0
    restart(ds); restart(ds)
    assert publications(db, pid) == 0, "rascunho nunca publicado continua rascunho após reinícios"


def test_upgrade_of_current_database_without_marker_does_not_publish_drafts(ds):
    # Database created by a version before the marker existed: table present, no marker.
    db = ds.DB_FILE
    conn = sqlite3.connect(db)
    conn.execute("DELETE FROM schema_migrations")
    conn.commit(); conn.close()
    pid = new_draft(db)
    restart(ds)
    assert publications(db, pid) == 0
    conn = sqlite3.connect(db)
    assert conn.execute("SELECT count(*) FROM schema_migrations WHERE name='v1.3_legacy_playlist_publications'").fetchone()[0] == 1
    conn.close()


def test_pre_v13_database_is_migrated_once(ds):
    # Database from before the publication model: no playlist_publications table yet.
    db = ds.DB_FILE
    conn = sqlite3.connect(db)
    conn.execute("PRAGMA foreign_keys=OFF")
    conn.execute("DROP TABLE playlist_publication_history")
    conn.execute("DROP TABLE playlist_publications")
    conn.execute("DELETE FROM schema_migrations")
    conn.commit(); conn.close()
    legacy = new_draft(db, "Playlist legada")
    restart(ds)
    assert publications(db, legacy) == 1, "playlist legada recebe a versão 1 para não interromper TVs"
    later = new_draft(db, "Rascunho criado depois")
    restart(ds)
    assert publications(db, later) == 0, "a migração não se repete"
    assert publications(db, legacy) == 1
