#!/usr/bin/env bash
# Update and flash the AX8052 ESP32 flasher, and the tags it drives.
#
#   flash.sh esp32 [-p PORT]  regenerate the baked-in images from the latest
#                             Release hexes, recompile, and program the ESP32
#                             (default). This is what makes `flashboot`/`flashtag`
#                             carry the latest firmware.
#   flash.sh ota   -p HOST    build + update the ESP32 over Wi-Fi (esp32-ota),
#                             no USB. HOST = the board's IP or mDNS name. Only
#                             works once the board already runs an OTA build.
#   flash.sh tag   [-p PORT]  flash the tag (bootloader+app) through the ESP32
#   flash.sh boot  [-p PORT]  flash just the bootloader through the ESP32
#   flash.sh all   [-p PORT]  esp32, then tag
#   flash.sh verify [-p PORT] read the bootloader back off the tag, compare it
#                             to the built image (confirms a flashtag took)
#   flash.sh embed               only regenerate src/{bootloader,tag}_image.cpp
#   flash.sh build               only recompile
#
#   -p PORT  serial port for esp32/tag/boot/verify (default $ESP32_PORT; esp32
#            auto-detects when omitted); for ota it is the board's Wi-Fi IP or
#            mDNS name. A bare port/host as the last arg also works.
#
# `embed` rewrites committed source; commit the regenerated *_image.cpp when happy.
set -euo pipefail
cd "$(dirname "$0")"
FLASHER="$(pwd)"
RELEASE="$(cd ../.. && pwd)/Release"
PIO="${PIO:-pio}"
ENV="${ESP32_ENV:-esp32-s3-turbo3}"
PORT="${ESP32_PORT:-}"

usage() {
  sed -n '2,21p' "$0" | sed 's/^# \{0,1\}//'
}

if [ "${1:-}" = "-h" ] || [ "${1:-}" = "--help" ]; then usage; exit 0; fi
cmd="${1:-esp32}"
shift || true
while [ $# -gt 0 ]; do
  case "$1" in
    -p|--port) PORT="${2:---p needs a PORT}"; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    -*)        echo "unknown option: $1" >&2; usage >&2; exit 2 ;;
    *)         [ -n "$PORT" ] && { echo "unexpected arg: $1" >&2; exit 2; }
               PORT="$1"; shift ;;
  esac
done

embed() {
  python3 tools/gen_bootloader_image.py "$RELEASE/shelfkit-ax8052-bootloader-latest.hex" src bootloader
  python3 tools/gen_bootloader_image.py "$RELEASE/shelfkit-europa-full-latest.hex" src tag
}
build()    { "$PIO" run -e "$ENV"; }
do_esp32() {
  embed
  if [ -n "$PORT" ]; then "$PIO" run -t upload -e "$ENV" --upload-port "$PORT";
  else                    "$PIO" run -t upload -e "$ENV"; fi
}
# Update the ESP32 over Wi-Fi (espota): no USB. -p is a host, not a port.
# Uses a `<ENV>-ota` sibling env (upload_protocol = espota); see platformio.ini.
do_ota() {
  local host="${PORT:?OTA host required (-p HOST or \$ESP32_PORT)}"
  "$PIO" run -e "${ENV}-ota" -t upload --upload-port "$host"
}
do_tag()   { python3 flash.py "${PORT:?ESP32 port required (-p PORT or \$ESP32_PORT)}" flashtag; }
do_boot()  { python3 flash.py "${PORT:?ESP32 port required (-p PORT or \$ESP32_PORT)}" flashboot; }
do_verify() {
  local port="${PORT:?ESP32 port required (-p PORT or \$ESP32_PORT)}"
  local tmp; tmp="$(mktemp -d)"
  python3 flash.py "$port" read 0xD800 2400 --out "$tmp/tag.bin"
  python3 tools/verify_region.py "$RELEASE/shelfkit-europa-full-latest.hex" 0xD800 "$tmp/tag.bin"
  rm -rf "$tmp"
}

case "$cmd" in
  esp32)  do_esp32 ;;
  ota)    do_ota ;;
  tag)    do_tag ;;
  boot)   do_boot ;;
  all)    do_esp32; do_tag ;;
  embed)  embed ;;
  build)  build ;;
  verify) do_verify ;;
  *)      usage >&2; exit 2 ;;
esac
