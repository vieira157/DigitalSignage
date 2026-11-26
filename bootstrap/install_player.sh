#!/usr/bin/env bash
# Digital Signage — instalador do Player A/B (Debian 12 / Raspberry Pi OS Bookworm).
#
# Cria, administrativamente:
#   /opt/ds-player/releases/<versão>/  + current      (root, imutável)
#   /etc/ds-player/player.env                         (root:<usuário> 0640)
#   /etc/ds-player/trust/release-public.pem           (root 0644; chave fornecida pelo administrador)
#   /var/lib/ds-player/updater/                       (root 0700; estado A/B)
#   /var/lib/ds-player/player/                        (<usuário> 0750; cache e state.json)
#   /usr/local/lib/ds-updater/                        (root; updater + motor A/B)
#   units de sistema (ds-updater*.{service,timer}) e de usuário (ds-player*)
#
# Não cria linha em sudoers, não executa nada do pacote como root e não confia
# em chave baixada: a chave pública e a impressão digital SHA-256 vêm do administrador.
set -Eeuo pipefail
umask 022

SERVER=""
TV_ID=""
PLAYER_USER=""
PACKAGE=""
SIGNATURE=""
PUBLIC_KEY=""
KEY_FINGERPRINT=""
TOKEN_FILE=""
LAB_HTTP="0"
INTERNAL_HTTP="0"
TEST_ROOT=""
SOURCE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

usage() {
  cat <<'USAGE'
Digital Signage — instalador do Player A/B

Uso (root):
  install_player.sh --server https://servidor --tv-id TV01 --player-user pi \
      --package player-3.4.0-ab.6.zip --signature player-3.4.0-ab.6.zip.sig \
      --release-public-key release-public.pem --release-key-fingerprint <sha256>

Credencial do dispositivo (uma das opções):
  (padrão)                 código de provisionamento lido em prompt oculto
  --device-token-file F    arquivo root-only com o token já emitido pelo painel

Opções:
  --http                   HTTP interno: somente quando o servidor declara DS_TRANSPORT=http
                           (conferido em /health antes do provisionamento)
  --lab-http               provisionamento por HTTP só em servidor LAB habilitado
  --source DIR             checkout do repositório (padrão: diretório pai deste script)
  --test-root DIR          monta o layout sob DIR sem usuário/chown/systemd (somente testes)
USAGE
}

die() { echo "ERRO: $*" >&2; exit 1; }

while [[ $# -gt 0 ]]; do
  case "$1" in
    --server) SERVER="${2:-}"; shift 2 ;;
    --tv-id) TV_ID="${2:-}"; shift 2 ;;
    --player-user) PLAYER_USER="${2:-}"; shift 2 ;;
    --package) PACKAGE="${2:-}"; shift 2 ;;
    --signature) SIGNATURE="${2:-}"; shift 2 ;;
    --release-public-key) PUBLIC_KEY="${2:-}"; shift 2 ;;
    --release-key-fingerprint) KEY_FINGERPRINT="${2:-}"; shift 2 ;;
    --device-token-file) TOKEN_FILE="${2:-}"; shift 2 ;;
    --lab-http) LAB_HTTP="1"; shift ;;
    --http) INTERNAL_HTTP="1"; shift ;;
    --source) SOURCE_DIR="${2:-}"; shift 2 ;;
    --test-root) TEST_ROOT="${2:-}"; shift 2 ;;
    --code) die "informe o código no prompt oculto, nunca por argumento" ;;
    -h|--help) usage; exit 0 ;;
    *) usage >&2; die "opção desconhecida: $1" ;;
  esac
done

