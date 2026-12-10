#!/usr/bin/env bash
# Export all printable parts of vusion-pogo-programmer-v2.scad as STL.
# 4 comb plates (plateA-D) + the print-ready base (base_print).
set -euo pipefail

cd "$(dirname "$0")"
SCAD="vusion-pogo-programmer-v2.scad"
OUT="stl"
mkdir -p "$OUT"

for p in plateA plateB plateC plateD base_print; do
  echo "exporting $p -> $OUT/$p.stl"
  openscad -D "part=\"$p\"" -o "$OUT/$p.stl" "$SCAD"
done

echo "done: $(ls "$OUT"/*.stl | wc -l) stl files in $OUT/"
