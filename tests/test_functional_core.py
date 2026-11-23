"""Core editorial flows on an isolated database: media upload/validation, playlist
draft editing, publication, schedules and content archive/restore.

Synthetic data only (``ds`` fixture). No ffprobe dependency: metadata probing is
best-effort and real codec validation is part of the Debian homologation.
"""
import struct
import urllib.parse
import zlib

from fastapi.testclient import TestClient

from test_security_hardening import ds, login, csrf  # noqa: F401  (fixture re-export)


def admin(ds):
    client = TestClient(ds.app)
    assert login(client, ds, "admin", "synthetic-admin-password").status_code == 303
    return client


def png_bytes(width=2, height=2):
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xffffffff)
    raw = b"".join(b"\x00" + b"\xff\x00\x00" * width for _ in range(height))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


MP4 = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom" + b"\x00" * 64


def upload(client, ds, filename, data, mime, name=""):
    return client.post("/admin/upload", data={"name": name}, files={"file": (filename, data, mime)},
                       headers=csrf(client, ds), follow_redirects=False)


def rows(ds, sql, *args):
    conn = ds.get_db()
    try:
        return [dict(r) for r in conn.execute(sql, args)]
    finally:
        conn.close()


# ------------------------------------------------------------------ upload

def fake_probe(path, content_type):
    return {"size_bytes": path.stat().st_size, "width": 1920, "height": 1080,
            "duration_sec": 5.0 if content_type == "video" else None, "codec": "h264" if content_type == "video" else None,
            "pix_fmt": "yuv420p" if content_type == "video" else None, "bitrate": None,
            "validation_status": "ok", "validation_message": "Arquivo validado."}


def test_video_upload_requires_ffprobe(ds, monkeypatch):
    monkeypatch.setattr(ds.shutil, "which", lambda name, *a, **k: None if name == "ffprobe" else __import__("shutil").which(name))
    client = admin(ds)
    refused = upload(client, ds, "clip.mp4", MP4, "video/mp4", "Clip")
    assert refused.status_code == 400 and "ffprobe" in refused.text
    assert rows(ds, "SELECT count(*) AS n FROM contents WHERE name='Clip'")[0]["n"] == 0


def test_upload_image_and_video(ds, monkeypatch):
    # Codec probing needs ffprobe (Debian: package ffmpeg); simulated here.
    monkeypatch.setattr(ds, "probe_media_metadata", fake_probe)
    client = admin(ds)
    image = upload(client, ds, "banner.png", png_bytes(), "image/png", "Banner")
    assert image.status_code in {200, 303}, image.text
    video = upload(client, ds, "clip.mp4", MP4, "video/mp4", "Clip")
    assert video.status_code in {200, 303}, video.text
    stored = {r["name"]: r for r in rows(ds, "SELECT name, filename, content_type FROM contents WHERE name IN ('Banner','Clip')")}
    assert stored["Banner"]["content_type"] == "image" and stored["Clip"]["content_type"] == "video"
    for row in stored.values():
        assert row["filename"].startswith("uploads/")
        assert (ds.MEDIA_DIR / row["filename"]).is_file(), "arquivo salvo sob a raiz de mídia"
    assert (ds.MEDIA_DIR / stored["Banner"]["filename"]).read_bytes() == png_bytes(), "integridade do arquivo"


def test_upload_rejects_wrong_format_mime_and_signature(ds):
    client = admin(ds)
    before = rows(ds, "SELECT count(*) AS n FROM contents")[0]["n"]
    assert upload(client, ds, "doc.pdf", b"%PDF-1.4", "application/pdf").status_code == 400
    assert upload(client, ds, "banner.png", png_bytes(), "image/jpeg").status_code == 415
    assert upload(client, ds, "fake.png", b"not a png at all", "image/png").status_code in {400, 415}
    assert upload(client, ds, "fake.mp4", b"\x00" * 64, "video/mp4").status_code in {400, 415}
    assert upload(client, ds, "empty.png", b"", "image/png").status_code == 400
    assert rows(ds, "SELECT count(*) AS n FROM contents")[0]["n"] == before, "nenhum registro criado"
    assert not list((ds.UPLOAD_TEMP_DIR).glob("*")), "temporários removidos"


# ------------------------------------------------------------------ playlists

