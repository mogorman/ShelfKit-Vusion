#!/usr/bin/env bash
# Export all printable parts of vusion-pogo-programmer-v4.scad as STL.
# Comb plates, locator base, and the two clamp jaws.
set -euo pipefail

cd "$(dirname "$0")"
SCAD="vusion-pogo-programmer-v4.scad"
OUT="stl"
mkdir -p "$OUT"

for p in plateA plateB plateC plateD base_print clamp_head clamp_nut; do
  echo "exporting $p -> $OUT/$p.stl"
  openscad -D "part=\"$p\"" -o "$OUT/$p.stl" "$SCAD"
done

echo "done: $(ls "$OUT"/*.stl | wc -l) stl files in $OUT/"
