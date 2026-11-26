from __future__ import annotations

import hashlib
import json
import os
import platform
import socket
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


# ============================================================
# DIGITAL SIGNAGE PLAYER — runtime A/B
# Derivado do 3.2.1-stable. Navegador: Firefox (padrão) ou Chromium
# (DS_BROWSER=chromium). Protocolo com o servidor mantido:
#   GET  /api/player/{tv}              GET /api/player/{tv}/cache-manifest
#   POST /api/tv/heartbeat             GET /api/player/{tv}/commands
#   POST /api/player/{tv}/commands/{id}/ack
# Mudanças A/B: release imutável resolvida uma única vez, dados em
# /var/lib/ds-player/player, HTTP local independente da GUI, sem sudo e
# sem atualização pelo usuário (o updater root trata update_player/reboot).
# ============================================================

PLAYER_VERSION = "3.4.0-ab.6"

# Capacidades declaradas ao servidor (heartbeat, /health e manifest do pacote,
# gravado pelo builder a partir desta constante). O servidor decide por
# capacidade, nunca por número de versão.
#   web_direct: renderWeb() exibe a URL sem imagem de contingência obrigatória
#               (contingência só após falha; sem contingência, avanço/mensagem).
#               Só pode ser declarada junto com essa implementação do
#               player_local.html (tests/test_ab_web_playback.*).
PLAYER_CAPABILITIES = ("web_direct",)

# Sem padrões de laboratório embutidos: a configuração vem de
# /etc/ds-player/player.env (EnvironmentFile da unit).
SERVER_BASE = os.getenv("DS_SERVER_BASE", "").strip().rstrip("/")
TV_ID = os.getenv("DS_TV_ID", "").strip().upper()
DEVICE_TOKEN = os.getenv("DS_DEVICE_TOKEN", "").strip()
PROVISION_CODE = os.getenv("DS_PROVISION_CODE", "").strip()

LOCAL_HOST = os.getenv("DS_LOCAL_HOST", "127.0.0.1")
LOCAL_PORT = int(os.getenv("DS_LOCAL_PORT", "8765"))

SYNC_INTERVAL = 10
HEARTBEAT_INTERVAL = 2
COMMAND_INTERVAL = 5
REQUEST_TIMEOUT = 20
DOWNLOAD_TIMEOUT = 60
DOWNLOAD_RETRIES = 3
RETRY_BASE_DELAY = 1.5

MIN_FREE_SPACE_MB = 500
CACHE_RETENTION_HOURS = 24
STREAM_CHUNK_SIZE = 1024 * 1024

BROWSER_CHECK_INTERVAL = 5
BROWSER_BOOT_GRACE_SECONDS = 45
BROWSER_TELEMETRY_TIMEOUT = 20
VIDEO_NO_PROGRESS_TIMEOUT = 20
MEDIA_LOADING_TIMEOUT = 30
VIDEO_MIN_PROGRESS_SECONDS = 0.50

# Por estabilidade, o v3 inicia com decodificação de vídeo por software.
# Para testar HW decode futuramente:
#   DS_DISABLE_HW_VIDEO_DECODE=0
DISABLE_HW_VIDEO_DECODE = (
    os.getenv("DS_DISABLE_HW_VIDEO_DECODE", "1").strip().lower()
    not in {"0", "false", "no", "off"}
)

def _resolve_release_dir() -> Path:
    """Resolve ``/opt/ds-player/current`` exactly once, at import.

    systemd starts ``python3 /opt/ds-player/current/local_player.py``; from
    here on every file of the release is addressed through the concrete
    ``releases/<versão>`` path, never through ``current/...`` (a path walk
    through a symlink being renamed can transiently fail with ENOENT).
    """
    return Path(__file__).resolve().parent


AB_ROOT = Path(os.getenv("DS_AB_ROOT", "/opt/ds-player"))
CURRENT_LINK = AB_ROOT / "current"
RELEASE_DIR = _resolve_release_dir()
AB_MANAGED = RELEASE_DIR.parent == (AB_ROOT / "releases").resolve() and RELEASE_DIR.name == PLAYER_VERSION
# Fallback: o caminho principal é ds-player-restart.path (reinício imediato).
RELEASE_CHECK_INTERVAL = 15
STATE_SCHEMA = 1  # versão escrita por este runtime
STATE_MIN_READER = 1  # menor schema de leitor capaz de usar o arquivo escrito

if sys.path and sys.path[0] and Path(sys.path[0]).resolve() == RELEASE_DIR:
    sys.path[0] = str(RELEASE_DIR)  # imports locais nunca atravessam current/

DATA_DIR = Path(os.getenv("DS_DATA_DIR", "/var/lib/ds-player/player"))
BASE_DIR = DATA_DIR  # compatibilidade com o código herdado do 3.2.1
MEDIA_DIR = DATA_DIR / "media"
STATE_FILE = DATA_DIR / "state.json"
HTML_FILE = RELEASE_DIR / "player_local.html"
HTML_BYTES: bytes | None = None  # carregado uma vez em main()
LOG_DIR = DATA_DIR / "logs"
CHROMIUM_LOG = LOG_DIR / "chromium-v3.log"
NETWORK_WATCHDOG_STATE = Path("/var/lib/digital-signage/network-watchdog.json")

# Comandos tratados exclusivamente pelo updater root (o Player não os executa
# nem os confirma; não existe caminho usuário -> root).
ROOT_COMMANDS = {"update_player", "reboot"}

# Navegador: Firefox por padrão (menor consumo de RAM no Pi); Chromium como
# alternativa com DS_BROWSER=chromium no player.env.
PREFERRED_BROWSER = os.getenv("DS_BROWSER", "firefox").strip().lower()
FIREFOX_PROFILE_DIR = DATA_DIR / "firefox-profile"

# Perfil NOVO. Não reutiliza o perfil antigo do Chromium.
BROWSER_PROFILE_DIR = Path.home() / ".config" / "chromium-digital-signage-v3"
BROWSER_URL = f"http://127.0.0.1:{LOCAL_PORT}/"

POINTER_AT_START = ""
release_restart_reason = ""
worker_ticks = 0
worker_last_error = ""
stop_event = threading.Event()
http_server: ThreadingHTTPServer | None = None

state_lock = threading.Lock()

current_state: dict | None = None
playback_state: dict = {}

last_sync_ok = False
last_sync_at: float | None = None
last_error = ""
last_sync_fingerprint = ""
sync_in_progress = False

browser_last_start_at: float | None = None
browser_last_restart_reason = ""
browser_restart_count = 0
watchdog_started_at = time.time()

video_watch_key: tuple | None = None
video_watch_last_position: float | None = None
video_watch_last_progress_at: float | None = None
video_watch_last_reason = ""


# ============================================================
# UTILIDADES
# ============================================================

def env_flag(name: str, default: bool = False) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def safe_float(value, default: float | None = None) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def now_ts() -> float:
    return time.time()


def cache_stats() -> dict:
    files = 0
    total_bytes = 0

    for path in MEDIA_DIR.rglob("*"):
        if not path.is_file() or path.name.endswith(".part"):
            continue
        try:
            files += 1
            total_bytes += path.stat().st_size
        except OSError:
            pass

    return {
        "cache_files": files,
        "cache_bytes": total_bytes,
    }


def disk_stats() -> dict:
    usage = shutil.disk_usage(BASE_DIR)
    return {
        "disk_total_bytes": usage.total,
        "disk_used_bytes": usage.used,
        "disk_free_bytes": usage.free,
        "disk_free_mb": round(usage.free / (1024 * 1024), 1),
    }


def ensure_free_space() -> None:
    free_bytes = shutil.disk_usage(BASE_DIR).free
    minimum = MIN_FREE_SPACE_MB * 1024 * 1024

    if free_bytes < minimum:
        raise RuntimeError(
            f"Pouco espaço livre: {free_bytes / (1024 * 1024):.0f} MB; "
            f"mínimo={MIN_FREE_SPACE_MB} MB"
        )


def cleanup_stale_parts() -> None:
    for path in MEDIA_DIR.rglob("*.part"):
        try:
            path.unlink()
        except OSError:
            pass


# ============================================================
# HTTP CLIENTE -> SERVIDOR FASTAPI
# ============================================================

