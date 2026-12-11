#!/bin/sh
# Creates the 'tpch' bucket and uploads the generated datasets. Idempotent: skips when already seeded
# (re-uploading would only churn MinIO's trash and disk).
set -eu
mc alias set local http://minio:9000 "$MINIO_ROOT_USER" "$MINIO_ROOT_PASSWORD"
mc mb --ignore-existing local/tpch
if mc stat local/tpch/_SEEDED >/dev/null 2>&1; then
  echo "bucket already seeded"; exit 0
fi
for SF in sf0_1 sf1 sf10; do
  [ -d "/data/tpch/$SF" ] || continue
  if [ "$SF" = "sf10" ]; then
    # Disk budget: at SF10 upload Parquet variants + the large lineitem CSV (large-file test) only.
    for d in parquet parquet_multi parquet_part; do mc mirror --quiet /data/tpch/$SF/$d local/tpch/$SF/$d; done
    mc cp --quiet /data/tpch/$SF/csv/lineitem.csv local/tpch/$SF/csv/lineitem.csv
  else
    mc mirror --quiet /data/tpch/$SF local/tpch/$SF
  fi
done
echo "seeded $(date -u)" | mc pipe local/tpch/_SEEDED
mc ls --summarize --recursive local/tpch | tail -2
