#!/usr/bin/env bash
# Export all printable parts of vusion-pogo-programmer-v5.scad as STL.
# 4 carrier plates + the two strap pieces.
set -euo pipefail

cd "$(dirname "$0")"
SCAD="vusion-pogo-programmer-v5.scad"
OUT="stl"
mkdir -p "$OUT"

for p in plate1 plate2 plate3 plate4 strap_head strap_nut; do
  echo "exporting $p -> $OUT/$p.stl"
  openscad -D "part=\"$p\"" -o "$OUT/$p.stl" "$SCAD"
done

echo "done: $(ls "$OUT"/*.stl | wc -l) stl files in $OUT/"
