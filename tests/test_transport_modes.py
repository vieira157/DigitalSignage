"""T1/T2: explicit HTTP/HTTPS transport policy, internal HTTP operation and installer helpers.

Synthetic data only: isolated database/media in tmp_path, test RSA key from
conftest, no network, no system services.
"""
import importlib.util
import json
from pathlib import Path
import shutil

import pytest
from fastapi.testclient import TestClient

from deploy.lab_transport import transport_policy
from test_security_hardening import PNG

ROOT = Path(__file__).resolve().parents[1]
PUBLIC = "http://signage.lab.invalid"
MP4 = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom" + b"\x00" * 64


# ---------------------------------------------------------------- policy matrix

def test_policy_without_transport_keeps_previous_behaviour():
    policy = transport_policy({})
    assert (policy.transport, policy.explicit, policy.lab_http, policy.public_base_url) == ("https", False, False, "")
    lab = transport_policy({"DS_ENVIRONMENT": "lab", "DS_LAB_ALLOW_HTTP": "1", "DS_PLAYER_SERVER_BASE": "http://192.0.2.20:18082"})
    assert (lab.transport, lab.explicit, lab.lab_http) == ("http", False, True)


@pytest.mark.parametrize("env,expected", [
    ({"DS_TRANSPORT": "http", "DS_PUBLIC_BASE_URL": PUBLIC}, ("production", "http", PUBLIC)),
    ({"DS_TRANSPORT": "HTTP", "DS_PUBLIC_BASE_URL": PUBLIC + "/", "DS_COOKIE_SECURE": "0"}, ("production", "http", PUBLIC)),
    ({"DS_TRANSPORT": "https", "DS_PUBLIC_BASE_URL": "https://signage.lab.invalid", "DS_COOKIE_SECURE": "1"},
     ("production", "https", "https://signage.lab.invalid")),
    ({"DS_TRANSPORT": "http", "DS_PLAYER_SERVER_BASE": PUBLIC}, ("production", "http", PUBLIC)),
    ({"DS_TRANSPORT": "http", "DS_PUBLIC_BASE_URL": PUBLIC, "DS_PLAYER_SERVER_BASE": PUBLIC}, ("production", "http", PUBLIC)),
    ({"DS_TRANSPORT": "http", "DS_PUBLIC_BASE_URL": "http://10.20.30.40"}, ("production", "http", "http://10.20.30.40")),
])
def test_explicit_policy_accepts_coherent_configuration(env, expected):
    policy = transport_policy(env)
    assert (policy.environment, policy.transport, policy.public_base_url) == expected
    assert policy.explicit is True and policy.lab_http is False


@pytest.mark.parametrize("env", [
    {"DS_TRANSPORT": "ftp", "DS_PUBLIC_BASE_URL": PUBLIC},
    {"DS_TRANSPORT": "http"},                                                     # public origin mandatory
    {"DS_TRANSPORT": "https", "DS_PUBLIC_BASE_URL": PUBLIC},                      # scheme mismatch
    {"DS_TRANSPORT": "http", "DS_PUBLIC_BASE_URL": "https://signage.lab.invalid"},
    {"DS_TRANSPORT": "http", "DS_PUBLIC_BASE_URL": PUBLIC, "DS_COOKIE_SECURE": "1"},
    {"DS_TRANSPORT": "https", "DS_PUBLIC_BASE_URL": "https://signage.lab.invalid", "DS_COOKIE_SECURE": "0"},
    {"DS_TRANSPORT": "http", "DS_PUBLIC_BASE_URL": PUBLIC, "DS_PLAYER_SERVER_BASE": "http://other.lab.invalid"},
    {"DS_TRANSPORT": "http", "DS_PUBLIC_BASE_URL": "http://127.0.0.1"},           # loopback is never device-reachable
    {"DS_TRANSPORT": "http", "DS_PUBLIC_BASE_URL": PUBLIC + "/painel"},           # origin only
    {"DS_TRANSPORT": "http", "DS_PUBLIC_BASE_URL": PUBLIC, "DS_LAB_ALLOW_HTTP": "1"},  # lab flag in production
    {"DS_TRANSPORT": "https", "DS_PUBLIC_BASE_URL": "https://signage.lab.invalid",
     "DS_ENVIRONMENT": "lab", "DS_LAB_ALLOW_HTTP": "1"},
    {"DS_PUBLIC_BASE_URL": PUBLIC},                                               # public URL without explicit transport
])
def test_explicit_policy_rejects_contradictions(env):
    with pytest.raises(ValueError):
        transport_policy(env)


# ---------------------------------------------------------------- internal HTTP application

@pytest.fixture
def internal(tmp_path, monkeypatch, trusted_lab):
    """Production release environment + DS_TRANSPORT=http (no laboratory flag)."""
    return load_app(tmp_path, monkeypatch)


