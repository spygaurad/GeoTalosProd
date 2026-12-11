#!/usr/bin/env bash
# Build reference layers with the recipes, inside Docker.
#   SRC=/path/to/downloads WORK=/path/to/scratch OUT=/path/to/out scripts/reference_layers/build.sh [name ...]
#   TILE_ONLY=1 ... reuses the cleaned GeoJSONL in WORK. No names: all 12 layers.
#   SNAPSHOT=1 ... build.sh species   takes a new GBIF snapshot into SRC and stops.
# SRC is writable because missing source files are downloaded into it.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
SRC=$(realpath "${SRC:?set SRC to the folder with the source downloads}")
WORK=${WORK:?set WORK to a scratch folder}
OUT=${OUT:-$here/../../data/reference-tiles}
IMAGE=${RECIPE_IMAGE:-geotalos/reference-recipes}
mkdir -p "$WORK" "$OUT"
docker image inspect "$IMAGE" >/dev/null 2>&1 || docker build -t "$IMAGE" "$here"
names=("$@")
[[ ${#names[@]} -gt 0 ]] || names=(cofopri raisg_protected_areas ramsar mrds gfw_logging species gadm raisg_mining gfw_mining hydrorivers osm_roads population)
for n in "${names[@]}"; do
  t0=$SECONDS; echo "=== $n start $(date +%T)"
  docker run --rm -u "$(id -u):$(id -g)" -e PYTHONDONTWRITEBYTECODE=1 \
    -v "$here":/recipes:ro -v "$SRC":/src -v "$(realpath "$WORK")":/work -v "$(realpath "$OUT")":/out -w /work \
    "$IMAGE" python3 "/recipes/recipes/$n.py" ${TILE_ONLY:+--tile-only} ${SNAPSHOT:+--snapshot}
  echo "=== $n done in $((SECONDS - t0))s"
done
echo "ALL BUILDS FINISHED"
