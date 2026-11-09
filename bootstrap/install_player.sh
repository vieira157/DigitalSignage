#!/usr/bin/env bash
set -Eeuo pipefail

SERVER=""
TV_ID=""
CODE=""
DISABLE_HW="1"
TARGET_PLAYER_USER="${DS_PLAYER_USER:-}"
ADOPT_LEGACY="0"
LAB_HTTP="0"
TRUST_KEY="/etc/digital-signage/player-release-public.pem"

usage() {
  cat <<'USAGE'
Digital Signage - Instalador/Provisionador

Uso:
  install_player.sh --server https://servidor --tv-id TV01 --player-user arvedi
  O código de provisionamento será solicitado de forma oculta.

Opções adicionais:
  --lab-http            HTTP somente com DS_ENVIRONMENT=lab e servidor explicitamente habilitado.
  --enable-hw-video      Habilita decodificação de vídeo por hardware.
  --adopt-legacy        Explicit administrative migration without a previous catalog.
  --player-user USUARIO  Instala o player para outro usuário local (ex.: arvedi).
USAGE
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --server) SERVER="${2:-}"; shift 2 ;;
    --lab-http) LAB_HTTP="1"; shift ;;
    --tv-id) TV_ID="${2:-}"; shift 2 ;;
    --code) echo "Informe o código no prompt oculto, nunca por argumento --code." >&2; exit 2 ;;
    --wifi-ssid|--wifi-pass) echo "Configure a rede na preparação administrativa antes de instalar." >&2; exit 2 ;;
    --enable-hw-video) DISABLE_HW="0"; shift ;;
    --adopt-legacy) ADOPT_LEGACY="1"; shift ;;
    --player-user) TARGET_PLAYER_USER="${2:-}"; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Opção desconhecida: $1" >&2; usage; exit 2 ;;
  esac
done

if [[ "$LAB_HTTP" == "1" && "${DS_ENVIRONMENT:-production}" != "lab" ]]; then
  echo "Modo HTTP de laboratório recusado: exige DS_ENVIRONMENT=lab; proibido em produção." >&2
  exit 1
fi

SERVER="${SERVER%/}"
TV_ID="$(printf '%s' "$TV_ID" | tr '[:lower:]' '[:upper:]')"

[[ -n "$SERVER" && -n "$TV_ID" ]] || { usage; exit 2; }
command -v python3 >/dev/null || { echo "python3 é obrigatório." >&2; exit 1; }
command -v curl >/dev/null || { echo "curl é obrigatório." >&2; exit 1; }

PLAYER_USER="${TARGET_PLAYER_USER:-${SUDO_USER:-$(id -un)}}"
if ! getent passwd "$PLAYER_USER" >/dev/null 2>&1; then
  echo "Usuário local não existe: $PLAYER_USER" >&2
  exit 1
fi
PLAYER_GROUP="$(id -gn "$PLAYER_USER" 2>/dev/null || echo "$PLAYER_USER")"
USER_HOME="$(getent passwd "$PLAYER_USER" | cut -d: -f6)"
[[ -n "$USER_HOME" ]] || { echo "Home não encontrado para $PLAYER_USER" >&2; exit 1; }
PLAYER_HOME="$USER_HOME/DigitalSignagePlayer"

as_root() {
  if [[ "$(id -u)" -eq 0 ]]; then
    "$@"
  else
    sudo "$@"
  fi
}
if [[ -f "$PLAYER_HOME/local_player.py" || -f "$PLAYER_HOME/player.env" ]]; then
  echo "Existing Player/configuration: no reprovisioning performed. Use player_release.py deploy --adopt-legacy with an approved local package to preserve the existing token." >&2
  exit 1
fi
umask 077
TMP="$(mktemp -d)"
PHASE="INSTALL_PREFLIGHT"
finish() {
  result=$?
  trap - EXIT
  if [[ "$result" != 0 ]]; then
    echo "$PHASE: tentativa interrompida. Não reutilize código consumido; consulte o estado no painel e preserve o journal." >&2
    if [[ -f "$TMP/auth-header" ]]; then
      printf '{"state":"failed","error":"%s"}' "$PHASE" > "$TMP/install-status.json"
      curl -fsS --max-time 5 -X POST "$SERVER/api/player/$TV_ID/installation" -H "@$TMP/auth-header" -H 'Content-Type: application/json' --data-binary "@$TMP/install-status.json" >/dev/null 2>&1 || true
    fi
  fi
  rm -rf "$TMP"
  exit "$result"
}
trap finish EXIT