def build_request(
    url: str,
    *,
    method: str = "GET",
    data: bytes | None = None,
    headers: dict | None = None,
) -> urllib.request.Request:
    final_headers = {
        "User-Agent": f"DigitalSignagePlayer/{PLAYER_VERSION}",
    }

    if DEVICE_TOKEN:
        final_headers["Authorization"] = f"Bearer {DEVICE_TOKEN}"

    if headers:
        final_headers.update(headers)

    return urllib.request.Request(
        url,
        data=data,
        headers=final_headers,
        method=method,
    )


def fetch_json(url: str) -> dict:
    request = build_request(url)

    with urllib.request.urlopen(
        request,
        timeout=REQUEST_TIMEOUT,
    ) as response:
        raw = response.read()

    data = json.loads(raw.decode("utf-8"))

    if not isinstance(data, dict):
        raise RuntimeError("Resposta JSON inválida")

    return data


def post_json(url: str, payload: dict) -> dict | None:
    body = json.dumps(
        payload,
        ensure_ascii=False,
    ).encode("utf-8")

    request = build_request(
        url,
        method="POST",
        data=body,
        headers={"Content-Type": "application/json"},
    )

    with urllib.request.urlopen(
        request,
        timeout=REQUEST_TIMEOUT,
    ) as response:
        raw = response.read()

    if not raw:
        return None

    data = json.loads(raw.decode("utf-8"))
    return data if isinstance(data, dict) else None


# ============================================================
# CACHE
# ============================================================

def media_relative_path(server_url: str) -> str | None:
    try:
        parsed = urllib.parse.urlparse(server_url)
    except Exception:
        return None

    path = urllib.parse.unquote(parsed.path or "")

    if not path.startswith("/media/"):
        return None

    relative = path[len("/media/"):].lstrip("/")

    if not relative:
        return None

    candidate = Path(relative)

    if any(part in {"", ".", ".."} for part in candidate.parts):
        return None

    return candidate.as_posix()


def local_path_for_server_url(server_url: str) -> Path | None:
    relative = media_relative_path(server_url)

    if not relative:
        return None

    root = MEDIA_DIR.resolve()
    target = (MEDIA_DIR / relative).resolve()

    if target != root and root not in target.parents:
        return None

    target.parent.mkdir(parents=True, exist_ok=True)
    return target


def local_browser_url(server_relative_url: str) -> str:
    relative = media_relative_path(server_relative_url)

    if not relative:
        return ""

    return "/media/" + urllib.parse.quote(
        relative,
        safe="/._-~",
    )


def absolute_server_url(relative_url: str) -> str:
    return urllib.parse.urljoin(
        SERVER_BASE + "/",
        relative_url,
    )


def validate_cached_resource(server_relative_url: str) -> bool:
    path = local_path_for_server_url(server_relative_url)

    if path is None:
        return False

    try:
        return path.is_file() and path.stat().st_size > 0
    except OSError:
        return False


def download_resource(server_relative_url: str) -> bool:
    local_path = local_path_for_server_url(
        server_relative_url
    )

    if local_path is None:
        print(f"[CACHE] URL inválida: {server_relative_url}")
        return False

    if validate_cached_resource(server_relative_url):
        return True

    remote_url = absolute_server_url(
        server_relative_url
    )

    temp_path = Path(str(local_path) + ".part")

    for attempt in range(1, DOWNLOAD_RETRIES + 1):
        try:
            ensure_free_space()

            if temp_path.exists():
                temp_path.unlink()

            request = build_request(remote_url)
            bytes_written = 0

            with urllib.request.urlopen(
                request,
                timeout=DOWNLOAD_TIMEOUT,
            ) as response:
                expected_header = response.headers.get(
                    "Content-Length"
                )

                expected_length = (
                    int(expected_header)
                    if expected_header
                    and expected_header.isdigit()
                    else None
                )

                with temp_path.open("wb") as output:
                    while True:
                        chunk = response.read(
                            STREAM_CHUNK_SIZE
                        )

                        if not chunk:
                            break

                        output.write(chunk)
                        bytes_written += len(chunk)

            if bytes_written <= 0:
                raise RuntimeError("Download vazio")

            if (
                expected_length is not None
                and bytes_written != expected_length
            ):
                raise RuntimeError(
                    f"Download incompleto: "
                    f"esperado={expected_length}, "
                    f"recebido={bytes_written}"
                )

            os.replace(temp_path, local_path)

            print(
                f"[CACHE] OK · {server_relative_url} · "
                f"{bytes_written / (1024 * 1024):.1f} MB"
            )

            return True

        except Exception as exc:
            try:
                if temp_path.exists():
                    temp_path.unlink()
            except OSError:
                pass

            if attempt >= DOWNLOAD_RETRIES:
                print(
                    f"[CACHE] FALHA · {server_relative_url} · "
                    f"{exc}"
                )
                return False

            delay = RETRY_BASE_DELAY * (
                2 ** (attempt - 1)
            )

            print(
                f"[CACHE] Tentativa {attempt} falhou · "
                f"retry={delay:.1f}s · {exc}"
            )

            time.sleep(delay)

    return False


def collect_urls(data: object) -> set[str]:
    urls: set[str] = set()

    if not isinstance(data, dict):
        return urls

    playlist = data.get("playlist")

    if isinstance(playlist, list):
        for item in playlist:
            if not isinstance(item, dict):
                continue

            content = item.get("content")

            if not isinstance(content, dict):
                continue

            url = content.get("url")

            if (
                isinstance(url, str)
                and url.startswith("/media/")
            ):
                urls.add(url)

            pages = content.get("pages")

            if isinstance(pages, list):
                for page in pages:
                    if (
                        isinstance(page, str)
                        and page.startswith("/media/")
                    ):
                        urls.add(page)

    resources = data.get("resources")

    if isinstance(resources, list):
        for resource in resources:
            if (
                isinstance(resource, str)
                and resource.startswith("/media/")
            ):
                urls.add(resource)

    return urls


# ============================================================
# CONTEÚDO WEB (somente exibição)
# A lista de origens permitidas vem da playlist sincronizada, que o servidor
# já validou contra DS_WEB_ALLOWED_ORIGINS. Se DS_WEB_ALLOWED_ORIGINS também
# estiver no player.env, ela restringe ainda mais.
# ============================================================

def web_origin(url) -> str:
    if not isinstance(url, str) or len(url) > 2048 or any(ord(c) < 33 for c in url) or "\\" in url:
        raise ValueError("URL web inválida")
    parsed = urllib.parse.urlsplit(url)
    if (parsed.scheme not in {"http", "https"} or not parsed.hostname
            or parsed.username or parsed.password or parsed.fragment):
        raise ValueError("URL web exige HTTP(S), sem credenciais nem fragmento")
    host = parsed.hostname.encode("idna").decode("ascii").lower()
    if any(c not in "abcdefghijklmnopqrstuvwxyz0123456789.-" for c in host):
        raise ValueError("Host web inválido")
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    return f"{parsed.scheme}://{host}:{port}"


def device_web_restriction() -> set[str] | None:
    values = [v.strip() for v in os.getenv("DS_WEB_ALLOWED_ORIGINS", "").split(",") if v.strip()]
    return {web_origin(v) for v in values} if values else None


def state_web_items(state) -> dict:
    """{web_url: timeout} dos itens web da playlist local."""
    items = {}
    playlist = state.get("playlist") if isinstance(state, dict) else None
    for item in playlist if isinstance(playlist, list) else []:
        content = item.get("content") if isinstance(item, dict) else None
        if isinstance(content, dict) and content.get("content_type") == "web":
            items[content.get("web_url")] = content.get("web_timeout") or 10
    return items


def allowed_web_origins(state) -> set[str]:
    origins = set()
    for url in state_web_items(state):
        try:
            origins.add(web_origin(url))
        except ValueError:
            continue
    restriction = device_web_restriction()
    return origins if restriction is None else origins & restriction


def frame_policy(state) -> str:
    return ("frame-src " + (" ".join(sorted(allowed_web_origins(state))) or "'none'")
            + "; object-src 'none'; base-uri 'none'")