R="${TEST_ROOT%/}"
if [[ -z "$TEST_ROOT" && "$(id -u)" -ne 0 ]]; then die "execute como root"; fi
if [[ -n "$TEST_ROOT" ]]; then
  [[ "$TEST_ROOT" = /* && -d "$TEST_ROOT" ]] || die "--test-root deve ser um diretório absoluto existente"
fi

[[ "$SERVER" =~ ^https?://[A-Za-z0-9.-]+(:[0-9]{1,5})?/?$ ]] || die "--server deve ser scheme://host[:porta]"
SERVER="${SERVER%/}"
[[ "$LAB_HTTP" == "1" && "$INTERNAL_HTTP" == "1" ]] && die "use --http (HTTP interno) ou --lab-http (laboratório), nunca os dois"
case "$SERVER" in
  https://*) [[ "$LAB_HTTP" == "0" && "$INTERNAL_HTTP" == "0" ]] || die "--http/--lab-http exigem servidor http://" ;;
  http://*) [[ "$LAB_HTTP" == "1" || "$INTERNAL_HTTP" == "1" ]] || die "HTTP exige --http (servidor com DS_TRANSPORT=http) ou --lab-http (somente laboratório)" ;;
esac
TV_ID="$(printf '%s' "$TV_ID" | tr '[:lower:]' '[:upper:]')"
[[ "$TV_ID" =~ ^[A-Z0-9][A-Z0-9_.-]{0,63}$ ]] || die "--tv-id inválido"
[[ "$PLAYER_USER" =~ ^[a-z_][a-z0-9_-]{0,31}$ && "$PLAYER_USER" != "root" ]] || die "--player-user inválido"
for f in "$PACKAGE" "$SIGNATURE" "$PUBLIC_KEY"; do [[ -f "$f" && ! -L "$f" ]] || die "arquivo ausente: ${f:-<vazio>}"; done
[[ "$KEY_FINGERPRINT" =~ ^[0-9a-f]{64}$ ]] || die "--release-key-fingerprint deve ser SHA-256 (64 hex) informado pelo administrador"
# Every source file the installer uses (copied as root into /usr/local/lib and /etc/systemd).
SOURCE_FILES=(player/ds_updater.py player/ab/__init__.py player/ab/engine.py player/ab/package.py
              player/ab/signature.py
              player/ab/systemd/system/ds-updater.service player/ab/systemd/system/ds-updater.timer
              player/ab/systemd/system/ds-updater-boot.service
              player/ab/systemd/user/ds-player.service player/ab/systemd/user/ds-player-restart.path
              player/ab/systemd/user/ds-player-restart.service)
for f in "${SOURCE_FILES[@]}"; do
  [[ -f "$SOURCE_DIR/$f" ]] || die "fonte incompleta: $SOURCE_DIR/$f"
done
# Caminhos absolutos e cwd neutro: o Python embutido (stdin) não pode importar
# módulos plantados no diretório corrente.
PACKAGE="$(realpath -e "$PACKAGE")"; SIGNATURE="$(realpath -e "$SIGNATURE")"
PUBLIC_KEY="$(realpath -e "$PUBLIC_KEY")"; SOURCE_DIR="$(realpath -e "$SOURCE_DIR")"
[[ -z "$TOKEN_FILE" ]] || TOKEN_FILE="$(realpath -e "$TOKEN_FILE")"
cd /
command -v python3 >/dev/null || die "python3 ausente"
command -v openssl >/dev/null || die "openssl ausente"
python3 -c 'import sys; sys.exit(sys.version_info < (3, 11))' || die "Python >= 3.11 exigido"
if [[ -z "$TEST_ROOT" ]]; then
  SYSTEMD_VERSION="$(systemctl --version | awk 'NR==1{print $2}')"
  [[ "$SYSTEMD_VERSION" -ge 248 ]] || die "systemd >= 248 exigido (systemctl --user -M); encontrado $SYSTEMD_VERSION"
  id "$PLAYER_USER" >/dev/null 2>&1 || die "usuário $PLAYER_USER inexistente: crie-o (sessão gráfica/autologin) antes de instalar"
fi

# --- 0. Cópia protegida -------------------------------------------------------
# Pacote, assinatura, chave pública e as fontes do updater/units são copiados
# AGORA para um diretório privado do usuário efetivo (root, 0700). Fingerprint,
# assinatura, extração e instalação usam somente essas cópias: os caminhos de
# origem não são relidos depois de verificados (sem TOCTOU entre conferir e usar).
# As fontes não são assinadas; por isso precisam vir de uma árvore que nenhum
# outro usuário possa alterar (ex.: /root/ds-src, extraída do kit conferido).
EFFECTIVE_UID="$(id -u)"
PRIV=""
cleanup() {
  if [[ -n "$PRIV" && -d "$PRIV" && "$(basename -- "$PRIV")" == ds-install.* ]]; then
    rm -rf -- "$PRIV" || echo "AVISO: não foi possível remover $PRIV" >&2
  fi
}
trap cleanup EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM
PRIV="$(mktemp -d "${TMPDIR:-/tmp}/ds-install.XXXXXXXX")" || die "não foi possível criar o diretório protegido"
chmod 0700 "$PRIV"
[[ ! -L "$PRIV" && "$(stat -c '%u %a' -- "$PRIV")" == "$EFFECTIVE_UID 700" ]] || die "diretório protegido inseguro: $PRIV"

# Arquivo e todos os diretórios acima: do usuário efetivo ou de root e sem
# escrita para grupo/outros (diretório com sticky bit, como /tmp, é aceito).
not_writable_by_others() {
  local path="$1" owner perm
  while :; do
    [[ ! -L "$path" ]] || return 1
    read -r owner perm < <(stat -c '%u %a' -- "$path") || return 1
    [[ "$owner" == 0 || "$owner" == "$EFFECTIVE_UID" ]] || return 1
    if (( 8#$perm & 8#022 )); then
      [[ -d "$path" ]] && (( 8#$perm & 8#1000 )) || return 1
    fi
    [[ "$path" == / ]] && return 0
    path="$(dirname -- "$path")"
  done
}
snapshot() {
  cp -P -- "$1" "$2" 2>/dev/null && [[ -f "$2" && ! -L "$2" ]] || die "cópia protegida falhou: $1"
  chmod 0600 "$2"
}
snapshot "$PACKAGE" "$PRIV/package.zip"
snapshot "$SIGNATURE" "$PRIV/package.zip.sig"
snapshot "$PUBLIC_KEY" "$PRIV/release-public.pem"
for f in "${SOURCE_FILES[@]}"; do
  not_writable_by_others "$SOURCE_DIR/$f" \
    || die "fonte $SOURCE_DIR/$f pode ser alterada por outro usuário (dono ou permissões): use uma cópia de root, ex.: /root/ds-src"
  mkdir -p "$PRIV/src/$(dirname -- "$f")"
  snapshot "$SOURCE_DIR/$f" "$PRIV/src/$f"
done
PACKAGE="$PRIV/package.zip"; SIGNATURE="$PRIV/package.zip.sig"
PUBLIC_KEY="$PRIV/release-public.pem"; SOURCE_DIR="$PRIV/src"

# --- 1. Chave pública: confiança administrativa, nunca TOFU -------------------
ACTUAL_FP="$(openssl pkey -pubin -in "$PUBLIC_KEY" -outform DER 2>/dev/null | sha256sum | awk '{print $1}')"
[[ -n "$ACTUAL_FP" && "$ACTUAL_FP" == "$KEY_FINGERPRINT" ]] || die "impressão digital da chave pública não confere (obtida: ${ACTUAL_FP:-inválida})"
openssl dgst -sha256 -verify "$PUBLIC_KEY" -signature "$SIGNATURE" "$PACKAGE" >/dev/null \
  || die "assinatura RSA/SHA-256 do pacote inicial inválida"

# --- 2. Credencial do dispositivo -------------------------------------------
TOKEN=""
if [[ -n "$TOKEN_FILE" ]]; then
  [[ -f "$TOKEN_FILE" && ! -L "$TOKEN_FILE" ]] || die "--device-token-file inválido"
  TOKEN="$(tr -d '[:space:]' < "$TOKEN_FILE")"
else
  if [[ "$LAB_HTTP" == "1" || "$INTERNAL_HTTP" == "1" ]]; then
    # The server must declare the same HTTP mode before any code is typed or sent.
    DS_SERVER="$SERVER" DS_LAB="$LAB_HTTP" python3 -I - <<'PYTRANSPORT' || die "servidor não declara o transporte HTTP solicitado"
import json, os, urllib.request
class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        raise SystemExit("redirect recusado")
with urllib.request.build_opener(NoRedirect()).open(os.environ["DS_SERVER"] + "/health", timeout=30) as response:
    health = json.loads(response.read(1 << 20))
if health.get("status") != "ok":
    raise SystemExit("health indisponível")
if os.environ["DS_LAB"] == "1":
    if health.get("lab_http_enabled") is not True:
        raise SystemExit("servidor não habilitou HTTP de laboratório")
elif health.get("transport") != "http" or health.get("lab_http_enabled") is True:
    raise SystemExit("servidor não declara DS_TRANSPORT=http")
PYTRANSPORT
  fi
  read -rsp "Código de provisionamento: " CODE </dev/tty; echo
  TOKEN="$(DS_SERVER="$SERVER" DS_TV="$TV_ID" DS_CODE="$CODE" DS_LAB="$LAB_HTTP" python3 -I - <<'PYPROV'
import json, os, platform, sys, urllib.request
body = {"tv_id": os.environ["DS_TV"], "code": os.environ["DS_CODE"],
        "architecture": platform.machine().lower(),
        "python_version": "%d.%d" % sys.version_info[:2]}
if os.environ["DS_LAB"] == "1":
    body["lab_http"] = True
class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        raise SystemExit("redirect recusado")
request = urllib.request.Request(os.environ["DS_SERVER"] + "/api/player/provision",
                                 data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json"})
with urllib.request.build_opener(NoRedirect()).open(request, timeout=30) as response:
    print(json.loads(response.read(1 << 20))["device_token"])
PYPROV
)"
  unset CODE
fi
[[ -n "$TOKEN" && ! "$TOKEN" =~ [[:space:]] ]] || die "token do dispositivo ausente"

# --- 3. Diretórios ------------------------------------------------------------
own() { if [[ -z "$TEST_ROOT" ]]; then chown "$1" "$2"; fi; }
mkd() { mkdir -p "$R$1"; chmod "$2" "$R$1"; own "$3" "$R$1"; }
mkd /opt/ds-player 0755 root:root
mkd /opt/ds-player/releases 0755 root:root
mkd /etc/ds-player 0755 root:root
mkd /etc/ds-player/trust 0755 root:root
mkd /var/lib/ds-player 0755 root:root
mkd /var/lib/ds-player/updater 0700 root:root
mkd /var/lib/ds-player/player 0750 "$PLAYER_USER:$PLAYER_USER"
mkd /usr/local/lib/ds-updater 0755 root:root
mkd /usr/local/lib/ds-updater/ab 0755 root:root

put() { install -m "$2" "$1" "$R$3"; own root:root "$R$3"; }
put "$PUBLIC_KEY" 0644 /etc/ds-player/trust/release-public.pem
put "$SOURCE_DIR/player/ds_updater.py" 0644 /usr/local/lib/ds-updater/ds_updater.py
put "$SOURCE_DIR/player/ab/__init__.py" 0644 /usr/local/lib/ds-updater/ab/__init__.py
for m in engine package signature; do
  put "$SOURCE_DIR/player/ab/$m.py" 0644 "/usr/local/lib/ds-updater/ab/$m.py"
done

ENV_TMP="$(mktemp "$R/etc/ds-player/.player.env.XXXXXX")"
{
  echo "DS_SERVER_BASE=$SERVER"
  echo "DS_TV_ID=$TV_ID"
  echo "DS_DEVICE_TOKEN=$TOKEN"
  echo "DS_PLAYER_USER=$PLAYER_USER"
  echo "DS_AB_MAX_ATTEMPTS=3"
  echo "DS_AB_HEALTHY_PROBES=3"
} > "$ENV_TMP"
chmod 0640 "$ENV_TMP"; own "root:$PLAYER_USER" "$ENV_TMP"
mv -f "$ENV_TMP" "$R/etc/ds-player/player.env"
unset TOKEN

# --- 4. Release inicial: extração segura + selo pelo motor A/B -----------------
DS_R="$R" DS_PKG="$PACKAGE" DS_TEST="${TEST_ROOT:+1}" python3 -B -E -s - "$R/usr/local/lib/ds-updater" <<'PYINIT'
import os, secrets, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from ab import engine as ab, package as abpkg
root = os.environ["DS_R"]
layout = ab.Layout(Path(root + "/opt/ds-player"), Path(root + "/var/lib/ds-player/updater"))
work = layout.state_dir / ("install-" + secrets.token_hex(6))
try:
    manifest = abpkg.safe_extract(Path(os.environ["DS_PKG"]), work)
    result = ab.Engine(layout, enforce_root=not os.environ.get("DS_TEST")).install_initial(work)
    print(f"[INSTALL] release inicial {result.active}: {result.outcome}")
finally:
    if work.exists():
        ab._force_rmtree(work)
PYINIT

# --- 5. Units -----------------------------------------------------------------
mkd /etc/systemd/system 0755 root:root
mkd /etc/systemd/user 0755 root:root
for u in ds-updater.service ds-updater.timer ds-updater-boot.service; do
  put "$SOURCE_DIR/player/ab/systemd/system/$u" 0644 "/etc/systemd/system/$u"
done
for u in ds-player.service ds-player-restart.path ds-player-restart.service; do
  sed "s/@PLAYER_USER@/$PLAYER_USER/g" "$SOURCE_DIR/player/ab/systemd/user/$u" > "$R/etc/systemd/user/$u"
  chmod 0644 "$R/etc/systemd/user/$u"; own root:root "$R/etc/systemd/user/$u"
done

if [[ -n "$TEST_ROOT" ]]; then
  echo "[INSTALL] --test-root: usuário, ownership, linger e systemd não foram alterados"
  exit 0
fi

systemctl daemon-reload
systemctl enable ds-updater-boot.service ds-updater.timer
# Habilita para o usuário sem depender de um user manager em execução;
# ConditionUser impede execução para outros usuários.
systemctl --global enable ds-player.service ds-player-restart.path
loginctl enable-linger "$PLAYER_USER"
systemctl start ds-updater.timer
echo "[INSTALL] concluído. Chave confiável: $ACTUAL_FP"
echo "[INSTALL] Linger habilitado: o Player sobe no boot (HTTP sem GUI);"
echo "          o navegador (Firefox ESR; Chromium como alternativa) exige sessão gráfica do usuário $PLAYER_USER (autologin)."
