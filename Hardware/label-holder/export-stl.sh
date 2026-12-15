#!/usr/bin/env bash
# Export the Vusion label back tray and its 1:1 paper template.
set -euo pipefail

cd "$(dirname "$0")"
SCAD="vusion-label-holder.scad"
OUT="stl"
mkdir -p "$OUT"

echo "exporting tray -> $OUT/vusion-label-holder.stl"
openscad -D 'part="tray"' -o "$OUT/vusion-label-holder.stl" "$SCAD"

echo "exporting 1:1 template -> $OUT/vusion-label-holder-template.svg"
openscad -D 'part="template"' -o "$OUT/vusion-label-holder-template.svg" "$SCAD"

echo "done: $OUT/vusion-label-holder.stl $OUT/vusion-label-holder-template.svg"
