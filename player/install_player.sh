#!/usr/bin/env bash
set -euo pipefail

SERVER=""
TV_ID=""
CODE=""
WIFI_SSID=""
WIFI_PASS=""
DISABLE_HW="1"
TARGET_PLAYER_USER="${DS_PLAYER_USER:-}"
ADOPT_LEGACY="0"

usage() {
  cat <<'USAGE'
Digital Signage - Instalador/Provisionador

Uso:
  install_player.sh --server http://servidor:8000 --tv-id TV01 --code XXXX-YYYY

Opções adicionais:
  --wifi-ssid NOME       Configura/reforça Wi-Fi via NetworkManager, quando disponível.
  --wifi-pass SENHA      Evite usar em histórico; se omitida, o script pede de forma oculta.
  --enable-hw-video      Habilita decodificação de vídeo por hardware.
  --adopt-legacy        Explicit administrative migration without a previous catalog.
  --player-user USUARIO  Instala o player para outro usuário local (ex.: arvedi).
USAGE
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --server) SERVER="${2:-}"; shift 2 ;;
    --tv-id) TV_ID="${2:-}"; shift 2 ;;
    --code) CODE="${2:-}"; shift 2 ;;
    --wifi-ssid) WIFI_SSID="${2:-}"; shift 2 ;;
    --wifi-pass) WIFI_PASS="${2:-}"; shift 2 ;;
    --enable-hw-video) DISABLE_HW="0"; shift ;;
    --adopt-legacy) ADOPT_LEGACY="1"; shift ;;
    --player-user) TARGET_PLAYER_USER="${2:-}"; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Opção desconhecida: $1" >&2; usage; exit 2 ;;
  esac
done

SERVER="${SERVER%/}"
TV_ID="$(printf '%s' "$TV_ID" | tr '[:lower:]' '[:upper:]')"

[[ -n "$SERVER" && -n "$TV_ID" && -n "$CODE" ]] || { usage; exit 2; }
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
trap 'rm -rf "$TMP"' EXIT

log(){ printf '\n[Digital Signage] %s\n' "$*"; }

log "Provisionando $TV_ID em $SERVER para o usuário $PLAYER_USER"
SERVER_HEALTH="$TMP/server-health.json"
curl -fsS "$SERVER/health" -o "$SERVER_HEALTH"
SERVER_VERSION=$(python3 - "$SERVER_HEALTH" <<'PYHEALTH'
import json,sys
p=json.load(open(sys.argv[1]))
if p.get('status') != 'ok' or not p.get('app_version'):
    raise SystemExit('Server health/version unavailable')
print(p['app_version'])
PYHEALTH
)
PROVISION_JSON="$TMP/provision.json"
HTTP_CODE=$(curl -sS -o "$PROVISION_JSON" -w '%{http_code}' \
  -X POST "$SERVER/api/player/provision" \
  -H 'Content-Type: application/json' \
  --data "$(python3 - "$TV_ID" "$CODE" <<'PY'
import json,sys
print(json.dumps({'tv_id':sys.argv[1],'code':sys.argv[2]}))
PY
)")

if [[ "$HTTP_CODE" != "200" ]]; then
  echo "Provisionamento falhou (HTTP $HTTP_CODE):" >&2
  cat "$PROVISION_JSON" >&2 || true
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
curl -f --retry 3 --retry-delay 2 \
  -H "Authorization: Bearer $TOKEN" \
  "$DOWNLOAD_URL" -o "$PACKAGE"

ACTUAL_SHA=$(python3 - "$PACKAGE" <<'PY'
import hashlib,sys
h=hashlib.sha256()
with open(sys.argv[1],'rb') as f:
    for c in iter(lambda:f.read(1024*1024),b''): h.update(c)
print(h.hexdigest())
PY
)
[[ "${ACTUAL_SHA,,}" == "${SHA256,,}" ]] || { echo "SHA-256 inválido." >&2; exit 1; }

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
DS_LOCAL_HOST=127.0.0.1
DS_LOCAL_PORT=8765
DS_DISABLE_HW_VIDEO_DECODE=$DISABLE_HW
DS_NETWORK_RECOVERY_AFTER_FAILURES=3
DS_NETWORK_REBOOT_AFTER_FAILURES=15
DS_NETWORK_REBOOT_COOLDOWN_SECONDS=3600
ENV
chmod 600 "$ENV_TMP"

log "Installing validated release transaction"
DEPLOY_ARGS=(deploy --package "$PACKAGE" --sha256 "$SHA256" --version "$VERSION"
  --user "$PLAYER_USER" --server-version "$SERVER_VERSION" --env-file "$ENV_TMP")
if [[ "$ADOPT_LEGACY" == "1" ]]; then
  DEPLOY_ARGS+=(--adopt-legacy)
fi
as_root python3 "$ENGINE" "${DEPLOY_ARGS[@]}"
log "Files, services and release health verified."
log "Transaction backup: /var/backups/digital-signage-player"

log "Configurando reconexão automática de rede"
if command -v nmcli >/dev/null 2>&1; then
  as_root nmcli networking on >/dev/null 2>&1 || true
  if [[ -n "$WIFI_SSID" ]]; then
    if [[ -z "$WIFI_PASS" ]]; then
      read -r -s -p "Senha do Wi-Fi $WIFI_SSID: " WIFI_PASS; echo
    fi
    as_root nmcli device wifi connect "$WIFI_SSID" password "$WIFI_PASS" || true
  fi
  ACTIVE_CONN=$(nmcli -t -f NAME,TYPE connection show --active 2>/dev/null | awk -F: '$2=="802-11-wireless" || $2=="wifi" {print $1; exit}')
  if [[ -n "$ACTIVE_CONN" ]]; then
    as_root nmcli connection modify "$ACTIVE_CONN" connection.autoconnect yes connection.autoconnect-retries 0 || true
  fi
elif command -v wpa_cli >/dev/null 2>&1; then
  IFACE=$(ip route show default 2>/dev/null | awk '/default/ {for(i=1;i<=NF;i++) if($i=="dev") print $(i+1)}' | head -1)
  [[ -n "$IFACE" ]] && as_root wpa_cli -i "$IFACE" reconnect >/dev/null 2>&1 || true
fi
