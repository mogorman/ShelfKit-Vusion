#!/usr/bin/env bash
# Export all printable parts of the UU340 jig as STL.
set -euo pipefail

cd "$(dirname "$0")"
SCAD="uu340-jig.scad"
OUT="stl"
mkdir -p "$OUT"

for p in frame base bottom_plate x_carriage y_carriage \
         slat1 slat2 slat3 slat4 slat_clamp_front slat_clamp_back; do
  echo "exporting $p -> $OUT/uu340-jig-$p.stl"
  openscad -q -D "part=\"$p\"" -o "$OUT/uu340-jig-$p.stl" "$SCAD"
done

echo "done: $(ls "$OUT"/uu340-jig-*.stl | wc -l) STL files in $OUT/"
