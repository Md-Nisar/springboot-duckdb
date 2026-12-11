#!/usr/bin/env bash
# Full benchmark matrix used for docs/05-benchmark-results.md. Requires: docker compose --profile compare up -d
# (with datasets sf0_1, sf1, sf10 and Trino's hive.sf1.lineitem table, see benchmarks/README.md).
set -uo pipefail
cd "$(dirname "$0")/.."
OUT=${OUT:-benchmarks/results/results.jsonl}
B="python3 benchmarks/bench.py"
# RESUME=1 skips startup and every single-user measurement already in $OUT (e.g. after an aborted run)
[ "${RESUME:-0}" = 1 ] || $B startup --engines duckdb drill trino --reps 3 --out "$OUT"
$B single --engines duckdb drill --usecase files --sf sf0_1 sf1 sf10 --sources s3 local --reps 3 --cold sf1 --resume --out "$OUT"
$B single --engines duckdb trino --usecase rdbms --sf sf0_1 sf1 --reps 3 --cold sf1 --direct --resume --out "$OUT"
$B concurrency --engines duckdb drill --usecase files --sf sf1 --users 1 5 10 25 50 100 --duration 40 --out "$OUT"
$B concurrency --engines duckdb trino --usecase rdbms --sf sf1 --users 1 5 10 25 50 100 --duration 40 --out "$OUT"
echo "ALL DONE"
