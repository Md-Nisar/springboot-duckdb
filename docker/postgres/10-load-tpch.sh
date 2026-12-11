#!/usr/bin/env bash
# Runs once at first container start (docker-entrypoint-initdb.d). Loads TPC-H CSVs from /data/tpch.
set -euo pipefail
TABLES="region nation supplier customer part partsupp orders lineitem"
psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d postgres -c "CREATE DATABASE tpch"
psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d tpch -c "CREATE ROLE duck_reader LOGIN PASSWORD 'duck_reader'"
for SF in ${TPCH_SCALES:-sf0_1 sf1}; do
  [ -d "/data/tpch/$SF/csv" ] || { echo "skip $SF (no data)"; continue; }
  psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d tpch -c "CREATE SCHEMA $SF"
  sed "s/__S__/$SF/g" /docker-entrypoint-initdb.d/tpch-ddl.sql.tmpl | psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d tpch
  for T in $TABLES; do
    echo "loading $SF.$T"
    psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d tpch -c "\\copy $SF.$T FROM '/data/tpch/$SF/csv/$T.csv' WITH (FORMAT csv, HEADER true)"
  done
  psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d tpch <<SQL
CREATE INDEX ON $SF.orders (o_orderdate);
CREATE INDEX ON $SF.orders (o_custkey);
CREATE INDEX ON $SF.lineitem (l_shipdate);
GRANT USAGE ON SCHEMA $SF TO duck_reader;
GRANT SELECT ON ALL TABLES IN SCHEMA $SF TO duck_reader;
ANALYZE;
SQL
done
