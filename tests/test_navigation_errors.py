"""Erros em navegação do painel viram aviso na própria tela; API mantém JSON.
Execução: python -m pytest -q tests/test_navigation_errors.py
"""
import os
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

TEST_DIR = tempfile.TemporaryDirectory(prefix="signage_nav_errors_")
ROOT = Path(TEST_DIR.name)
os.environ.setdefault("DS_DB_FILE", str(ROOT / "test.db"))
os.environ.setdefault("DS_MEDIA_DIR", str(ROOT / "media"))
os.environ.setdefault("DS_RELEASE_DIR", str(ROOT / "releases"))
os.environ.setdefault("DS_INITIAL_ADMIN_PASSWORD", "temporary-test-password")
os.environ.setdefault("DS_INITIAL_CREDENTIALS_FILE", str(ROOT / "first_admin_credentials.txt"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient
import app as ds

BASE = "https://testserver"
HTML = {"Accept": "text/html,application/xhtml+xml,*/*;q=0.8"}


def _user(name, role):
    conn = ds.get_db()
    conn.execute(
        "INSERT OR IGNORE INTO users(username, password_hash, role, is_active, created_at) VALUES(?,?,?,1,?)",
        (name, ds.password_hash("test_password_123"), role, time.time()),
    )
    conn.commit()
    conn.close()


def _login(name, role):
    _user(name, role)
    client = TestClient(ds.app, base_url=BASE)
    client.get("/login")
    res = client.post("/login", follow_redirects=False, data={
        "username": name, "password": "test_password_123",
        "csrf_token": client.cookies.get(ds.LOGIN_CSRF_COOKIE_NAME)})
    assert res.status_code == 303, res.text
    return client


def _csrf(client):
    return ds.csrf_token_for_session(client.cookies.get(ds.SESSION_COOKIE_NAME))


def _toast(res):
    assert res.status_code == 303, res.text
    parts = urlsplit(res.headers["location"])
    query = parse_qs(parts.query)
    return parts.path, query.get("message", [""])[0], query.get("kind", [""])[0], query


def setup_module(_):
    conn = ds.get_db()
    conn.execute("INSERT OR IGNORE INTO tvs(tv_id,name,location) VALUES('TV-NAV','TV Nav','A')")
    conn.commit()
    conn.close()


def test_root_redirects_to_panel_and_login():
    client = TestClient(ds.app, base_url=BASE)
    res = client.get("/", follow_redirects=False)
    assert res.status_code == 303 and res.headers["location"] == "/admin"
    res = client.get("/", follow_redirects=True)
    assert res.status_code == 200 and urlsplit(str(res.url)).path == "/login"


def test_form_error_returns_to_previous_page_with_message():
    client = _login("nav_admin", "admin")
    res = client.post("/players/TV-NAV/delete", follow_redirects=False,
                      headers={**HTML, "Referer": f"{BASE}/players?filtro=a&message=velha&kind=info"},
                      data={"confirm_tv_id": "errado", "csrf_token": _csrf(client)})
    path, message, kind, query = _toast(res)
    assert path == "/players" and kind == "error"
    assert message == "Digite o ID exato da TV para confirmar a exclusão."
    assert query["filtro"] == ["a"] and query["message"] == [message]   # old toast replaced


def test_fetch_and_api_callers_keep_json_detail():
    client = _login("nav_admin", "admin")
    token = _csrf(client)
    res = client.post("/players/TV-NAV/delete", headers={"X-CSRF-Token": token, "Referer": f"{BASE}/players"},
                      data={"confirm_tv_id": "errado"})
    assert res.status_code == 400
    assert res.json() == {"detail": "Digite o ID exato da TV para confirmar a exclusão."}
    res = client.get("/api/player/NAO-EXISTE", headers=HTML)
    assert res.headers["content-type"].startswith("application/json")


def test_missing_form_field_is_shown_as_message():
    client = _login("nav_admin", "admin")
    res = client.post("/players/TV-NAV/delete", follow_redirects=False,
                      headers={**HTML, "Referer": f"{BASE}/players"}, data={"csrf_token": _csrf(client)})
    path, message, kind, _ = _toast(res)
    assert path == "/players" and kind == "error" and "confirm_tv_id" in message


def test_unknown_page_goes_to_panel_with_message():
    client = _login("nav_admin", "admin")
    res = client.get("/pagina-que-nao-existe", headers=HTML, follow_redirects=False)
    path, message, kind, _ = _toast(res)
    assert (path, message, kind) == ("/admin", "Página não encontrada.", "error")


def test_expired_csrf_and_admin_only_pages_show_message():
    viewer = _login("nav_viewer", "viewer")
    res = viewer.get("/users", headers={**HTML, "Referer": f"{BASE}/admin"}, follow_redirects=False)
    assert _toast(res)[:3] == ("/admin", "Acesso exclusivo do administrador.", "error")
    admin = _login("nav_admin", "admin")
    res = admin.post("/players/TV-NAV/delete", follow_redirects=False,
                     headers={**HTML, "Referer": f"{BASE}/players"}, data={"confirm_tv_id": "TV-NAV", "csrf_token": "x"})
    path, message, _, _ = _toast(res)
    assert path == "/players" and "expirou" in message
    assert admin.get("/players").status_code == 200   # nothing was deleted
    conn = ds.get_db()
    assert conn.execute("SELECT 1 FROM tvs WHERE tv_id='TV-NAV'").fetchone()
    conn.close()


def test_foreign_or_missing_referer_never_redirects_off_site():
    client = _login("nav_admin", "admin")
    for referer in ("https://evil.example/players", "//evil.example/x", None):
        headers = dict(HTML)
        if referer:
            headers["Referer"] = referer
        res = client.post("/players/TV-NAV/delete", follow_redirects=False, headers=headers,
                          data={"confirm_tv_id": "errado<script>", "csrf_token": _csrf(client)})
        assert res.status_code == 400 and "location" not in res.headers
        assert res.headers["content-type"].startswith("text/html")
        assert "Digite o ID exato" in res.text and "<script>" not in res.text