def test_playlist_draft_edit_publish_and_delete(ds):
    client = admin(ds)
    h = csrf(client, ds)
    assert client.post("/admin/playlist", data={"name": "Fluxo"}, headers=h, follow_redirects=False).status_code == 303
    pid = rows(ds, "SELECT id FROM playlists WHERE name='Fluxo'")[0]["id"]
    active = ds._test_ids["active"]
    for duration in (5, 8):
        assert client.post(f"/admin/playlist/{pid}/item", data={"content_id": active, "duration_sec": duration},
                           headers=h, follow_redirects=False).status_code == 303
    items = rows(ds, "SELECT id, position, duration_sec FROM playlist_items WHERE playlist_id=? ORDER BY position", pid)
    assert [i["duration_sec"] for i in items] == [5, 8]
    first, second = items[0]["id"], items[1]["id"]
    # Reorder (API) and duration change.
    reordered = client.post(f"/api/playlist/{pid}/reorder", json={"item_ids": [second, first]}, headers=h)
    assert reordered.status_code == 200, reordered.text
    assert [i["id"] for i in rows(ds, "SELECT id FROM playlist_items WHERE playlist_id=? ORDER BY position", pid)] == [second, first]
    assert client.post(f"/admin/playlist/item/{first}/duration", data={"duration_sec": 30}, headers=h,
                       follow_redirects=False).status_code == 303
    assert rows(ds, "SELECT duration_sec FROM playlist_items WHERE id=?", first)[0]["duration_sec"] == 30
    # Draft is not delivered until published.
    assert rows(ds, "SELECT count(*) AS n FROM playlist_publications WHERE playlist_id=?", pid)[0]["n"] == 0
    assert client.post(f"/admin/playlist/{pid}/publish", headers=h, follow_redirects=False).status_code == 303
    publication = rows(ds, "SELECT version FROM playlist_publications WHERE playlist_id=?", pid)[0]
    assert publication["version"] == 1
    # Editing the draft after publishing does not change the published snapshot.
    assert client.post(f"/admin/playlist/item/{second}/delete", headers=h, follow_redirects=False).status_code == 303
    assert rows(ds, "SELECT count(*) AS n FROM playlist_items WHERE playlist_id=?", pid)[0]["n"] == 1
    snapshot = rows(ds, "SELECT snapshot_json FROM playlist_publications WHERE playlist_id=?", pid)[0]["snapshot_json"]
    assert snapshot.count('"content_id"') == 2
    # Delete an unassigned playlist.
    assert client.post(f"/admin/playlist/{pid}/delete", headers=h, follow_redirects=False).status_code == 303
    assert rows(ds, "SELECT count(*) AS n FROM playlists WHERE id=?", pid)[0]["n"] == 0


# ------------------------------------------------------------------ schedules

def test_schedule_create_conflict_toggle_delete(ds):
    client = admin(ds)
    h = csrf(client, ds)
    pid = rows(ds, "SELECT id FROM playlists WHERE name='published'")[0]["id"]
    form = {"tv_id": "TV-A", "playlist_id": pid, "day_of_week": 3, "start_time": "08:00", "end_time": "10:00"}
    assert client.post("/admin/schedule", data=form, headers=h, follow_redirects=False).status_code == 303
    created = rows(ds, "SELECT id, enabled FROM schedules WHERE tv_id='TV-A' AND day_of_week=3")
    assert len(created) == 1 and created[0]["enabled"] == 1
    overlap = client.post("/admin/schedule", data={**form, "start_time": "09:00", "end_time": "11:00"}, headers=h,
                          follow_redirects=False)
    assert overlap.status_code == 303 and "Conflito" in urllib.parse.unquote_plus(overlap.headers["location"])
    assert len(rows(ds, "SELECT id FROM schedules WHERE tv_id='TV-A' AND day_of_week=3")) == 1, "sobreposição recusada"
    bad = client.post("/admin/schedule", data={**form, "day_of_week": 9}, headers=h, follow_redirects=False)
    assert bad.status_code == 400
    sid = created[0]["id"]
    assert client.post(f"/admin/schedule/{sid}/toggle", headers=h, follow_redirects=False).status_code == 303
    assert rows(ds, "SELECT enabled FROM schedules WHERE id=?", sid)[0]["enabled"] == 0
    assert client.post(f"/admin/schedule/{sid}/delete", headers=h, follow_redirects=False).status_code == 303
    assert rows(ds, "SELECT count(*) AS n FROM schedules WHERE id=?", sid)[0]["n"] == 0


# ------------------------------------------------------------------ archive / restore