def web_probe(url: str, timeout: float, allowed: set[str]) -> dict:
    """Verifica se a página pode ser exibida. Sem proxy e sem credenciais do dispositivo."""
    if web_origin(url) not in allowed:
        return {"status": "blocked"}

    class Redirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            if web_origin(newurl) not in allowed:
                raise ValueError("redirect para origem não permitida")
            return super().redirect_request(req, fp, code, msg, headers, newurl)

    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), Redirect())
    try:
        request = urllib.request.Request(url, headers={"User-Agent": "DigitalSignageWebProbe/1"})
        with opener.open(request, timeout=timeout) as response:
            if response.headers.get("X-Frame-Options", "").lower() in {"deny", "sameorigin"}:
                return {"status": "blocked"}
            for directive in response.headers.get("Content-Security-Policy", "").lower().split(";"):
                words = directive.split()
                if words and words[0] == "frame-ancestors" and "*" not in words[1:]:
                    return {"status": "blocked"}
            return {"status": "accessible", "url": response.url}
    except Exception:
        return {"status": "unavailable"}


served_web_origins: set[str] = set()
# Origens que o navegador iniciado por último vai receber na CSP ao carregar a
# página. Sem isso, um Firefox lento para abrir (Raspberry Pi: > 10 s) era
# reiniciado a cada sincronização antes de pedir a página: ciclo sem fim.
browser_started_web_origins: set[str] = set()


def remember_browser_web_origins() -> None:
    """Registra as origens da playlist atual para o navegador prestes a iniciar."""
    with state_lock:
        state = json.loads(json.dumps(current_state)) if current_state else {}
    browser_started_web_origins.clear()
    browser_started_web_origins.update(allowed_web_origins(state))


def rewrite_urls_to_local(data: dict) -> dict:
    cloned = json.loads(
        json.dumps(data, ensure_ascii=False)
    )

    playlist = cloned.get("playlist")

    if not isinstance(playlist, list):
        return cloned

    for item in playlist:
        if not isinstance(item, dict):
            continue

        content = item.get("content")

        if not isinstance(content, dict):
            continue

        if content.get("content_type") == "web":
            web_origin(content.get("web_url"))  # URL inválida: sync falha e mantém a anterior

        url = content.get("url")

        if (
            isinstance(url, str)
            and url.startswith("/media/")
        ):
            content["url"] = local_browser_url(url)

        pages = content.get("pages")

        if isinstance(pages, list):
            content["pages"] = [
                local_browser_url(page)
                if isinstance(page, str)
                and page.startswith("/media/")
                else page
                for page in pages
            ]

    return cloned


def _fsync_dir(path: Path) -> None:
    if os.name != "posix":
        return
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def save_state(data: dict) -> None:
    """tmp no mesmo diretório -> fsync -> replace -> fsync(dir)."""
    payload = dict(data)
    payload["state_schema"] = STATE_SCHEMA
    payload["state_min_reader"] = STATE_MIN_READER
    payload["state_writer"] = PLAYER_VERSION

    temp = STATE_FILE.with_name(f".state.json.tmp-{os.getpid()}")

    with open(temp, "w", encoding="utf-8") as stream:
        json.dump(payload, stream, ensure_ascii=False, indent=2)
        stream.flush()
        os.fsync(stream.fileno())

    os.replace(temp, STATE_FILE)
    _fsync_dir(STATE_FILE.parent)


def state_compatibility(data: dict) -> str:
    """'ok' | 'legacy' | 'unsupported'.

    Arquivos sem schema (3.2.1) são aceitos como legado. Um arquivo escrito
    por um runtime mais novo só é usado se ele declarar que leitores deste
    schema conseguem interpretá-lo (state_min_reader).
    """
    schema = data.get("state_schema")
    if schema is None:
        return "legacy"
    minimum = data.get("state_min_reader", schema)
    if type(schema) is not int or type(minimum) is not int or schema < 1 or minimum < 1:
        return "unsupported"
    return "ok" if minimum <= STATE_SCHEMA else "unsupported"


def load_state() -> dict | None:
    if not STATE_FILE.exists():
        return None

    try:
        data = json.loads(
            STATE_FILE.read_text(encoding="utf-8")
        )
    except Exception as exc:
        print(f"[STATE] Estado inválido: {exc}")
        return None

    if not isinstance(data, dict):
        return None

    if state_compatibility(data) == "unsupported":
        # Nunca interpretar nem sobrescrever às cegas: o arquivo é preservado
        # ao lado e o estado é reconstruído na próxima sincronização.
        aside = STATE_FILE.with_name(
            f"state.json.unsupported-{data.get('state_schema')!s:.12}"
        )
        try:
            if not aside.exists():
                os.replace(STATE_FILE, aside)
        except OSError:
            pass
        print("[STATE] schema não suportado; estado preservado e ignorado")
        return None

    return data


def cleanup_orphan_cache(resources: list[str]) -> int:
    expected: set[Path] = set()

    for resource in resources:
        path = local_path_for_server_url(resource)

        if path is not None:
            expected.add(path.resolve())

    cutoff = now_ts() - (
        CACHE_RETENTION_HOURS * 3600
    )

    removed = 0

    for path in MEDIA_DIR.rglob("*"):
        if (
            not path.is_file()
            or path.name.endswith(".part")
        ):
            continue

        try:
            if path.resolve() in expected:
                continue

            if path.stat().st_mtime > cutoff:
                continue

            path.unlink()
            removed += 1

        except OSError:
            pass

    return removed


def compute_sync_fingerprint(
    player_data: dict,
    resources: list[str],
) -> str:
    payload = {
        "revision": player_data.get("revision"),
        "playlist_id": player_data.get("playlist_id"),
        "source": player_data.get("source"),
        "schedule_id": player_data.get("schedule_id"),
        "resources": resources,
    }

    raw = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
    ).encode("utf-8")

    return hashlib.sha256(raw).hexdigest()[:20]


# ============================================================
# SINCRONIZAÇÃO
# ============================================================

def sync_once() -> bool:
    global current_state
    global last_sync_ok
    global last_sync_at
    global last_error
    global last_sync_fingerprint
    global sync_in_progress

    with state_lock:
        sync_in_progress = True

    try:
        ensure_free_space()

        player_url = (
            f"{SERVER_BASE}/api/player/"
            f"{urllib.parse.quote(TV_ID)}"
        )

        manifest_url = (
            f"{SERVER_BASE}/api/player/"
            f"{urllib.parse.quote(TV_ID)}"
            f"/cache-manifest"
        )

        player_data = fetch_json(player_url)
        manifest_data = fetch_json(manifest_url)

        all_urls = (
            collect_urls(player_data)
            | collect_urls(manifest_data)
        )

        resources = sorted(all_urls)

        missing = [
            resource
            for resource in resources
            if not validate_cached_resource(resource)
        ]

        failed: list[str] = []

        for resource in missing:
            if not download_resource(resource):
                failed.append(resource)

        if failed:
            raise RuntimeError(
                f"{len(failed)} recurso(s) falharam; "
                "mantendo versão anterior"
            )

        local_state = rewrite_urls_to_local(
            player_data
        )

        sync_time = now_ts()

        fingerprint = compute_sync_fingerprint(
            player_data,
            resources,
        )

        local_state.update({
            "tv_id": TV_ID,
            "player_version": PLAYER_VERSION,
            "server_base": SERVER_BASE,
            "cached_resources": len(resources),
            "sync_ok": True,
            "sync_at": sync_time,
            "sync_fingerprint": fingerprint,
        })

        local_state.update(cache_stats())
        local_state.update(disk_stats())

        # A nova playlist só entra em produção depois
        # de TODO o conteúdo estar disponível localmente.
        save_state(local_state)

        with state_lock:
            current_state = local_state
            last_sync_ok = True
            last_sync_at = sync_time
            last_error = ""
            last_sync_fingerprint = fingerprint

        removed = cleanup_orphan_cache(resources)

        # A página carregada só pode embutir as origens da sua própria CSP:
        # um site novo na playlist exige recarregar o navegador.
        new_origins = (allowed_web_origins(local_state) - served_web_origins
                       - browser_started_web_origins)
        if new_origins and browser_running():
            restart_browser("nova origem web: " + ", ".join(sorted(new_origins)))

        print(
            f"[SYNC] OK · revision={player_data.get('revision')} "
            f"· recursos={len(resources)} "
            f"· baixados={len(missing)} "
            f"· removidos={removed}"
        )

        return True

    except Exception as exc:
        with state_lock:
            last_sync_ok = False
            last_error = str(exc)

        print(
            "[SYNC] Offline/erro · "
            f"mantendo última versão válida · {exc}"
        )

        return False

    finally:
        with state_lock:
            sync_in_progress = False


# ============================================================
# CHROMIUM
# ============================================================