log(){ printf '\n[Digital Signage] %s\n' "$*"; }

case "$SERVER" in
  https://*) ;;
  http://*) [[ "$LAB_HTTP" == "1" ]] || { echo "Use HTTPS ou habilite explicitamente --lab-http em laboratório." >&2; exit 1; } ;;
  *) echo "Servidor deve usar HTTP(S)." >&2; exit 1 ;;
esac
python3 - "$SERVER" <<'PYBASE'
import sys
from urllib.parse import urlsplit
value=sys.argv[1]
p=urlsplit(value)
if not p.hostname or p.username or p.password or p.query or p.fragment or p.path or any(ord(c)<33 for c in value) or '\\' in value:
    raise SystemExit('Invalid server origin')
_ = p.port
PYBASE
WEB_ORIGINS=$(python3 - <<'PYWEB'
import os
from urllib.parse import urlsplit
values=[]
for value in os.environ.get('DS_WEB_ALLOWED_ORIGINS','').split(','):
    value=value.strip()
    if not value: continue
    parsed=urlsplit(value)
    if (parsed.scheme not in {'http','https'} or not parsed.hostname or parsed.username or parsed.password
            or parsed.path not in {'','/'} or parsed.query or parsed.fragment
            or any(c not in 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789.-:/' for c in value)):
        raise SystemExit('WEB_POLICY: informe somente origens HTTP(S) explícitas em DS_WEB_ALLOWED_ORIGINS')
    _=parsed.port
    values.append(value.rstrip('/'))
print(','.join(values))
PYWEB
)
if [[ "$LAB_HTTP" == "1" || "$SERVER" == https://* ]]; then
  # Establish local trust before contacting HTTP or executing downloaded code.
  command -v openssl >/dev/null || { echo "OpenSSL obrigatório." >&2; exit 1; }
  python3 - "$TRUST_KEY" <<'PYTRUST'
from pathlib import Path
import sys
key=Path(sys.argv[1])
for path in (key, *key.parents):
    info=path.lstat()
    if path.is_symlink() or info.st_uid != 0 or info.st_mode & 0o022:
        raise SystemExit('Trust key/path must be root-owned and not writable by others')
if not key.is_file():
    raise SystemExit('Missing trusted public key')
PYTRUST
fi
as_root python3 - "$PLAYER_USER" "$(getent passwd "$PLAYER_USER" | cut -d: -f3)" <<'PYPREFLIGHT'
# SYS_PREFLIGHT: do not consume a one-time code before bus/graphical checks.
import os,subprocess,sys
from pathlib import Path
user,uid=sys.argv[1:]
prefix=['runuser','-u',user,'--','env','XDG_RUNTIME_DIR=/run/user/'+uid,'DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/'+uid+'/bus']
try:
    system=subprocess.run(['systemctl','show','--property=Version','--value'],check=True,capture_output=True,text=True,timeout=15)
    manager=subprocess.run(prefix+['systemctl','--user','show-environment'],check=True,capture_output=True,text=True,timeout=15)
    if not system.stdout.strip(): raise ValueError('empty manager')
except Exception:
    raise SystemExit('SYS_MANAGER: manager de sistema/usuário indisponível; abra a sessão gráfica do usuário correto')
env=dict(line.split('=',1) for line in manager.stdout.splitlines() if '=' in line)
graphics=[k+'='+env[k] for k in ('DISPLAY','XAUTHORITY','WAYLAND_DISPLAY','XDG_RUNTIME_DIR') if env.get(k)]
if env.get('DISPLAY'):
    try:
        checked=subprocess.run(prefix+graphics+['xdpyinfo','-display',env['DISPLAY']],capture_output=True,timeout=5)
        if checked.returncode==0: sys.exit(0)
    except Exception: pass
elif env.get('WAYLAND_DISPLAY') and (Path('/run/user')/uid/env['WAYLAND_DISPLAY']).is_socket():
    sys.exit(0)
raise SystemExit('GUI_UNAVAILABLE: importe DISPLAY/XAUTHORITY no manager da sessão gráfica antes de provisionar')
PYPREFLIGHT
PHASE="INSTALL_NETWORK"
SERVER_HEALTH="$TMP/server-health.json"
curl -fsS "$SERVER/health" -o "$SERVER_HEALTH"
SERVER_VERSION=$(python3 - "$SERVER_HEALTH" "$LAB_HTTP" <<'PYHEALTH'
import json,sys,platform
p=json.load(open(sys.argv[1]))
if p.get('status') != 'ok' or not p.get('app_version'):
    raise SystemExit('Server health/version unavailable')
if sys.argv[2]=='1' and p.get('lab_http_enabled') is not True:
    raise SystemExit('Server has not explicitly enabled laboratory HTTP')
print(p['app_version'])
PYHEALTH
)
if [[ -z "$CODE" ]]; then
  read -r -s -p "Código de provisionamento: " CODE; echo
fi
[[ -n "$CODE" ]] || exit 1
printf '%s' "$CODE" > "$TMP/provision-code"
python3 - "$TV_ID" "$TMP/provision-code" "$TMP/request.json" "$LAB_HTTP" <<'PYREQUEST'
import json,sys,platform
from pathlib import Path
Path(sys.argv[3]).write_text(json.dumps({'tv_id':sys.argv[1],'code':Path(sys.argv[2]).read_text(),'lab_http':sys.argv[4]=='1','architecture':platform.machine(),'python_version':platform.python_version()}))
PYREQUEST
unset CODE
log "Provisionando $TV_ID em $SERVER para o usuário $PLAYER_USER"
PROVISION_JSON="$TMP/provision.json"
PHASE="INSTALL_PROVISION"
HTTP_CODE=$(curl -sS -o "$PROVISION_JSON" -w '%{http_code}' \
  -X POST "$SERVER/api/player/provision" \
  -H 'Content-Type: application/json' \
  --data-binary "@$TMP/request.json")

if [[ "$HTTP_CODE" != "200" ]]; then
  case "$HTTP_CODE" in
    401) echo "PROV_CODE: código inválido, expirado ou consumido; gere novo código no painel (HTTP 401)." >&2 ;;
    409) echo "PROV_RELEASE_COMPAT: release recusada ou arquitetura/Python incompatível; verifique o cadastro e a auditoria no painel (HTTP 409)." >&2 ;;
    403) echo "PROV_TRANSPORT: transporte não autorizado; confira modo LAB explícito nos dois lados (HTTP 403)." >&2 ;;
    *) echo "PROV_HTTP: provisionamento falhou (HTTP $HTTP_CODE); consulte o administrador." >&2 ;;
  esac
  exit 1
