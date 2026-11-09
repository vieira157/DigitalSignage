#!/usr/bin/env bash
# One-time administrative preparation; never invoked by the remote updater.
set -euo pipefail
[[ "$(id -u)" == 0 ]] || { echo "Preparação exige administrador." >&2; exit 1; }
PLAYER_USER="${1:-arvedi}"
[[ "$PLAYER_USER" =~ ^[a-z_][a-z0-9_-]{0,31}$ ]] || exit 2
apt-get update
apt-get install -y python3 firefox-esr openssl curl xauth x11-utils dbus-user-session
getent passwd "$PLAYER_USER" >/dev/null || useradd --create-home --shell /bin/bash "$PLAYER_USER"
PLAYER_HOME="$(getent passwd "$PLAYER_USER" | cut -d: -f6)"
[[ "$PLAYER_HOME" == /home/* && -d "$PLAYER_HOME" && ! -L "$PLAYER_HOME" ]] || exit 1
AUTOSTART="$PLAYER_HOME/.config/autostart"
install -d -o "$PLAYER_USER" -g "$(id -gn "$PLAYER_USER")" "$AUTOSTART"
SESSION_FILE="$AUTOSTART/digital-signage-session.desktop"
if [[ ! -e "$SESSION_FILE" ]]; then
  cat > "$SESSION_FILE" <<'DESKTOP'
[Desktop Entry]
Type=Application
Name=Digital Signage session environment
Exec=sh -c "systemctl --user import-environment DISPLAY XAUTHORITY WAYLAND_DISPLAY XDG_SESSION_TYPE; systemctl --user start digital-signage-player.service"
Terminal=false
DESKTOP
  chown "$PLAYER_USER:$(id -gn "$PLAYER_USER")" "$SESSION_FILE"
  chmod 0644 "$SESSION_FILE"
fi
echo "Dependências preparadas. Use uma sessão gráfica X11/Wayland desse usuário."
echo "Configure login gráfico/autologin na política local do Debian; este script não troca credenciais nem sessões existentes."
echo "Para updates assinados, instale a chave pública revisada em /etc/digital-signage/player-release-public.pem (root:root, 0644)."
