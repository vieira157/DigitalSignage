#!/usr/bin/env bash
set -euo pipefail
# Service application belongs to the catalog transaction; never a separate copy list.
echo "Standalone service application disabled. Use install_player.sh or player_release.py deploy with a validated package." >&2
exit 1