fi

readarray -t VALUES < <(python3 - "$PROVISION_JSON" <<'PY'
import json,sys
p=json.load(open(sys.argv[1],encoding='utf-8'))
r=p.get('release') or {}
for v in [p.get('device_token',''),r.get('version',''),r.get('url',''),r.get('sha256','')]:
    print(v)
PY
)
TOKEN="${VALUES[0]:-}"
VERSION="${VALUES[1]:-}"
RELEASE_URL="${VALUES[2]:-}"
SHA256="${VALUES[3]:-}"

[[ -n "$TOKEN" ]] || { echo "Servidor não retornou token." >&2; exit 1; }
printf 'Authorization: Bearer %s\n' "$TOKEN" > "$TMP/auth-header"
[[ -n "$VERSION" && -n "$RELEASE_URL" && -n "$SHA256" ]] || {
  echo "O provisionamento foi aceito, mas não há release estável registrada no servidor." >&2
  echo "Cadastre/promova uma release no painel e gere um novo código de provisionamento." >&2
  exit 1
}

case "$RELEASE_URL" in
  http://*|https://*) DOWNLOAD_URL="$RELEASE_URL" ;;
  /*) DOWNLOAD_URL="$SERVER$RELEASE_URL" ;;
  *) DOWNLOAD_URL="$SERVER/$RELEASE_URL" ;;
esac

log "Baixando Player $VERSION"
python3 - "$SERVER" "$DOWNLOAD_URL" <<'PYURL'
import sys
from urllib.parse import urlsplit
a,b=map(urlsplit,sys.argv[1:])
if (a.scheme,a.netloc)!=(b.scheme,b.netloc):
    raise SystemExit('Release URL must belong to configured server')
PYURL

PACKAGE="$TMP/player.zip"
PHASE="INSTALL_NETWORK"
curl -f --retry 3 --retry-delay 2 \
  -H "@$TMP/auth-header" \
  "$DOWNLOAD_URL" -o "$PACKAGE"

PHASE="INSTALL_HASH"
ACTUAL_SHA=$(python3 - "$PACKAGE" <<'PY'
import hashlib,sys
h=hashlib.sha256()
with open(sys.argv[1],'rb') as f:
    for c in iter(lambda:f.read(1024*1024),b''): h.update(c)
print(h.hexdigest())
PY
)
[[ "${ACTUAL_SHA,,}" == "${SHA256,,}" ]] || { echo "SHA-256 inválido." >&2; exit 1; }

SIGNATURE_ARGS=()
if [[ "$LAB_HTTP" == "1" || "$SERVER" == https://* ]]; then
  PHASE="INSTALL_SIGNATURE"
  SIGNATURE="$TMP/release.sig"
  curl -fsS -H "@$TMP/auth-header" "$DOWNLOAD_URL.sig" -o "$SIGNATURE"
  openssl dgst -sha256 -verify "$TRUST_KEY" -signature "$SIGNATURE" "$PACKAGE" >/dev/null
  SIGNATURE_ARGS=(--signature "$SIGNATURE")
fi

# Read only the named engine after checking the archive hash.
ENGINE="$TMP/player_release.py"
python3 - "$PACKAGE" "$TMP" <<'PYENGINE'
from pathlib import Path
import sys, zipfile
with zipfile.ZipFile(sys.argv[1]) as z:
    for name in ('player_release.py', 'player_files.json'):
        if z.namelist().count(name) != 1 or z.getinfo(name).file_size > 1024 * 1024:
            raise SystemExit('Invalid release engine/catalog')
        Path(sys.argv[2], name).write_bytes(z.read(name))
PYENGINE

ENV_TMP="$TMP/player.env"
cat > "$ENV_TMP" <<ENV
DS_SERVER_BASE=$SERVER
DS_TV_ID=$TV_ID
DS_DEVICE_TOKEN=$TOKEN
DS_ENVIRONMENT=${DS_ENVIRONMENT:-production}
DS_LAB_ALLOW_HTTP=$LAB_HTTP
DS_WEB_ALLOWED_ORIGINS=$WEB_ORIGINS
DS_LOCAL_HOST=127.0.0.1
DS_LOCAL_PORT=8765
DS_DISABLE_HW_VIDEO_DECODE=$DISABLE_HW
DS_NETWORK_RECOVERY_AFTER_FAILURES=3
DS_NETWORK_REBOOT_AFTER_FAILURES=15
DS_NETWORK_REBOOT_COOLDOWN_SECONDS=3600
ENV
chmod 600 "$ENV_TMP"

log "Installing validated release transaction"
PHASE="INSTALL_DEPLOY"
DEPLOY_ARGS=(deploy --package "$PACKAGE" --sha256 "$SHA256" --version "$VERSION"
  --user "$PLAYER_USER" --server-version "$SERVER_VERSION" --env-file "$ENV_TMP" "${SIGNATURE_ARGS[@]}")
if [[ "$ADOPT_LEGACY" == "1" ]]; then
  DEPLOY_ARGS+=(--adopt-legacy)
fi
as_root python3 "$ENGINE" "${DEPLOY_ARGS[@]}"
printf '{"state":"installed"}' > "$TMP/install-status.json"
curl -fsS --max-time 5 -X POST "$SERVER/api/player/$TV_ID/installation" -H "@$TMP/auth-header" -H 'Content-Type: application/json' --data-binary "@$TMP/install-status.json" >/dev/null || echo "INSTALL_RECEIPT: instalação concluída; recibo não entregue, confirme heartbeat no painel" >&2
log "Files, services and release health verified."
log "Transaction backup: /var/backups/digital-signage-player"

# Network provisioning belongs to the one-time administrative preparation.
