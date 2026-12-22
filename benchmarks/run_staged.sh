#!/usr/bin/env bash
# Disk-efficient benchmark order (one engine at a time, clean up as soon as its results are recorded):
#   1. Drill: file/S3 single-user (all SF) + concurrency  -> remove Drill container/image + SF10 data
#   2. Trino: RDBMS single-user + concurrency (DuckDB measured alongside) -> remove Trino container/image
#   3. MySQL/PostgreSQL removed last (volumes) once all RDBMS results exist.
# Resumable: single-user measurements already in $OUT are skipped.
set -uo pipefail
cd "$(dirname "$0")/.."
OUT=${OUT:-benchmarks/results/results.jsonl}
B="python3 benchmarks/bench.py"
done_conc() { grep -q "\"mode\": \"concurrency\", \"usecase\": \"$1\", \"engine\": \"$2\"" "$OUT" 2>/dev/null; }

# wait for an earlier (aborted/handed-over) run to finish its current query
while pgrep -f "benchmarks/bench.py" >/dev/null; do sleep 5; done

echo "== stage 1: Drill (files / S3)"
$B single --engines duckdb drill --usecase files --sf sf0_1 sf1 sf10 --sources s3 local --reps 3 --cold sf1 --resume --out "$OUT"
for e in duckdb drill; do
  done_conc files $e || $B concurrency --engines $e --usecase files --sf sf1 --users 1 5 10 25 50 100 --duration 40 --out "$OUT"
done
echo "== cleanup 1: Drill + SF10 data"
docker compose --profile compare rm -sf drill
docker rmi apache/drill:latest-openjdk-17 || true
rm -rf datasets/data/sf10
docker run --rm --network springboot-duckdb_default --entrypoint sh pgsty/mc:latest -c \
  'mc alias set local http://minio:9000 minioadmin minioadmin >/dev/null && mc rm --recursive --force local/tpch/sf10 >/dev/null; echo removed sf10 from MinIO'
docker compose exec -T minio sh -c 'rm -rf /minio-data/.minio.sys/tmp/.trash/*' || true
df -h /

echo "== stage 2: Trino (MySQL / PostgreSQL)"
$B single --engines duckdb trino --usecase rdbms --sf sf0_1 sf1 --reps 3 --cold sf1 --direct --resume --out "$OUT"
for e in duckdb trino; do
  done_conc rdbms $e || $B concurrency --engines $e --usecase rdbms --sf sf1 --users 1 5 10 25 50 100 --duration 40 --out "$OUT"
done
echo "== cleanup 2: Trino"
docker compose --profile compare rm -sf trino
docker rmi trinodb/trino:484 || true
df -h /
echo "ALL DONE (MySQL/PostgreSQL kept until the report is generated; remove with: docker compose rm -sf mysql postgres && docker volume rm springboot-duckdb_mysql-data springboot-duckdb_pg-data)"
