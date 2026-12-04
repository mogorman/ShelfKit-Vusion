#!/usr/bin/env bash
# Update and flash the AX8052 ESP32 flasher, and the tags it drives.
#
#   flash.sh esp32           regenerate the baked-in images from the latest
#                            Release hexes, recompile, and program the ESP32
#                            (default). This is what makes `flashboot`/`flashtag`
#                            carry the latest firmware.
#   flash.sh tag [PORT]      flash the tag (bootloader+app) through the ESP32
#   flash.sh boot [PORT]     flash just the bootloader through the ESP32
#   flash.sh all  [PORT]     esp32, then tag
#   flash.sh embed           only regenerate src/{bootloader,tag}_image.cpp
#   flash.sh build           only recompile
#
# PORT is the ESP32's serial port (e.g. /dev/ttyACM0 or COM5), also via $ESP32_PORT.
# `embed` rewrites committed source; commit the regenerated *_image.cpp when happy.
set -euo pipefail
cd "$(dirname "$0")"
FLASHER="$(pwd)"
RELEASE="$(cd ../.. && pwd)/Release"
PIO="${PIO:-pio}"
ENV="${ESP32_ENV:-esp32-s3-turbo3}"
PORT="${ESP32_PORT:-}"

embed() {
  python3 tools/gen_bootloader_image.py "$RELEASE/bootloader-latest.hex" src bootloader
  python3 tools/gen_bootloader_image.py "$RELEASE/vusion-full-latest.hex" src tag
}
build()    { "$PIO" run -e "$ENV"; }
do_esp32() { embed; "$PIO" run -t upload -e "$ENV"; }
do_tag()   { python3 flash.py "${PORT:?ESP32 port required (arg or \$ESP32_PORT)}" flashtag; }
do_boot()  { python3 flash.py "${PORT:?ESP32 port required (arg or \$ESP32_PORT)}" flashboot; }

cmd="${1:-esp32}"
shift || true
ARG1="${1:-}"
case "$cmd" in
  esp32)  do_esp32 ;;
  tag)    PORT="${ARG1:-$PORT}"; do_tag ;;
  boot)   PORT="${ARG1:-$PORT}"; do_boot ;;
  all)    PORT="${ARG1:-$PORT}"; do_esp32; do_tag ;;
  embed)  embed ;;
  build)  build ;;
  *) echo "usage: $0 {esp32|tag|boot|all|embed|build} [PORT]" >&2; exit 2 ;;
esac
