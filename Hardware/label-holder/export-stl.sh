#!/usr/bin/env bash
# Export the Vusion label tray and the programmer tray (plus 1:1 templates).
set -euo pipefail

cd "$(dirname "$0")"
SCAD="vusion-label-holder.scad"
OUT="stl"
mkdir -p "$OUT"

echo "exporting label tray -> $OUT/vusion-label-holder.stl"
openscad -D 'variant="label"' -D 'part="tray"' \
  -o "$OUT/vusion-label-holder.stl" "$SCAD"

echo "exporting label template -> $OUT/vusion-label-holder-template.svg"
openscad -D 'variant="label"' -D 'part="template"' \
  -o "$OUT/vusion-label-holder-template.svg" "$SCAD"

echo "exporting programmer tray -> $OUT/vusion-programmer-holder.stl"
openscad -D 'variant="programmer"' -D 'part="tray"' \
  -o "$OUT/vusion-programmer-holder.stl" "$SCAD"

echo "exporting programmer template -> $OUT/vusion-programmer-holder-template.svg"
openscad -D 'variant="programmer"' -D 'part="template"' \
  -o "$OUT/vusion-programmer-holder-template.svg" "$SCAD"

echo "done: $OUT/vusion-label-holder.stl $OUT/vusion-programmer-holder.stl"
