#!/usr/bin/env bash
# Start the ShelfKit server inside devbox (nothing is installed on the host).
#
# Config comes from ./.env next to this script (gitignored). Copy .env.example
# to .env and edit it. Anything left unset falls back to the server's default.
#
#   HUB_PORT    serial port of the hub            (e.g. /dev/ttyUSB0)
#   TAG_PORT    serial port of a tag, optional    (e.g. /dev/ttyUSB1)
#   HOST        HTTP bind address                 (default 127.0.0.1)
#   PORT        HTTP port                         (default 8765)
#   BAUD        serial baud rate                  (default 115200)
#   DB          state database path               (default data/shelfkit.db)
#   NO_BROWSER  set to 1 to not open a browser    (headless box)
#   BRIDGE      set to 1 to send 'bridge' to the hub at startup
#
# Extra arguments are passed straight to the server, e.g. `run-server.sh --hub-display`.
set -euo pipefail
cd "$(dirname "$0")"
# These names collide with the surrounding environment (HOST, PORT, ...), and a
# stray HOST=0.0.0.0 would bind the server wide open. .env is the only source.
unset HOST PORT BAUD DB NO_BROWSER BRIDGE HUB_PORT TAG_PORT
# set -a so the .env values are exported to the devbox child: the server reads some
# config from the environment (SHELFKIT_HUB_TOKEN), not just the command line.
if [ -f .env ]; then set -a; . ./.env; set +a; fi

# Free the ports the server binds so a stale instance can't block startup.
# ${PORT:-8765} = the HTTP UI (overridable in .env); 8766 = the WS bridge the
# ESP32 hub dials in on (ws_bridge.py's default). No-op if nothing is listening.
for _p in "${PORT:-8765}" 8766; do
  fuser -k -n tcp "$_p" >/dev/null 2>&1 || true
done
sleep 0.5

exec devbox run python ShelfKit-Server/shelfkit-server.py \
  ${HUB_PORT:+hub="$HUB_PORT"} \
  ${TAG_PORT:+tag="$TAG_PORT"} \
  --host "${HOST:-127.0.0.1}" \
  --port "${PORT:-8765}" \
  ${BAUD:+--baud "$BAUD"} \
  ${DB:+--db "$DB"} \
  ${NO_BROWSER:+--no-browser} \
  ${BRIDGE:+--bridge} \
  "$@"
