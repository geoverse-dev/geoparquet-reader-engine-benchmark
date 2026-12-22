#!/usr/bin/env bash
set -euo pipefail
root="$1"
mkdir -p "$root"
make osm-check
for mode in smoke quick thematic cache; do
  OPERATIONS=ids
  [[ "$mode" == thematic ]] && OPERATIONS=thematic
  RUN_DIR="$root/$mode" OPERATIONS="$OPERATIONS" make "osm-$mode"
  RUN_DIR="$root/$mode" make osm-report
done
RUN_DIR="$root/metadata" make osm-metadata
echo "OSM suite outputs: $root"
