#!/usr/bin/env bash
# Export both printable parts of the UU340 Nokia-style case as STL.
set -euo pipefail

cd "$(dirname "$0")"
SCAD="vusion-nokia-case.scad"
OUT="stl"
mkdir -p "$OUT"

for p in front back; do
  echo "exporting $p -> $OUT/vusion-nokia-case-$p.stl"
  openscad -q -D "part=\"$p\"" -o "$OUT/vusion-nokia-case-$p.stl" "$SCAD"
done

echo "done: $(ls "$OUT"/vusion-nokia-case-*.stl | wc -l) STL files in $OUT/"