def test_content_archive_and_restore(ds):
    client = admin(ds)
    h = csrf(client, ds)
    assert upload(client, ds, "solto.png", png_bytes(), "image/png", "Solto").status_code in {200, 303}
    cid = rows(ds, "SELECT id FROM contents WHERE name='Solto'")[0]["id"]
    assert client.post("/admin/content/delete", data={"content_id": cid}, headers=h, follow_redirects=False).status_code == 303
    archived = rows(ds, "SELECT archived_at, filename FROM contents WHERE id=?", cid)[0]
    assert archived["archived_at"] is not None
    assert (ds.MEDIA_DIR / archived["filename"]).is_file(), "arquivamento preserva o arquivo físico"
    assert client.post(f"/admin/content/{cid}/restore", headers=h, follow_redirects=False).status_code == 303
    assert rows(ds, "SELECT archived_at FROM contents WHERE id=?", cid)[0]["archived_at"] is None


TV_A = {"Authorization": "Bearer token-a"}
TV_B = {"Authorization": "Bearer token-b"}
ACTIVE_URL = "/media/uploads/active.png"


def delivered_urls(device, tv="TV-A", headers=TV_A):
    response = device.get(f"/api/player/{tv}", headers=headers)
    assert response.status_code == 200, response.text
    return [i["content"].get("url") for i in response.json()["playlist"]]


def test_r08_archived_content_stays_until_next_publication(ds):
    """R08 (decision 18/11/2026): the publication is the stable reference of what
    was approved. Archiving does not remove content from a published playlist;
    the next publication of that playlist does."""
    client = admin(ds)
    h = csrf(client, ds)
    active = ds._test_ids["active"]           # in the fixture's published playlist (TV-A)
    device = TestClient(ds.app)
    assert ACTIVE_URL in delivered_urls(device)
    response = client.post("/admin/content/delete", data={"content_id": active}, headers=h, follow_redirects=False)
    assert response.status_code == 303
    assert "até a próxima publicação" in urllib.parse.unquote_plus(response.headers["location"])
    row = rows(ds, "SELECT archived_at, filename FROM contents WHERE id=?", active)[0]
    assert row["archived_at"] is not None and (ds.MEDIA_DIR / row["filename"]).is_file()
    # Still delivered, cached and downloadable by the TV that has the publication.
    assert ACTIVE_URL in delivered_urls(device)
    assert ACTIVE_URL in str(device.get("/api/player/TV-A/cache-manifest", headers=TV_A).json())
    assert device.get(ACTIVE_URL, headers=TV_A).status_code == 200
    # Not served to a TV whose publications do not contain it.
    assert device.get(ACTIVE_URL, headers=TV_B).status_code in {403, 404}
    # A new publication follows the draft without archived content: it leaves the TV.
    pid = rows(ds, "SELECT id FROM playlists WHERE name='published'")[0]["id"]
    assert upload(client, ds, "nova.png", png_bytes(3, 3), "image/png", "Nova").status_code in {200, 303}
    new_id = rows(ds, "SELECT id FROM contents WHERE name='Nova'")[0]["id"]
    assert client.post(f"/admin/playlist/{pid}/item", data={"content_id": new_id, "duration_sec": 7}, headers=h,
                       follow_redirects=False).status_code == 303
    assert client.post(f"/admin/playlist/{pid}/publish", headers=h, follow_redirects=False).status_code == 303
    urls = delivered_urls(device)
    assert ACTIVE_URL not in urls and len(urls) == 1, "nova publicação remove o conteúdo arquivado"
    assert device.get(ACTIVE_URL, headers=TV_A).status_code == 404, "fora de publicação atual: mídia indisponível"


def test_r08_archived_content_outside_current_publication_is_not_served(ds):
    client = admin(ds)
    h = csrf(client, ds)
    assert upload(client, ds, "fora.png", png_bytes(), "image/png", "Fora").status_code in {200, 303}
    row = rows(ds, "SELECT id, filename FROM contents WHERE name='Fora'")[0]
    assert client.post("/admin/content/delete", data={"content_id": row["id"]}, headers=h,
                       follow_redirects=False).status_code == 303
    assert client.get("/media/" + row["filename"]).status_code == 404, "arquivado e sem publicação atual"
    assert TestClient(ds.app).get("/media/" + row["filename"], headers=TV_A).status_code == 404


def test_r08_archived_content_not_served_by_legacy_public_media(ds, monkeypatch):
    monkeypatch.setenv("DS_ALLOW_LEGACY_PUBLIC_MEDIA", "1")
    client = admin(ds)
    h = csrf(client, ds)
    active = ds._test_ids["active"]
    assert client.post("/admin/content/delete", data={"content_id": active}, headers=h, follow_redirects=False).status_code == 303
    assert TestClient(ds.app).get(ACTIVE_URL).status_code in {403, 404}, "sem credencial, arquivado nunca é público"