def signage_chromium_pids() -> list[int]:
    pids: list[int] = []

    proc_root = Path("/proc")

    if not proc_root.exists():
        return pids

    for entry in proc_root.iterdir():
        if not entry.name.isdigit():
            continue

        try:
            raw = (entry / "cmdline").read_bytes()

            cmdline = raw.replace(
                b"\x00",
                b" ",
            ).decode(
                "utf-8",
                errors="ignore",
            )

        except (OSError, PermissionError):
            continue

        lowered = cmdline.lower()

        if (
            ("firefox" in lowered or "chromium" in lowered)
            and BROWSER_URL in cmdline
        ):
            pids.append(int(entry.name))

    return sorted(set(pids))


def browser_running() -> bool:
    return bool(signage_chromium_pids())


def gui_status() -> dict:
    """Disponibilidade de sessão gráfica, sem depender dela para o HTTP."""
    runtime = Path(os.getenv("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}")
    wayland = bool(os.getenv("WAYLAND_DISPLAY")) or any(runtime.glob("wayland-[0-9]*"))
    display = os.getenv("DISPLAY", ":0")
    x_socket = Path("/tmp/.X11-unix") / ("X" + display.split(":")[-1].split(".")[0]) if ":" in display else None
    x11 = bool(x_socket and x_socket.exists())
    kind, executable = browser_executable()
    return {
        "available": bool((wayland or x11) and executable),
        "wayland": wayland,
        "x11": x11,
        "browser": kind,
        "browser_path": executable or "",
    }


def gui_available() -> bool:
    return gui_status()["available"]


def chromium_executable() -> str | None:
    return (
        shutil.which("chromium")
        or shutil.which("chromium-browser")
    )


def firefox_executable() -> str | None:
    return shutil.which("firefox-esr") or shutil.which("firefox")


def browser_executable() -> tuple[str, str | None]:
    """(tipo, caminho). Firefox por padrão; DS_BROWSER=chromium inverte a preferência."""
    order = ("chromium", "firefox") if PREFERRED_BROWSER == "chromium" else ("firefox", "chromium")
    for kind in order:
        path = firefox_executable() if kind == "firefox" else chromium_executable()
        if path:
            return kind, path
    return order[0], None


def write_firefox_prefs() -> None:
    """Perfil dedicado de kiosk: autoplay liberado, sem primeira execução nem restauração."""
    FIREFOX_PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    prefs = {
        "media.autoplay.default": 0,
        "media.autoplay.blocking_policy": 0,
        "media.hardware-video-decoding.enabled": not DISABLE_HW_VIDEO_DECODE,
        "browser.shell.checkDefaultBrowser": False,
        "browser.startup.homepage_override.mstone": "ignore",
        "browser.aboutwelcome.enabled": False,
        "trailhead.firstrun.didSeeAboutWelcome": True,
        "browser.sessionstore.resume_from_crash": False,
        "browser.sessionstore.max_resumed_crashes": 0,
        "toolkit.startup.max_resumed_crashes": -1,
        "browser.tabs.warnOnClose": False,
        "dom.disable_beforeunload": True,
        "datareporting.policy.dataSubmissionEnabled": False,
        "toolkit.telemetry.reportingpolicy.firstRun": False,
        "app.update.auto": False,
        "extensions.pocket.enabled": False,
        "browser.translations.automaticallyPopup": False,
    }
    lines = [f"user_pref({json.dumps(k)}, {json.dumps(v)});" for k, v in prefs.items()]
    (FIREFOX_PROFILE_DIR / "user.js").write_text("\n".join(lines) + "\n", encoding="utf-8")


def browser_command(kind: str, executable: str) -> list[str]:
    if kind == "firefox":
        write_firefox_prefs()
        return [executable, "--kiosk", "--no-remote", "--new-instance",
                "--profile", str(FIREFOX_PROFILE_DIR), BROWSER_URL]
    BROWSER_PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    cleanup_browser_caches()
    command = [
        executable,
        "--kiosk",
        "--noerrdialogs",
        "--disable-infobars",
        "--disable-session-crashed-bubble",
        "--autoplay-policy=no-user-gesture-required",
        "--no-first-run",
        "--no-default-browser-check",
        "--password-store=basic",
        "--disable-background-networking",
        "--disable-sync",
        "--disable-features=TranslateUI",
        f"--user-data-dir={BROWSER_PROFILE_DIR}",
    ]
    if wayland_available():
        command.append("--ozone-platform=wayland")
    if DISABLE_HW_VIDEO_DECODE:
        command.append("--disable-accelerated-video-decode")
    command.extend(["--enable-logging=stderr", "--log-level=1", BROWSER_URL])
    return command


def wayland_available() -> bool:
    runtime = Path(
        f"/run/user/{os.getuid()}"
    )

    return (
        bool(os.getenv("WAYLAND_DISPLAY"))
        or os.getenv("XDG_SESSION_TYPE", "").lower()
        == "wayland"
        or (runtime / "wayland-0").exists()
    )


def cleanup_browser_caches() -> None:
    # Mantém cookies/configurações do perfil, mas remove caches gráficos.
    for name in (
        "GPUCache",
        "ShaderCache",
        "GrShaderCache",
        "DawnCache",
    ):
        path = BROWSER_PROFILE_DIR / name

        if path.exists():
            try:
                shutil.rmtree(
                    path,
                    ignore_errors=True,
                )
            except OSError:
                pass


def stop_signage_chromium() -> None:
    pids = signage_chromium_pids()

    for pid in pids:
        try:
            os.kill(pid, signal.SIGTERM)
        except (
            ProcessLookupError,
            PermissionError,
            OSError,
        ):
            pass

    deadline = time.time() + 3

    while (
        signage_chromium_pids()
        and time.time() < deadline
    ):
        time.sleep(0.2)

    for pid in signage_chromium_pids():
        try:
            os.kill(pid, signal.SIGKILL)
        except (
            ProcessLookupError,
            PermissionError,
            OSError,
        ):
            pass


def reset_video_watch() -> None:
    global video_watch_key
    global video_watch_last_position
    global video_watch_last_progress_at

    video_watch_key = None
    video_watch_last_position = None
    video_watch_last_progress_at = None


def start_chromium(reason: str) -> bool:
    global browser_last_start_at
    global browser_last_restart_reason
    global browser_restart_count

    kind, executable = browser_executable()

    if not executable:
        browser_last_restart_reason = (
            "Navegador não encontrado (firefox-esr/firefox/chromium)"
        )
        return False

    env = os.environ.copy()
    env.setdefault("DISPLAY", ":0")

    runtime_dir = Path(
        f"/run/user/{os.getuid()}"
    )

    if runtime_dir.exists():
        env.setdefault(
            "XDG_RUNTIME_DIR",
            str(runtime_dir),
        )

        bus = runtime_dir / "bus"

        if bus.exists():
            env.setdefault(
                "DBUS_SESSION_BUS_ADDRESS",
                f"unix:path={bus}",
            )

        if not env.get("WAYLAND_DISPLAY"):
            sockets = sorted(runtime_dir.glob("wayland-[0-9]*"))
            sockets = [s for s in sockets if not s.name.endswith(".lock")]
            if sockets:  # labwc usa wayland-0; Wayfire, wayland-1
                env["WAYLAND_DISPLAY"] = sockets[0].name

    if env.get("WAYLAND_DISPLAY") and kind == "firefox":
        env["MOZ_ENABLE_WAYLAND"] = "1"

    command = browser_command(kind, executable)

    try:
        with CHROMIUM_LOG.open(
            "a",
            encoding="utf-8",
            buffering=1,
        ) as log_handle:

            log_handle.write(
                "\n"
                + "=" * 72
                + "\n"
                + f"Browser start ({kind}): "
                + time.strftime("%Y-%m-%d %H:%M:%S")
                + "\n"
                + f"reason={reason}\n"
                + f"hw_video_decode="
                + (
                    "off"
                    if DISABLE_HW_VIDEO_DECODE
                    else "on"
                )
                + "\n"
                + "COMMAND: "
                + " ".join(command)
                + "\n"
            )

            subprocess.Popen(
                command,
                cwd=str(BASE_DIR),
                env=env,
                stdout=log_handle,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )

        browser_last_start_at = now_ts()
        browser_last_restart_reason = reason
        browser_restart_count += 1

        reset_video_watch()

        print(
            f"[BROWSER] iniciado · motivo={reason} "
            f"· restart={browser_restart_count}"
        )

        return True

    except Exception as exc:
        browser_last_restart_reason = (
            f"Falha ao iniciar: {exc}"
        )

        print(
            f"[BROWSER] falha ao iniciar · {exc}"
        )

        return False


def restart_browser(reason: str) -> None:
    global video_watch_last_reason

    video_watch_last_reason = reason

    print(
        f"[WATCHDOG] reiniciando Chromium · {reason}"
    )

    stop_signage_chromium()

    time.sleep(2)

    remember_browser_web_origins()

    start_chromium(
        f"watchdog: {reason}"
    )


def ensure_chromium() -> None:
    """
    Watchdog do navegador e da reprodução.

    Casos tratados:
    - Chromium morreu;
    - página parou de enviar telemetria;
    - mídia ficou presa em loading;
    - vídeo continua 'playing', mas currentTime não avança;
    - vídeo fica pausado inesperadamente.
    """

    global video_watch_key
    global video_watch_last_position
    global video_watch_last_progress_at

    now = now_ts()

    if not gui_available():
        # Sem HDMI/sessão gráfica: o HTTP local e a sincronização seguem
        # funcionando; o navegador só é iniciado quando houver GUI.
        reset_video_watch()
        return

    if not browser_running():
        remember_browser_web_origins()
        start_chromium("processo ausente")
        return

    grace_origin = (
        browser_last_start_at
        or watchdog_started_at
    )

    if (
        now - grace_origin
        < BROWSER_BOOT_GRACE_SECONDS
    ):
        return

    with state_lock:
        state = (
            json.loads(json.dumps(current_state))
            if current_state
            else {}
        )

        live = (
            json.loads(json.dumps(playback_state))
            if playback_state
            else {}
        )

    playlist = (
        state.get("playlist")
        if isinstance(state, dict)
        else None
    )

    if not isinstance(playlist, list) or not playlist:
        reset_video_watch()
        return

    reported_at = safe_float(
        live.get("reported_at"),
        0,
    ) or 0

    if (
        not reported_at
        or now - reported_at
        > BROWSER_TELEMETRY_TIMEOUT
    ):
        restart_browser(
            "telemetria parada"
        )
        return

    render_state = str(
        live.get("render_state")
        or ""
    ).lower()

    item_started_at = safe_float(
        live.get("item_started_at"),
        None,
    )

    if (
        render_state == "loading"
        and item_started_at
        and now - item_started_at
        > MEDIA_LOADING_TIMEOUT
    ):
        restart_browser(
            "mídia presa em loading"
        )
        return

    content_type = str(
        live.get("content_type")
        or ""
    ).lower()

    if content_type != "video":
        reset_video_watch()
        return

    playback_status = str(
        live.get("playback_state")
        or ""
    ).lower()

    position = safe_float(
        live.get("playback_position"),
        None,
    )

    if position is None:
        return

    key = (
        live.get("browser_session"),
        live.get("item_id"),
        live.get("current_index"),
    )

    if key != video_watch_key:
        video_watch_key = key
        video_watch_last_position = position
        video_watch_last_progress_at = now
        return

    if video_watch_last_position is None:
        video_watch_last_position = position
        video_watch_last_progress_at = now
        return

    # Novo loop/seek para trás.
    if position < video_watch_last_position - 1:
        video_watch_last_position = position
        video_watch_last_progress_at = now
        return

    if (
        position
        >= video_watch_last_position
        + VIDEO_MIN_PROGRESS_SECONDS
    ):
        video_watch_last_position = position
        video_watch_last_progress_at = now
        return

    if video_watch_last_progress_at is None:
        video_watch_last_progress_at = now
        return

    no_progress_for = (
        now - video_watch_last_progress_at
    )

    # Em kiosk, um vídeo visível não deve ficar pausado sozinho.
    if (
        playback_status == "paused"
        and render_state == "visible"
        and no_progress_for >= 12
    ):
        restart_browser(
            f"vídeo pausado sem motivo "
            f"· posição={position:.2f}s"
        )
        return

    if (
        playback_status == "playing"
        and no_progress_for
        >= VIDEO_NO_PROGRESS_TIMEOUT
    ):
        event = str(
            live.get("video_event")
            or ""
        )

        ready = live.get(
            "video_ready_state"
        )

        network = live.get(
            "video_network_state"
        )

        restart_browser(
            f"vídeo sem progresso por "
            f"{no_progress_for:.1f}s "
            f"· posição={position:.2f}s "
            f"· evento={event} "
            f"· ready={ready} "
            f"· network={network}"
        )



# ============================================================
# TELEMETRIA AVANÇADA
# ============================================================

def read_first_line(path: str) -> str:
    try:
        return Path(path).read_text(encoding="utf-8", errors="ignore").splitlines()[0].strip()
    except Exception:
        return ""


def os_version_text() -> str:
    try:
        data = Path("/etc/os-release").read_text(encoding="utf-8", errors="ignore")
        values = {}
        for line in data.splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                values[k] = v.strip().strip('"')
        return values.get("PRETTY_NAME") or platform.platform()
    except Exception:
        return platform.platform()


def uptime_seconds() -> float | None:
    try:
        return float(read_first_line("/proc/uptime").split()[0])
    except Exception:
        return None


def memory_percent() -> float | None:
    try:
        raw = Path("/proc/meminfo").read_text(encoding="utf-8", errors="ignore")
        data = {}
        for line in raw.splitlines():
            parts = line.replace(":", "").split()
            if len(parts) >= 2:
                data[parts[0]] = float(parts[1])
        total = data.get("MemTotal")
        available = data.get("MemAvailable")
        if total and available is not None:
            return round((total - available) / total * 100, 1)
    except Exception:
        return None
    return None


def cpu_percent() -> float | None:
    try:
        load1 = os.getloadavg()[0]
        cpus = os.cpu_count() or 1
        return round(min(100.0, max(0.0, load1 / cpus * 100.0)), 1)
    except Exception:
        return None


def temperature_c() -> float | None:
    for path in ["/sys/class/thermal/thermal_zone0/temp", "/sys/class/hwmon/hwmon0/temp1_input"]:
        try:
            raw = float(read_first_line(path))
            if raw > 1000:
                raw /= 1000.0
            return round(raw, 1)
        except Exception:
            continue
    return None


def default_network_interface() -> str:
    try:
        for line in Path("/proc/net/route").read_text().splitlines()[1:]:
            parts = line.split()
            if len(parts) >= 2 and parts[1] == "00000000":
                return parts[0]
    except Exception:
        pass
    return ""


def wifi_signal() -> str:
    try:
        raw = Path("/proc/net/wireless").read_text(encoding="utf-8", errors="ignore")
        for line in raw.splitlines()[2:]:
            if ":" in line:
                iface, rest = line.split(":", 1)
                vals = rest.split()
                if len(vals) >= 3:
                    return f"{iface.strip()} {vals[2].strip('.')} dBm"
    except Exception:
        pass
    return ""


def network_watchdog_state() -> dict:
    try:
        data = json.loads(NETWORK_WATCHDOG_STATE.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return {
                "network_watchdog_status": data.get("status", "unknown"),
                "network_watchdog_failures": data.get("failures", 0),
                "network_watchdog_last_action": data.get("last_action", ""),
                "network_watchdog_last_ok_at": data.get("last_ok_at"),
            }
    except Exception:
        pass
    return {
        "network_watchdog_status": "unknown",
        "network_watchdog_failures": 0,
        "network_watchdog_last_action": "",
        "network_watchdog_last_ok_at": None,
    }


def advanced_telemetry() -> dict:
    iface = default_network_interface()
    return {
        "hostname": socket.gethostname(),
        "os_version": os_version_text(),
        "uptime_seconds": uptime_seconds(),
        "cpu_percent": cpu_percent(),
        "memory_percent": memory_percent(),
        "temperature_c": temperature_c(),
        "network_interface": iface,
        "network_type": "wifi" if iface.startswith(("wl", "wlan")) else ("ethernet" if iface else "unknown"),
        "wifi_signal": wifi_signal(),
        "browser_restart_count": browser_restart_count,
        "last_recovery_reason": browser_last_restart_reason,
        "hw_video_decode": not DISABLE_HW_VIDEO_DECODE,
        **network_watchdog_state(),
    }


# ============================================================
# COMANDOS REMOTOS
# ============================================================

def ack_command(command_id: int, status: str, progress: int = 0, message: str = "", result: dict | None = None) -> None:
    try:
        post_json(
            f"{SERVER_BASE}/api/player/{urllib.parse.quote(TV_ID)}/commands/{command_id}/ack",
            {"status": status, "progress": int(progress), "message": message, "result": result or {}},
        )
    except Exception as exc:
        print(f"[COMMAND] Falha ao confirmar comando {command_id}: {exc}")


def fetch_commands() -> list[dict]:
    try:
        data = fetch_json(f"{SERVER_BASE}/api/player/{urllib.parse.quote(TV_ID)}/commands")
        commands = data.get("commands", [])
        return commands if isinstance(commands, list) else []
    except Exception as exc:
        print(f"[COMMAND] não foi possível consultar comandos · {exc}")
        return []


def execute_command(command: dict) -> None:
    command_id = int(command.get("id") or 0)
    name = str(command.get("command") or "")
    args = command.get("args") if isinstance(command.get("args"), dict) else {}
    if not command_id or not name:
        return
    if name in ROOT_COMMANDS:
        # Atendido pelo updater root, que consulta o servidor diretamente.
        return
    print(f"[COMMAND] executando #{command_id}: {name}")
    ack_command(command_id, "running", 5, "Comando recebido pelo player")
    try:
        if name == "sync_now":
            ok = sync_once()
            ack_command(command_id, "done" if ok else "failed", 100, "Sincronização concluída" if ok else last_error)
        elif name == "restart_browser":
            restart_browser("Comando remoto do painel")
            ack_command(command_id, "done", 100, "Chromium reiniciado")
        elif name == "clear_cache":
            removed_parts = 0
            for path in MEDIA_DIR.rglob("*.part"):
                try:
                    path.unlink(); removed_parts += 1
                except OSError:
                    pass
            ack_command(command_id, "done", 100, f"Cache temporário limpo; {removed_parts} arquivo(s) .part removidos")
        elif name == "diagnose":
            payload = PlayerHandler._health_payload_static()
            payload.update(advanced_telemetry())
            ack_command(command_id, "done", 100, "Diagnóstico coletado", payload)
        elif name == "restart_player":
            ack_command(command_id, "done", 100, "Player será reiniciado")
            request_restart("comando restart_player")
        else:
            ack_command(command_id, "failed", 100, f"Comando desconhecido: {name}")
    except Exception as exc:
        ack_command(command_id, "failed", 100, str(exc))


def command_worker_tick() -> None:
    for command in fetch_commands():
        execute_command(command)

# ============================================================
# HEARTBEAT
# ============================================================

def send_heartbeat() -> None:
    with state_lock:
        state = (
            json.loads(json.dumps(current_state))
            if current_state
            else {}
        )

        live = (
            json.loads(json.dumps(playback_state))
            if playback_state
            else {}
        )

        syncing = sync_in_progress
        sync_ok = last_sync_ok
        sync_error = last_error
        sync_at = last_sync_at

    live_age = (
        now_ts()
        - (safe_float(
            live.get("reported_at"),
            0,
        ) or 0)
    )

    live_fresh = (
        bool(live)
        and live_age <= 20
    )

    content = {}

    if live_fresh:
        content = {
            "id": live.get("content_id"),
            "name": live.get(
                "content_name",
                "",
            ),
        }

    payload = {
        "tv_id": TV_ID,
        "current_playlist_id": (
            state.get("playlist_id")
            if isinstance(state, dict)
            else None
        ),
        "current_playlist_version": (
            state.get("published_version")
            if isinstance(state, dict)
            else None
        ),
        "current_content_id": (
            content.get("id")
            if isinstance(content, dict)
            else None
        ),
        "current_content_name": (
            content.get("name", "")
            if isinstance(content, dict)
            else ""
        ),
        "current_content_type": (
            live.get("content_type", "")
            if live_fresh
            else ""
        ),
        "current_item_id": (
            live.get("item_id")
            if live_fresh
            else None
        ),
        "current_item_position": (
            live.get("item_position")
            if live_fresh
            else None
        ),
        "playback_position": (
            live.get("playback_position")
            if live_fresh
            else None
        ),
        "playback_duration": (
            live.get("playback_duration")
            if live_fresh
            else None
        ),
        "playback_state": (
            live.get(
                "playback_state",
                "unknown",
            )
            if live_fresh
            else "unknown"
        ),
        "playback_updated_at": (
            live.get("reported_at")
            if live_fresh
            else None
        ),
        "browser_running": browser_running(),
        "player_version": PLAYER_VERSION,
        "capabilities": list(PLAYER_CAPABILITIES),
        # Exigidos pelo gate de compatibilidade do servidor (release_command_args).
        "architecture": platform.machine().lower(),
        "python_version": f"{sys.version_info[0]}.{sys.version_info[1]}",
        "ab_managed": AB_MANAGED,
        "ab_release": RELEASE_DIR.name,
        "gui_available": gui_available(),
        "sync_status": (
            "syncing"
            if syncing
            else (
                "ok"
                if sync_ok
                else "offline"
            )
        ),
        "last_sync_at": sync_at,
        "last_error": (
            sync_error[:1000]
            if sync_error
            else ""
        ),
        **advanced_telemetry(),
        **cache_stats(),
        **disk_stats(),
    }

    try:
        post_json(
            f"{SERVER_BASE}/api/tv/heartbeat",
            payload,
        )

    except Exception as exc:
        print(
            f"[HEARTBEAT] servidor indisponível · {exc}"
        )


# ============================================================
# WORKER
# ============================================================

def read_pointer() -> str:
    """Lê apenas o próprio symlink (nunca um caminho através dele)."""
    try:
        return str(os.readlink(CURRENT_LINK))
    except OSError:
        return ""


def release_changed() -> bool:
    """True quando current aponta para outra release concreta.

    Leitura vazia/ilegível não dispara reinício (o motor root é quem decide
    e repara o ponteiro); só um alvo válido e diferente dispara.
    """
    if not AB_MANAGED:
        return False
    target = read_pointer()
    return bool(target) and target.startswith("releases/") and target != f"releases/{RELEASE_DIR.name}"


def request_restart(reason: str) -> None:
    """Encerra o processo de forma controlada; systemd (Restart=always) reinicia."""
    global release_restart_reason
    with state_lock:
        if release_restart_reason:
            return
        release_restart_reason = reason
    print(f"[RELEASE] reinício controlado · {reason}")
    stop_event.set()
    server = http_server
    if server is not None:
        threading.Thread(target=server.shutdown, daemon=True).start()


def check_release() -> None:
    if release_changed():
        request_restart(f"current -> {read_pointer()} (em execução: {RELEASE_DIR.name})")


def background_worker() -> None:
    global worker_ticks
    global worker_last_error

    steps = (
        ("release", RELEASE_CHECK_INTERVAL, check_release),
        ("browser", BROWSER_CHECK_INTERVAL, ensure_chromium),
        ("sync", SYNC_INTERVAL, sync_once),
        ("heartbeat", HEARTBEAT_INTERVAL, send_heartbeat),
        ("commands", COMMAND_INTERVAL, command_worker_tick),
    )
    due = {name: 0.0 for name, _, _ in steps}

    while not stop_event.is_set():
        now = now_ts()

        for name, interval, action in steps:
            if stop_event.is_set():
                break
            if now >= due[name]:
                try:
                    action()
                except Exception as exc:  # uma etapa nunca derruba o worker
                    worker_last_error = f"{name}: {exc}"[:500]
                    print(f"[WORKER] {worker_last_error}")
                due[name] = now_ts() + interval

        worker_ticks += 1
        stop_event.wait(0.5)


# ============================================================
# SERVIDOR HTTP LOCAL
# ============================================================

def guess_content_type(suffix: str) -> str:
    return {
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".png": "image/png",
        ".webp": "image/webp",
        ".gif": "image/gif",
        ".mp4": "video/mp4",
        ".json": "application/json",
        ".html": "text/html; charset=utf-8",
    }.get(
        suffix.lower(),
        "application/octet-stream",
    )


def health_sections(live: dict) -> dict:
    """Seções separadas de /health: HTTP, GUI, reprodução, release e autoverificação.

    O updater root usa release/self_check numa sonda própria (junto com
    systemd e /proc); a GUI e a reprodução são informadas, não exigidas.
    """
    reported_at = safe_float(live.get("reported_at"), 0) or 0
    fresh = bool(live) and now_ts() - reported_at <= BROWSER_TELEMETRY_TIMEOUT
    with state_lock:
        restart_reason = release_restart_reason
    worker_alive = any(t.name == "ds-worker" and t.is_alive() for t in threading.enumerate())
    return {
        "http": {"ok": True, "host": LOCAL_HOST, "port": LOCAL_PORT},
        "gui": dict(gui_status(), browser_running=browser_running()),
        "playback_status": {
            "fresh": fresh,
            "state": str(live.get("playback_state") or "unknown") if fresh else "unknown",
            "render_state": str(live.get("render_state") or "") if fresh else "",
            "reported_at": reported_at or None,
        },
        "release": {
            "version": PLAYER_VERSION,
            "capabilities": list(PLAYER_CAPABILITIES),
            "release_dir": str(RELEASE_DIR),
            "ab_managed": AB_MANAGED,
            "pointer_at_start": POINTER_AT_START,
            "pointer_now": read_pointer(),
            "restart_pending": bool(restart_reason),
            "restart_reason": restart_reason,
        },
        "self_check": {
            "ok": worker_alive and not restart_reason and HTML_BYTES is not None,
            "worker_alive": worker_alive,
            "worker_ticks": worker_ticks,
            "worker_last_error": worker_last_error,
            "invocation_id": os.getenv("INVOCATION_ID", ""),
            "pid": os.getpid(),
        },
    }


class PlayerHandler(BaseHTTPRequestHandler):

    @staticmethod
    def _health_payload_static() -> dict:
        with state_lock:
            state = (json.loads(json.dumps(current_state)) if current_state else {})
            live = (json.loads(json.dumps(playback_state)) if playback_state else {})
        payload = {
            "status": "ok",
            "tv_id": TV_ID,
            "player_version": PLAYER_VERSION,
            "sync_ok": last_sync_ok,
            "sync_in_progress": sync_in_progress,
            "last_sync_at": last_sync_at,
            "last_error": last_error,
            "sync_fingerprint": last_sync_fingerprint,
            "playback": live,
            "browser_running": browser_running(),
            "browser_last_start_at": browser_last_start_at,
            "browser_last_restart_reason": browser_last_restart_reason,
            "browser_restart_count": browser_restart_count,
            "server_base": SERVER_BASE,
            "token_configured": bool(DEVICE_TOKEN),
        }
        payload.update(cache_stats())
        payload.update(disk_stats())
        return payload

    server_version = (
        f"DigitalSignageLocalPlayer/"
        f"{PLAYER_VERSION}"
    )

    def _common_headers(
        self,
        content_type: str,
        content_length: int | None = None,
    ) -> None:
        if content_type.startswith("text/html"):
            with state_lock:
                state = json.loads(json.dumps(current_state)) if current_state else {}
            served_web_origins.clear()  # reflete a CSP da última página entregue
            served_web_origins.update(allowed_web_origins(state))
            self.send_header("Content-Security-Policy", frame_policy(state))
            self.send_header("Referrer-Policy", "no-referrer")

        self.send_header(
            "Content-Type",
            content_type,
        )

        self.send_header(
            "Cache-Control",
            "no-store",
        )

        self.send_header(
            "X-Content-Type-Options",
            "nosniff",
        )

        if content_length is not None:
            self.send_header(
                "Content-Length",
                str(content_length),
            )

    def _send_bytes(
        self,
        body: bytes,
        status: int = 200,
        content_type: str = (
            "text/plain; charset=utf-8"
        ),
    ) -> None:
        self.send_response(status)

        self._common_headers(
            content_type,
            len(body),
        )

        self.end_headers()

        if self.command != "HEAD":
            try:
                self.wfile.write(body)
            except (
                BrokenPipeError,
                ConnectionResetError,
            ):
                pass

    def _resolve_media_path(
        self,
        request_path: str,
    ) -> Path | None:
        relative = urllib.parse.unquote(
            request_path[len("/media/"):]
        ).lstrip("/")

        root = MEDIA_DIR.resolve()
        candidate = (
            MEDIA_DIR / relative
        ).resolve()

        if (
            candidate != root
            and root not in candidate.parents
        ):
            return None

        return candidate

    def _serve_media_file(
        self,
        candidate: Path,
    ) -> None:
        if (
            not candidate.exists()
            or not candidate.is_file()
        ):
            self._send_bytes(
                b"Arquivo nao encontrado",
                404,
            )
            return

        try:
            file_size = candidate.stat().st_size
        except OSError:
            self._send_bytes(
                b"Erro ao acessar arquivo",
                500,
            )
            return

        content_type = guess_content_type(
            candidate.suffix
        )

        range_header = self.headers.get(
            "Range"
        )

        if (
            range_header
            and range_header.startswith("bytes=")
        ):
            try:
                range_spec = (
                    range_header[len("bytes="):]
                    .split(",", 1)[0]
                    .strip()
                )

                start_text, end_text = (
                    range_spec.split("-", 1)
                )

                if start_text:
                    start = int(start_text)
                    end = (
                        int(end_text)
                        if end_text
                        else file_size - 1
                    )
                else:
                    suffix_length = int(end_text)
                    start = max(
                        0,
                        file_size - suffix_length,
                    )
                    end = file_size - 1

                if (
                    start < 0
                    or start >= file_size
                    or end < start
                ):
                    raise ValueError(
                        "Range inválido"
                    )

                end = min(
                    end,
                    file_size - 1,
                )

                length = end - start + 1

                self.send_response(206)
                self.send_header(
                    "Content-Type",
                    content_type,
                )
                self.send_header(
                    "Accept-Ranges",
                    "bytes",
                )
                self.send_header(
                    "Content-Range",
                    f"bytes {start}-{end}/{file_size}",
                )
                self.send_header(
                    "Content-Length",
                    str(length),
                )
                self.send_header(
                    "Cache-Control",
                    "no-store",
                )
                self.end_headers()

                if self.command == "HEAD":
                    return

                with candidate.open("rb") as source:
                    source.seek(start)
                    remaining = length

                    while remaining > 0:
                        chunk = source.read(
                            min(
                                STREAM_CHUNK_SIZE,
                                remaining,
                            )
                        )

                        if not chunk:
                            break

                        self.wfile.write(chunk)
                        remaining -= len(chunk)

                return

            except (
                BrokenPipeError,
                ConnectionResetError,
            ):
                return

            except Exception:
                self.send_response(416)
                self.send_header(
                    "Content-Range",
                    f"bytes */{file_size}",
                )
                self.send_header(
                    "Content-Length",
                    "0",
                )
                self.end_headers()
                return

        self.send_response(200)
        self.send_header(
            "Content-Type",
            content_type,
        )
        self.send_header(
            "Accept-Ranges",
            "bytes",
        )
        self.send_header(
            "Content-Length",
            str(file_size),
        )
        self.send_header(
            "Cache-Control",
            "no-store",
        )
        self.end_headers()

        if self.command == "HEAD":
            return

        try:
            with candidate.open("rb") as source:
                while True:
                    chunk = source.read(
                        STREAM_CHUNK_SIZE
                    )

                    if not chunk:
                        break

                    self.wfile.write(chunk)

        except (
            BrokenPipeError,
            ConnectionResetError,
        ):
            pass

    def _health_payload(self) -> dict:
        with state_lock:
            live = (
                json.loads(
                    json.dumps(playback_state)
                )
                if playback_state
                else {}
            )

            state = (
                json.loads(
                    json.dumps(current_state)
                )
                if current_state
                else {}
            )

        payload = {
            "status": "ok",
            "tv_id": TV_ID,
            "player_version": PLAYER_VERSION,
            "capabilities": list(PLAYER_CAPABILITIES),
            "server_base": SERVER_BASE,
            "sync_ok": last_sync_ok,
            "sync_in_progress": sync_in_progress,
            "last_sync_at": last_sync_at,
            "last_error": last_error,
            "sync_fingerprint": (
                last_sync_fingerprint
            ),
            "playlist_id": (
                state.get("playlist_id")
                if isinstance(state, dict)
                else None
            ),
            "playlist_revision": (
                state.get("revision")
                if isinstance(state, dict)
                else None
            ),
            "playback": live,
            "browser_running": browser_running(),
            "browser_pids": (
                signage_chromium_pids()
            ),
            "browser_last_start_at": (
                browser_last_start_at
            ),
            "browser_last_restart_reason": (
                browser_last_restart_reason
            ),
            "browser_restart_count": (
                browser_restart_count
            ),
            "hw_video_decode": (
                "disabled"
                if DISABLE_HW_VIDEO_DECODE
                else "enabled"
            ),
            "video_watchdog": {
                "key": video_watch_key,
                "last_position": (
                    video_watch_last_position
                ),
                "last_progress_at": (
                    video_watch_last_progress_at
                ),
                "last_reason": (
                    video_watch_last_reason
                ),
            },
            "chromium_log": str(CHROMIUM_LOG),
        }

        payload.update(cache_stats())
        payload.update(disk_stats())
        payload.update(health_sections(live))

        return payload

    def _handle_get_or_head(self) -> None:
        parsed = urllib.parse.urlparse(
            self.path
        )

        path = parsed.path

        if path == "/web-probe":
            # Só URLs presentes na playlist local; nunca um destino arbitrário.
            url = urllib.parse.parse_qs(parsed.query).get("url", [""])[0]
            with state_lock:
                state = json.loads(json.dumps(current_state)) if current_state else {}
            permitted = state_web_items(state)
            if url not in permitted:
                self._send_bytes(b"{}", 403, "application/json")
                return
            try:
                timeout = max(1.0, min(60.0, float(permitted[url] or 10)))
            except (TypeError, ValueError):
                timeout = 10.0
            result = web_probe(url, timeout, allowed_web_origins(state))
            self._send_bytes(json.dumps(result).encode("utf-8"), 200, "application/json")
            return

        if path in {"/", "/index.html"}:
            # Conteúdo lido uma vez da release resolvida (nunca via current/).
            if HTML_BYTES is None:
                self._send_bytes(
                    b"player_local.html ausente",
                    500,
                )
                return

            self._send_bytes(
                HTML_BYTES,
                200,
                "text/html; charset=utf-8",
            )
            return

        if path == "/state":
            state = load_state()

            if state is None:
                state = {
                    "tv_id": TV_ID,
                    "playlist": [],
                    "sync_ok": False,
                }

            body = json.dumps(
                state,
                ensure_ascii=False,
            ).encode("utf-8")

            self._send_bytes(
                body,
                200,
                "application/json; charset=utf-8",
            )
            return

        if path == "/health":
            body = json.dumps(
                self._health_payload(),
                ensure_ascii=False,
            ).encode("utf-8")

            self._send_bytes(
                body,
                200,
                "application/json; charset=utf-8",
            )
            return

        if path.startswith("/media/"):
            candidate = self._resolve_media_path(
                path
            )

            if candidate is None:
                self._send_bytes(
                    b"Caminho invalido",
                    400,
                )
                return

            self._serve_media_file(candidate)
            return

        if path == "/favicon.ico":
            self._send_bytes(b"", 204)
            return

        self._send_bytes(
            b"Not Found",
            404,
        )

    def do_GET(self) -> None:
        self._handle_get_or_head()

    def do_HEAD(self) -> None:
        self._handle_get_or_head()

    def do_POST(self) -> None:
        global playback_state

        path = urllib.parse.urlparse(
            self.path
        ).path

        if path != "/playback":
            self._send_bytes(
                b"Not Found",
                404,
            )
            return

        try:
            length = int(
                self.headers.get(
                    "Content-Length"
                )
                or 0
            )

            if (
                length <= 0
                or length > 64 * 1024
            ):
                raise ValueError(
                    "Payload inválido"
                )

            raw = self.rfile.read(length)

            data = json.loads(
                raw.decode("utf-8")
            )

            if not isinstance(data, dict):
                raise ValueError(
                    "JSON inválido"
                )

            clean = {
                "browser_session": str(
                    data.get("browser_session")
                    or ""
                )[:100],
                "content_id": (
                    data.get("content_id")
                ),
                "content_name": str(
                    data.get("content_name")
                    or ""
                )[:500],
                "content_type": str(
                    data.get("content_type")
                    or ""
                )[:50],
                "item_id": data.get("item_id"),
                "item_position": (
                    data.get("item_position")
                ),
                "current_index": (
                    data.get("current_index")
                ),
                "item_started_at": (
                    data.get("item_started_at")
                ),
                "render_state": str(
                    data.get("render_state")
                    or ""
                )[:50],
                "playback_position": (
                    data.get("playback_position")
                ),
                "playback_duration": (
                    data.get("playback_duration")
                ),
                "playback_state": str(
                    data.get("playback_state")
                    or "unknown"
                )[:50],
                "video_ready_state": (
                    data.get("video_ready_state")
                ),
                "video_network_state": (
                    data.get("video_network_state")
                ),
                "video_event": str(
                    data.get("video_event")
                    or ""
                )[:100],
                "video_error": str(
                    data.get("video_error")
                    or ""
                )[:500],
                "video_play_error": str(
                    data.get("video_play_error")
                    or ""
                )[:500],
                "reported_at": now_ts(),
            }

            with state_lock:
                playback_state = clean

            body = json.dumps({
                "status": "ok"
            }).encode("utf-8")

            self._send_bytes(
                body,
                200,
                "application/json; charset=utf-8",
            )

        except Exception as exc:
            body = json.dumps({
                "status": "error",
                "message": str(exc),
            }).encode("utf-8")

            self._send_bytes(
                body,
                400,
                "application/json; charset=utf-8",
            )

    def log_message(
        self,
        fmt: str,
        *args,
    ) -> None:
        # Evita milhares de linhas por causa de Range requests.
        path = urllib.parse.urlparse(
            self.path
        ).path

        if path.startswith("/media/"):
            return

        print(
            f"[LOCAL] {self.address_string()} "
            f"- {fmt % args}"
        )


# ============================================================
# MAIN
# ============================================================

def prepare_runtime() -> None:
    """Diretórios de dados, cwd na release concreta e HTML em memória."""
    global HTML_BYTES
    global POINTER_AT_START

    for directory in (DATA_DIR, MEDIA_DIR, LOG_DIR):
        directory.mkdir(parents=True, exist_ok=True)

    os.chdir(RELEASE_DIR)  # a sonda root confere /proc/<pid>/cwd
    POINTER_AT_START = read_pointer()

    try:
        HTML_BYTES = HTML_FILE.read_bytes()
    except OSError as exc:
        HTML_BYTES = None
        print(f"[RELEASE] player_local.html ilegível: {exc}")


def main() -> None:
    global current_state
    global last_sync_at
    global last_sync_fingerprint
    global http_server

    prepare_runtime()

    print("=" * 72)
    print("Digital Signage - Player Local v3")
    print(f"TV: {TV_ID}")
    print(f"Versão: {PLAYER_VERSION}")
    print(f"Servidor: {SERVER_BASE}")
    print(
        f"Player local: "
        f"http://{LOCAL_HOST}:{LOCAL_PORT}"
    )
    print(f"Cache: {MEDIA_DIR}")
    print(
        "HW video decode: "
        + (
            "DESATIVADO"
            if DISABLE_HW_VIDEO_DECODE
            else "ATIVADO"
        )
    )
    print(
        f"Perfil Chromium: "
        f"{BROWSER_PROFILE_DIR}"
    )
    print(
        f"Log Chromium: {CHROMIUM_LOG}"
    )
    print("=" * 72)

    cleanup_stale_parts()

    current_state = load_state()

    if isinstance(current_state, dict):
        sync_at = current_state.get(
            "sync_at"
        )

        if isinstance(
            sync_at,
            (int, float),
        ):
            last_sync_at = float(sync_at)

        fingerprint = current_state.get(
            "sync_fingerprint"
        )

        if isinstance(
            fingerprint,
            str,
        ):
            last_sync_fingerprint = (
                fingerprint
            )

    # Primeiro fazemos o bind da porta local. Assim o Chromium nunca
    # é iniciado antes de 127.0.0.1:8765 estar pronto para responder.
    # O HTTP local sobe sempre, com ou sem GUI/HDMI.
    server = ThreadingHTTPServer(
        (LOCAL_HOST, LOCAL_PORT),
        PlayerHandler,
    )
    http_server = server

    worker = threading.Thread(
        target=background_worker,
        name="ds-worker",
        daemon=True,
    )

    worker.start()

    try:
        server.serve_forever()

    except KeyboardInterrupt:
        print("\nEncerrando player...")

    finally:
        stop_event.set()
        stop_signage_chromium()
        server.server_close()
        worker.join(timeout=5)


if __name__ == "__main__":
    main()