def load_app(tmp_path, monkeypatch, environment="production", transport="http"):
    """Isolated app copy; ``transport=None`` keeps the pre-T1 configuration (no DS_TRANSPORT)."""
    code = tmp_path / "code"
    code.mkdir()
    shutil.copy2(ROOT / "app.py", code / "app.py")
    shutil.copytree(ROOT / "templates", code / "templates")
    shutil.copytree(ROOT / "static", code / "static")
    monkeypatch.syspath_prepend(str(ROOT))
    data = tmp_path / "data"
    for key, value in {
        "DS_DB_FILE": data / "db.sqlite", "DS_MEDIA_DIR": data / "media", "DS_RELEASE_DIR": data / "releases",
        "DS_UPLOAD_TEMP_DIR": data / "upload-tmp", "DS_INITIAL_CREDENTIALS_FILE": data / "credentials.txt",
    }.items():
        monkeypatch.setenv(key, str(value))
    monkeypatch.setenv("DS_INITIAL_ADMIN_USER", "admin")
    monkeypatch.setenv("DS_INITIAL_ADMIN_PASSWORD", "synthetic-admin-password")
    monkeypatch.setenv("DS_ENVIRONMENT", environment)
    monkeypatch.setenv("DS_LAB_ALLOW_HTTP", "0")
    monkeypatch.delenv("DS_PLAYER_SERVER_BASE", raising=False)
    if transport is None:
        for key in ("DS_TRANSPORT", "DS_PUBLIC_BASE_URL", "DS_COOKIE_SECURE"):
            monkeypatch.delenv(key, raising=False)
    else:
        monkeypatch.setenv("DS_TRANSPORT", transport)
        monkeypatch.setenv("DS_PUBLIC_BASE_URL", PUBLIC)
        monkeypatch.setenv("DS_COOKIE_SECURE", "0")
    monkeypatch.setenv("DS_REQUIRE_DEVICE_TOKEN", "1")
    spec = importlib.util.spec_from_file_location("internal_http_app", code / "app.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    conn = module.get_db()
    conn.execute("INSERT INTO tvs(tv_id,name,device_token_hash) VALUES('TV-A','TV-A',?)", (module.hash_token("token-a"),))
    conn.execute("INSERT INTO users(username,password_hash,role,is_active,created_at) VALUES('viewer',?,'viewer',1,1)",
                 (module.password_hash("synthetic-password"),))
    conn.commit(); conn.close()
    return module


def http_client(ds):
    return TestClient(ds.app, base_url=PUBLIC)


def login(client, ds, username="admin", password="synthetic-admin-password"):
    client.get("/login")
    return client.post("/login", follow_redirects=False, data={
        "username": username, "password": password, "csrf_token": client.cookies.get(ds.LOGIN_CSRF_COOKIE_NAME)})


def csrf(client, ds):
    return {"X-CSRF-Token": ds.csrf_token_for_session(client.cookies.get(ds.SESSION_COOKIE_NAME))}


def test_module_policy_is_internal_http_not_laboratory(internal):
    assert (internal.TRANSPORT_MODE, internal.TRANSPORT_EXPLICIT) == ("http", True)
    assert internal.DEPLOYMENT_ENVIRONMENT == "production" and internal.LAB_HTTP_ENABLED is False
    health = http_client(internal).get("/health").json()
    assert health["transport"] == "http" and health["lab_http_enabled"] is False


def test_login_panel_and_cookies_over_http(internal):
    client = http_client(internal)
    page = client.get("/login")
    assert page.status_code == 200 and "secure" not in page.headers["set-cookie"].lower()
    response = login(client, internal)
    assert response.status_code == 303 and response.headers["location"] == "/admin"
    session_cookie = [v for v in response.headers.get_list("set-cookie") if v.startswith(internal.SESSION_COOKIE_NAME + "=")][0].lower()
    assert "httponly" in session_cookie and "samesite=lax" in session_cookie and "secure" not in session_cookie
    admin = client.get("/admin")
    assert admin.status_code == 200 and "HTTP interno, sem TLS." in admin.text
    assert "LABORATÓRIO" not in admin.text


def test_lab_environment_with_internal_http_shows_only_effective_transport(tmp_path, monkeypatch, trusted_lab):
    """DS_ENVIRONMENT=lab + DS_TRANSPORT=http without DS_LAB_ALLOW_HTTP: no HTTPS claim next to the HTTP warning."""
    ds = load_app(tmp_path, monkeypatch, environment="lab")
    assert (ds.DEPLOYMENT_ENVIRONMENT, ds.LAB_HTTP_ENABLED, ds.internal_http_enabled()) == ("lab", False, True)
    client = http_client(ds)
    assert login(client, ds).status_code == 303
    admin = client.get("/admin")
    assert admin.status_code == 200
    assert "LABORATÓRIO — não usar em produção." in admin.text
    assert "HTTP interno, sem TLS." in admin.text
    assert "Instalação por HTTPS" not in admin.text and "HTTP não habilitado" not in admin.text


def test_lab_environment_without_http_still_announces_https(tmp_path, monkeypatch, trusted_lab):
    """Unchanged pre-T1 laboratory banner when no HTTP transport is configured."""
    ds = load_app(tmp_path, monkeypatch, environment="lab", transport=None)
    assert (ds.TRANSPORT_MODE, ds.LAB_HTTP_ENABLED, ds.internal_http_enabled()) == ("https", False, False)
    client = TestClient(ds.app, base_url="https://signage.lab.invalid")
    assert login(client, ds).status_code == 303
    admin = client.get("/admin")
    assert admin.status_code == 200
    assert "LABORATÓRIO — não usar em produção." in admin.text
    assert "Instalação por HTTPS; HTTP não habilitado." in admin.text
    assert "HTTP interno, sem TLS." not in admin.text


def test_http_does_not_relax_csrf_or_authorization(internal):
    anonymous = http_client(internal)
    assert anonymous.post("/admin/tv", data={"tv_id": "TV-X", "name": "x"}, follow_redirects=False).status_code == 303
    assert anonymous.post("/api/selftest", files={"probe": ("p.bin", b"x")}).status_code == 401
    admin = http_client(internal)
    login(admin, internal)
    missing = admin.post("/admin/tv", data={"tv_id": "TV-X", "name": "x"}, follow_redirects=False)
    assert missing.status_code == 403 and "CSRF" in missing.text
    assert admin.post("/api/selftest", files={"probe": ("p.bin", b"x")}).status_code == 403
    viewer = http_client(internal)
    assert login(viewer, internal, "viewer", "synthetic-password").status_code == 303
    denied = viewer.post("/admin/tv", data={"tv_id": "TV-X", "name": "x"}, headers=csrf(viewer, internal), follow_redirects=False)
    assert denied.status_code == 403
    assert viewer.post("/api/selftest", files={"probe": ("p.bin", b"x")}, headers=csrf(viewer, internal)).status_code == 403


def test_uploads_and_admin_operations_over_http(internal, monkeypatch):
    client = http_client(internal)
    login(client, internal)
    accept = {"Accept": "application/json", **csrf(client, internal)}
    image = client.post("/admin/upload", data={"name": "imagem"}, files={"file": ("a.png", PNG, "image/png")}, headers=accept)
    real_probe = internal.probe_media_metadata
    if internal.shutil.which("ffprobe") is None:
        # Real rule: without ffprobe a video is refused (the server preflight requires it).
        refused = client.post("/admin/upload", data={"name": "video"}, files={"file": ("b.mp4", MP4, "video/mp4")}, headers=accept)
        assert refused.status_code == 400 and "ffprobe" in refused.json()["detail"]
    # MP4 is only a synthetic header (a real ffprobe rejects it): simulate only
    # ffprobe's verdict for an H.264 stream; transport/storage paths stay real.
    def h264(path, content_type):
        result = real_probe(path, "image")
        result.update(codec="h264", width=1280, height=720, pix_fmt="yuv420p",
                      validation_status="ok", validation_message="Arquivo validado.")
        return result
    monkeypatch.setattr(internal, "probe_media_metadata", h264)
    video = client.post("/admin/upload", data={"name": "video"}, files={"file": ("b.mp4", MP4, "video/mp4")}, headers=accept)
    assert image.status_code == 200 and image.json()["content_type"] == "image"
    assert video.status_code == 200 and video.json()["content_type"] == "video"
    for item in (image.json(), video.json()):
        assert client.get(item["url"]).status_code == 200
    created = client.post("/admin/tv", data={"tv_id": "TV-NEW", "name": "Recepção"}, headers=csrf(client, internal), follow_redirects=False)
    assert created.status_code == 303
    with internal.get_db() as conn:
        assert conn.execute("SELECT 1 FROM tvs WHERE tv_id='TV-NEW'").fetchone()


def test_selftest_requires_admin_session_csrf_and_reports_storage(internal):
    client = http_client(internal)
    login(client, internal)
    result = client.post("/api/selftest", files={"probe": ("p.bin", b"payload")}, headers=csrf(client, internal))
    assert result.status_code == 200
    body = result.json()
    assert body["status"] == "ok" and body["transport"] == "http" and body["cookie_secure"] is False
    assert {k: v for k, v in body["checks"].items() if k != "release_trust_key"} == {
        "database_write": "ok", "upload_temp_write": "ok", "media_write": "ok"}
    assert body["checks"]["release_trust_key"] == "ok"  # test key from conftest
    assert not list(internal.UPLOAD_TEMP_DIR.glob(".selftest-*")) and not list(internal.UPLOAD_DIR.glob(".selftest-*"))
    with internal.get_db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM audit_log WHERE action='system.selftest'").fetchone()[0] == 1
    assert client.post("/api/selftest", files={"probe": ("p.bin", b"")}, headers=csrf(client, internal)).status_code == 400


def seed_pilot_release(ds):
    identity = __import__("release_fixtures").seed_release(ds)
    with ds.get_db() as conn:
        conn.execute("UPDATE player_releases SET channel='pilot' WHERE id=?", (identity,))
    return identity


def provision_code(client, ds, tv_id="TV-A"):
    import re
    import html
    response = client.post(f"/players/{tv_id}/provision-code", headers=csrf(client, ds))
    assert response.status_code == 200
    command = html.unescape(re.search(r'id="installCommand">([^<]+)</div>', response.text).group(1))
    code = re.search(r'<div class="code">([^<]+)</div>', response.text).group(1)
    return response, command, code


def test_provisioning_and_device_endpoints_over_internal_http(internal):
    seed_pilot_release(internal)
    client = http_client(internal)
    login(client, internal)
    response, command, code = provision_code(client, internal)
    assert "Instalação por HTTP interno" in response.text and "LABORATÓRIO" not in response.text
    assert command.startswith("bash ./bootstrap/install_player.sh ") and "curl" not in command
    assert f"--server {PUBLIC}" in command and command.endswith(" --http") and "--lab-http" not in command
    assert "--release-key-fingerprint FINGERPRINT_RECEBIDO_FORA_DE_BANDA" in command
    assert code not in command and "--code" not in command and "--insecure" not in command and " -k" not in command
    device = http_client(internal)
    refused = device.post("/api/player/provision", json={"tv_id": "TV-A", "code": code, "lab_http": True,
                                                          "architecture": "x86_64", "python_version": "3.11"})
    assert refused.status_code == 403  # laboratory flag is still refused in production
    provision = device.post("/api/player/provision", json={"tv_id": "TV-A", "code": code,
                                                            "architecture": "x86_64", "python_version": "3.11"})
    assert provision.status_code == 200
    token = provision.json()["device_token"]
    release = provision.json()["release"]
    assert release["signature_url"].endswith(".sig")
    auth = {"Authorization": "Bearer " + token}
    assert device.get(release["url"], headers=auth).status_code == 200
    assert device.get(release["signature_url"], headers=auth).status_code == 200
    beat = device.post("/api/tv/heartbeat", headers=auth, json={"tv_id": "TV-A", "player_version": "3.3.0-rc.4", "sync_status": "ok"})
    assert beat.status_code == 200
    assert device.get("/api/player/TV-A/commands", headers=auth).status_code == 200
    assert device.get("/api/player/TV-A", headers=auth).status_code == 200
    assert device.post("/api/tv/heartbeat", headers={"Authorization": "Bearer wrong"}, json={"tv_id": "TV-A"}).status_code == 401
    assert device.get("/api/player/TV-A/commands").status_code == 401
    assert device.post("/api/player/provision", json={"tv_id": "TV-A", "code": code}).status_code == 401  # consumed


def test_release_signature_still_mandatory_over_http(internal, tmp_path):
    from player.player_release import build
    client = http_client(internal)
    login(client, internal)
    package = tmp_path / "unsigned.zip"
    build(ROOT / "player", package)
    version = json.loads((ROOT / "player/manifest.json").read_text(encoding="utf-8"))["version"]
    response = client.post("/releases", data={"version": version, "channel": "pilot"},
                           files={"package": ("release.zip", package.read_bytes(), "application/zip")},
                           headers=csrf(client, internal))
    assert response.status_code == 400 and "REL_SIGNATURE" in response.text
    forged = client.post("/releases", data={"version": version, "channel": "pilot"},
                         files={"package": ("release.zip", package.read_bytes(), "application/zip"),
                                "signature": ("release.sig", b"\x00" * 256, "application/octet-stream")},
                         headers=csrf(client, internal))
    assert forged.status_code == 400 and "REL_SIGNATURE" in forged.text


def test_legacy_configuration_still_requires_https(internal, monkeypatch):
    monkeypatch.setattr(internal, "TRANSPORT_EXPLICIT", False)
    monkeypatch.setattr(internal, "TRANSPORT_MODE", "https")
    client = http_client(internal)
    client.get("/login")
    response = client.post("/login", data={"username": "admin", "password": "x",
                                           "csrf_token": client.cookies.get(internal.LOGIN_CSRF_COOKIE_NAME)})
    assert response.status_code == 403 and "TRANSPORT_TLS" in response.text
    assert http_client(internal).get("/health").json()["transport"] == "https"


def test_explicit_https_marks_cookies_secure_and_refuses_http(internal, monkeypatch):
    monkeypatch.setattr(internal, "TRANSPORT_MODE", "https")
    monkeypatch.setattr(internal, "PLAYER_SERVER_BASE", "https://signage.lab.invalid")
    secure = TestClient(internal.app, base_url="https://signage.lab.invalid")
    response = login(secure, internal)
    assert response.status_code == 303
    assert all("secure" in v.lower() for v in response.headers.get_list("set-cookie")
               if v.startswith(internal.SESSION_COOKIE_NAME + "="))
    plain = http_client(internal)
    plain.get("/login")
    assert plain.post("/login", data={"username": "admin", "password": "x"}).status_code == 403
    assert plain.post("/api/player/provision", json={"tv_id": "TV-A", "code": "x"}).status_code == 403


# ---------------------------------------------------------------- installer helpers (server_ops)

@pytest.fixture
def ops():
    spec = importlib.util.spec_from_file_location("transport_ops", ROOT / "deploy/linux/server_ops.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_example_env_is_coherent_internal_http(ops):
    values = ops.validate_env(ROOT / "deploy/linux/digital-signage.env.example")
    policy = ops.transport_of(values)
    assert (policy.transport, policy.public_base_url) == ("http", "http://signage.example.com")


@pytest.mark.parametrize("change", [
    lambda text: text.replace("DS_TRANSPORT=http\n", ""),
    lambda text: text.replace("DS_COOKIE_SECURE=0", "DS_COOKIE_SECURE=1"),
    lambda text: text.replace("DS_PUBLIC_BASE_URL=http://", "DS_PUBLIC_BASE_URL=https://"),
    lambda text: text + "DS_ENVIRONMENT=lab\nDS_LAB_ALLOW_HTTP=1\nDS_PLAYER_SERVER_BASE=http://signage.example.com\n",
])
def test_validate_env_rejects_contradictory_transport(ops, tmp_path, change):
    env = tmp_path / "server.env"
    env.write_text(change((ROOT / "deploy/linux/digital-signage.env.example").read_text(encoding="utf-8")), newline="\n")
    with pytest.raises(ValueError):
        ops.validate_env(env)


def test_nginx_template_renders_reference_example(ops):
    values = ops.validate_env(ROOT / "deploy/linux/digital-signage.env.example")
    rendered = ops.render_nginx(values)
    example = (ROOT / "deploy/linux/nginx-digital-signage.conf.example").read_text(encoding="utf-8")
    body = lambda text: [line for line in text.splitlines() if line.strip() and not line.lstrip().startswith("#")]
    assert body(rendered) == body(example)
    assert "server_name signage.example.com;" in rendered and "@SERVER_NAME@" not in rendered
    custom = ops.render_nginx(dict(values, DS_PUBLIC_BASE_URL="http://signage.arvedi.local"))
    assert "server_name signage.arvedi.local;" in custom and "listen 443" not in custom
    with pytest.raises(ValueError):
        ops.render_nginx(dict(values, DS_PUBLIC_BASE_URL="http://signage.arvedi.local:8080"))
    with pytest.raises(ValueError, match="T4"):
        ops.render_nginx(dict(values, DS_TRANSPORT="https", DS_PUBLIC_BASE_URL="https://signage.arvedi.local", DS_COOKIE_SECURE="1"))


def test_configure_transport_adds_missing_keys_and_never_overwrites(ops, tmp_path):
    text = (ROOT / "deploy/linux/digital-signage.env.example").read_text(encoding="utf-8")
    legacy = "".join(line + "\n" for line in text.splitlines()
                     if not line.startswith(("DS_TRANSPORT=", "DS_PUBLIC_BASE_URL=", "DS_COOKIE_SECURE=")))
    env = tmp_path / "server.env"
    env.write_text(legacy, newline="\n")
    policy = ops.configure_transport(env, "http", "signage.arvedi.local")
    assert (policy.transport, policy.public_base_url) == ("http", "http://signage.arvedi.local")
    values = ops.read_env(env)
    assert values["DS_COOKIE_SECURE"] == "0" and env.read_text().startswith(legacy)
    assert ops.configure_transport(env, "http", "signage.arvedi.local") == policy  # idempotent
    before = env.read_bytes()
    with pytest.raises(ValueError, match="diferentes"):
        ops.configure_transport(env, "http", "outro.arvedi.local")
    with pytest.raises(ValueError, match="T4"):
        ops.configure_transport(env, "https", "signage.arvedi.local")
    for host in ("http://x", "signage.arvedi.local:80", "a b", "", "-bad.local"):
        with pytest.raises(ValueError):
            ops.configure_transport(env, "http", host)
    assert env.read_bytes() == before and not list(tmp_path.glob("server.env.transport-*"))


def test_health_proxy_uses_configured_host(ops, tmp_path, monkeypatch):
    import io
    from types import SimpleNamespace
    env = tmp_path / "server.env"
    env.write_text("DS_PUBLIC_BASE_URL=http://signage.arvedi.local\n", newline="\n")
    monkeypatch.setattr(ops, "ENV", env)
    requests = []
    class Response(io.BytesIO):
        status = 200
    monkeypatch.setattr(ops.urllib.request, "build_opener", lambda *a: SimpleNamespace(
        open=lambda request, timeout: requests.append(request) or Response(b'{"status":"ok"}')))
    ops.wait_health(proxy="local")
    ops.wait_health(proxy=True)
    assert requests[0].full_url == "http://127.0.0.1/health" and requests[0].get_header("Host") == "signage.arvedi.local"
    assert requests[1].full_url == "http://signage.arvedi.local/health"


class FakeProbeClient:
    """ProbeClient interface over FastAPI's TestClient (no sockets)."""

    def __init__(self, app, base, connect=None):
        self.client = TestClient(app, base_url=base)

    def request(self, path, data=None, headers=None):
        if data is None:
            response = self.client.get(path, headers=headers or {}, follow_redirects=False)
        else:
            response = self.client.post(path, content=data, headers=headers or {}, follow_redirects=False)
        class Headers:
            def get(self, name, default=None):
                return response.headers.get(name, default)
            def get_all(self, name):
                return response.headers.get_list(name)
        return response.status_code, Headers(), response.content

    def cookie(self, name):
        return self.client.cookies.get(name) or ""


def probe_values(ops):
    values = ops.read_env(ROOT / "deploy/linux/digital-signage.env.example")
    return dict(values, DS_PUBLIC_BASE_URL=PUBLIC, DS_INITIAL_ADMIN_USER="admin")


def test_functional_probe_passes_on_coherent_internal_http(ops, internal):
    factory = lambda base, connect: FakeProbeClient(internal.app, base, connect)
    result = ops.functional_probe(probe_values(ops), "synthetic-admin-password", client_factory=factory)
    assert result["transport"] == "http" and result["admin_selftest"]["status"] == "ok"
    assert ops.functional_probe(probe_values(ops), None, client_factory=factory)["admin_selftest"] == "not_run"


def test_functional_probe_detects_https_only_application_behind_http(ops, internal, monkeypatch):
    """Reproduces blocker B1: GET /health passes, but login is refused by transport."""
    monkeypatch.setattr(internal, "TRANSPORT_EXPLICIT", False)
    monkeypatch.setattr(internal, "TRANSPORT_MODE", "https")
    assert http_client(internal).get("/health").status_code == 200
    factory = lambda base, connect: FakeProbeClient(internal.app, base, connect)
    with pytest.raises(RuntimeError, match="política de transporte"):
        ops.functional_probe(probe_values(ops), None, client_factory=factory)


def test_functional_probe_rejects_wrong_admin_password(ops, internal):
    factory = lambda base, connect: FakeProbeClient(internal.app, base, connect)
    with pytest.raises(RuntimeError, match="administrador inicial"):
        ops.functional_probe(probe_values(ops), "wrong-password", client_factory=factory)


# ---------------------------------------------------------------- review fixes

def pre_t1_env(tmp_path, extra=""):
    """server.env written by the previous runbook: no DS_TRANSPORT/DS_PUBLIC_BASE_URL."""
    text = (ROOT / "deploy/linux/digital-signage.env.example").read_text(encoding="utf-8")
    legacy = "".join(line + "\n" for line in text.splitlines()
                     if not line.startswith(("DS_TRANSPORT=", "DS_PUBLIC_BASE_URL=")))
    env = tmp_path / "server.env"
    env.write_text(legacy + extra, newline="\n")
    return env


def test_pre_t1_env_strict_for_preflight_tolerated_for_operations(ops, tmp_path):
    env = pre_t1_env(tmp_path)
    with pytest.raises(ops.TransportNotConfigured):
        ops.validate_env(env)
    assert ops.validate_env_or_legacy(env)["DS_COOKIE_SECURE"] == "0"
    values = ops.validate_operational_env(env)
    assert values["DS_COOKIE_SECURE"] == "0" and "DS_TRANSPORT" not in values
    assert ops.validate_operational_env(ROOT / "deploy/linux/digital-signage.env.example")["DS_TRANSPORT"] == "http"


@pytest.mark.parametrize("change", [
    lambda text: text.replace("DS_COOKIE_SECURE=0", "DS_COOKIE_SECURE=1"),      # old rule kept
    lambda text: text + "DS_PUBLIC_BASE_URL=http://signage.example.com\n",         # half-configured
    lambda text: text + "DS_ENVIRONMENT=lab\nDS_LAB_ALLOW_HTTP=1\nDS_PLAYER_SERVER_BASE=http://signage.example.com\n",
    lambda text: text.replace("DS_MEDIA_DIR=/var/lib/digital-signage/media", "DS_MEDIA_DIR=/srv/media"),
])
def test_operational_validation_keeps_previous_rules(ops, tmp_path, change):
    env = pre_t1_env(tmp_path)
    env.write_text(change(env.read_text(encoding="utf-8")), newline="\n")
    with pytest.raises(ValueError):
        ops.validate_operational_env(env)


class Sentinel(Exception):
    pass


def test_backup_and_update_cli_use_operational_validation(ops, monkeypatch):
    import sys
    from types import SimpleNamespace
    from unittest.mock import mock_open
    monkeypatch.setattr(ops, "os", SimpleNamespace(name="posix", geteuid=lambda: 0, umask=lambda value: 0))
    monkeypatch.setattr(ops, "open", mock_open(), raising=False)
    monkeypatch.setitem(sys.modules, "fcntl", SimpleNamespace(LOCK_EX=1, LOCK_NB=2, flock=lambda *args: None))
    monkeypatch.setitem(sys.modules, "syslog", SimpleNamespace(LOG_INFO=1, LOG_ERR=2, openlog=lambda *a: None, syslog=lambda *a: None))
    def missing_transport(*args):
        raise ops.TransportNotConfigured("pre-T1")
    monkeypatch.setattr(ops, "validate_env", missing_transport)
    calls = []
    def operational(*args):
        calls.append(args)
        raise Sentinel()
    monkeypatch.setattr(ops, "validate_operational_env", operational)
    for argv in (["server_ops.py", "backup"], ["server_ops.py", "update", "--commit", "a" * 40, "--branch", "main"]):
        monkeypatch.setattr(sys, "argv", argv)
        with pytest.raises(Sentinel):
            ops.main()
    assert len(calls) == 2
    # Any other validation error is never masked by the legacy fallback.
    monkeypatch.setattr(ops, "validate_env", lambda *a: (_ for _ in ()).throw(ValueError("caminhos")))
    monkeypatch.setattr(sys, "argv", ["server_ops.py", "backup"])
    with pytest.raises(ValueError, match="caminhos"):
        ops.main()
    assert len(calls) == 2


def test_restore_validates_backup_env_operationally(ops, tmp_path, monkeypatch):
    backups = tmp_path / "backups"
    (backups / "backup-1").mkdir(parents=True)
    monkeypatch.setattr(ops, "BACKUPS", backups)
    monkeypatch.setattr(ops, "verify_snapshot", lambda path: {"file_count": 0, "total_bytes": 0, "metadata": {}})
    def missing_transport(*args):
        raise ops.TransportNotConfigured("pre-T1 backup")
    monkeypatch.setattr(ops, "validate_env", missing_transport)
    seen = []
    monkeypatch.setattr(ops, "validate_operational_env", lambda path: seen.append(path) or (_ for _ in ()).throw(Sentinel()))
    with pytest.raises(Sentinel):
        ops.restore(backups / "backup-1", False)
    assert seen == [backups / "backup-1" / "server.env"]


def test_fresh_install_replaces_only_untouched_example_defaults(ops, tmp_path):
    example = ROOT / "deploy/linux/digital-signage.env.example"
    env = tmp_path / "server.env"
    env.write_bytes(example.read_bytes())
    with pytest.raises(ValueError, match="diferentes"):
        ops.configure_transport(env, "http", "signage.arvedi.local")           # existing file: never replaced
    assert env.read_bytes() == example.read_bytes()
    policy = ops.configure_transport(env, "http", "signage.arvedi.local", replace_example_defaults=True)
    assert policy.public_base_url == "http://signage.arvedi.local"
    values = ops.read_env(env)                                                  # read_env rejects duplicated keys
    assert values["DS_PUBLIC_BASE_URL"] == "http://signage.arvedi.local" and values["DS_TRANSPORT"] == "http"
    untouched = {k: v for k, v in ops.read_env(example).items() if k != "DS_PUBLIC_BASE_URL"}
    assert {k: v for k, v in values.items() if k != "DS_PUBLIC_BASE_URL"} == untouched
    assert "# Transport: http" in env.read_text(encoding="utf-8")            # comments preserved
    ops.validate_env(env)
    customized = tmp_path / "custom.env"
    customized.write_text(example.read_text(encoding="utf-8").replace(
        "DS_PUBLIC_BASE_URL=http://signage.example.com", "DS_PUBLIC_BASE_URL=http://operador.arvedi.local"), newline="\n")
    with pytest.raises(ValueError, match="diferentes"):
        ops.configure_transport(customized, "http", "signage.arvedi.local", replace_example_defaults=True)


def test_selftest_body_bounded_before_parsing_for_every_profile(internal):
    big = b"x" * (internal.SELFTEST_MAX_REQUEST_BYTES + 1)
    viewer = http_client(internal)
    login(viewer, internal, "viewer", "synthetic-password")
    for headers in (csrf(viewer, internal), {}):   # with and without CSRF header (form fallback)
        assert viewer.post("/api/selftest", files={"probe": ("p.bin", big)}, headers=headers).status_code == 413
    assert viewer.post("/api/selftest", files={"probe": ("p.bin", b"x")}, headers=csrf(viewer, internal)).status_code == 403
    admin = http_client(internal)
    login(admin, internal)
    assert admin.post("/api/selftest", files={"probe": ("p.bin", big)}, headers=csrf(admin, internal)).status_code == 413
    assert admin.post("/api/selftest", data={"other": "x"}, headers=csrf(admin, internal)).status_code == 400
    with internal.get_db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM audit_log WHERE action='system.selftest'").fetchone()[0] == 0


def preflight_schema_race(ops, tmp_path, monkeypatch, app_finishes_startup):
    """Simulate the state right after `systemctl enable --now`: the SQLite file exists
    but the application has not created its tables yet. The "SQLite legível" probe runs
    a real query against that file; `wait_health` stands for /health, which reads
    `users` and therefore only answers once the schema exists."""
    import sqlite3
    import sys
    from types import SimpleNamespace
    data = tmp_path / "data"
    (data / "media").mkdir(parents=True)
    (data / "releases").mkdir()
    database = data / "digital_signage.db"
    sqlite3.connect(database).close()                      # file exists, no tables
    (tmp_path / "backups").mkdir()
    for name, value in (("DATA", data), ("BACKUPS", tmp_path / "backups"), ("APP", ROOT), ("VENV", tmp_path / "venv")):
        monkeypatch.setattr(ops, name, value)
    values = ops.read_env(ROOT / "deploy/linux/digital-signage.env.example")
    monkeypatch.setitem(sys.modules, "pwd", SimpleNamespace(getpwnam=lambda name: object()))
    monkeypatch.setitem(sys.modules, "grp", SimpleNamespace(getgrnam=lambda name: object()))
    monkeypatch.setattr(ops, "protected_code", lambda *args: None)
    monkeypatch.setattr(ops, "validate_env", lambda *args: values)
    monkeypatch.setattr(ops.shutil, "which", lambda name: "/usr/bin/" + name)
    monkeypatch.setattr(ops.socket, "getaddrinfo", lambda *args: [])
    monkeypatch.setattr(ops.subprocess, "run", lambda *args, **kwargs: SimpleNamespace(returncode=1))
    monkeypatch.setattr(ops, "active", lambda: True)
    monkeypatch.setattr(ops, "functional_probe", lambda values, password: {"transport": "http", "admin_selftest": "not_run"})
    events = []

    def run(*args, **kwargs):
        text = [str(a) for a in args]
        if any("SELECT id FROM users" in part for part in text):
            events.append("sqlite-legivel")
            with sqlite3.connect(database) as conn:            # real query: fails without the table
                conn.execute("SELECT id FROM users LIMIT 1")
        elif any(part.endswith("digital_signage.db") for part in text):
            events.append("sqlite-gravavel")

    def wait_health(proxy=False):
        events.append("health-nginx" if proxy else "health-local")
        if proxy:
            return
        if app_finishes_startup:
            with sqlite3.connect(database) as conn:
                conn.execute("CREATE TABLE users(id INTEGER PRIMARY KEY)")
        else:
            raise RuntimeError("Health check indisponível")    # /health cannot read users either

    monkeypatch.setattr(ops, "run", run)
    monkeypatch.setattr(ops, "wait_health", wait_health)
    return events


def preflight_failures(ops, mode, capsys):
    try:
        ops.preflight(mode)
        failures = ""
    except RuntimeError as exc:
        failures = str(exc)
    return failures, capsys.readouterr().out


def test_preflight_online_waits_for_schema_before_sqlite_checks(ops, tmp_path, monkeypatch, capsys):
    events = preflight_schema_race(ops, tmp_path, monkeypatch, app_finishes_startup=True)
    failures, out = preflight_failures(ops, "online", capsys)
    assert events.index("health-local") < events.index("sqlite-gravavel") < events.index("sqlite-legivel")
    assert events.index("sqlite-legivel") < events.index("health-nginx")
    assert "OK: integridade SQLite" in out and "OK: SQLite legível pelo serviço" in out
    assert "OK: serviço ativo" in out and "OK: health local" in out
    assert "SQLite" not in failures and "health" not in failures
    assert out.count("serviço ativo") == 1 and out.count("health local") == 1   # no duplicated checks


def test_preflight_online_sqlite_check_not_weakened(ops, tmp_path, monkeypatch, capsys):
    """Schema never created: the readable check must still run and fail (not skipped)."""
    events = preflight_schema_race(ops, tmp_path, monkeypatch, app_finishes_startup=False)
    failures, out = preflight_failures(ops, "online", capsys)
    assert "sqlite-legivel" in events
    assert "FALHA: health local" in out and "FALHA: SQLite legível pelo serviço" in out
    assert "SQLite legível pelo serviço" in failures and "health local" in failures


def test_preflight_offline_unchanged_no_service_wait(ops, tmp_path, monkeypatch, capsys):
    events = preflight_schema_race(ops, tmp_path, monkeypatch, app_finishes_startup=True)
    monkeypatch.setattr(ops.socket, "socket", lambda *args: __import__("contextlib").nullcontext(
        __import__("types").SimpleNamespace(bind=lambda address: None)))
    failures, out = preflight_failures(ops, "offline", capsys)
    assert "health-local" not in events and "serviço ativo" not in out
    assert "sqlite-legivel" in events and "FALHA: SQLite legível pelo serviço" in out   # offline: DB is checked as-is
    assert "OK: porta 8000 livre" in out


def test_ab_installer_signature_unconditional_for_every_transport():
    # A/B line: bootstrap/install_player.sh is the A/B installer; player/install_player.sh
    # is the legacy RC installer, kept only for the RC tests.
    text = (ROOT / "bootstrap/install_player.sh").read_text(encoding="utf-8")
    verify = 'openssl dgst -sha256 -verify "$PUBLIC_KEY" -signature "$SIGNATURE" "$PACKAGE" >/dev/null \\'
    assert text.count(verify) == 1
    line = next(l for l in text.splitlines() if verify in l)
    assert line == verify                                     # top level, not inside any conditional
    assert "if true" not in text and "--insecure" not in text and " -k " not in text
    assert '--http) INTERNAL_HTTP="1"' in text and "DS_TRANSPORT=http" in text
