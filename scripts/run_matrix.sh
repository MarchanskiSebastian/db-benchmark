#!/bin/bash
# Loads and benchmarks every engine at every size, then aggregates. Needs Docker and .env.
# usage: scripts/run_matrix.sh [sizes] [engines] [sizes with the concurrency test]
set -u
cd "$(dirname "$0")/.."
PY=${PYTHON:-python}
SIZES=${1:-"s m l xl"}; ENGINES=${2:-"postgres mysql mongodb neo4j"}; WSIZES=${3:-"m l"}
for size in $SIZES; do
  echo "=== $(date -u +%T) generate $size"
  [ -d data/$size ] || $PY -m generator --size $size --out data/$size --seed 42 || exit 1
  du -sh data/$size
  for e in $ENGINES; do
    f=databases/$e/docker-compose.yml
    echo "=== $(date -u +%T) $e $size up"
    docker compose -f $f --env-file .env down -v >/dev/null 2>&1
    docker compose -f $f --env-file .env up -d --wait || { echo "UP FAIL $e"; continue; }
    echo "=== $(date -u +%T) $e $size load"
    $PY databases/$e/load.py --size $size || { echo "LOAD FAIL $e $size"; docker compose -f $f --env-file .env down -v; continue; }
    $PY -m benchmark.counts --size $size --engine $e
    W=""; [[ " $WSIZES " == *" $size "* ]] && W="--workers 1,4,16"
    echo "=== $(date -u +%T) $e $size bench $W"
    $PY -m benchmark all --size $size --engine $e $W || echo "BENCH NONZERO $e $size"
    docker compose -f $f --env-file .env down -v
  done
  [ "$size" != s ] && rm -rf data/$size
done
$PY -m benchmark aggregate
echo "=== $(date -u +%T) DONE"
