#!/usr/bin/env bash
# Runs once at first container start. Uses LOAD DATA LOCAL INFILE, enabled only for the load.
set -euo pipefail
TABLES="region nation supplier customer part partsupp orders lineitem"
M="mysql --local-infile=1 -uroot -p${MYSQL_ROOT_PASSWORD}"
$M -e "SET GLOBAL local_infile=1;"
$M -e "CREATE USER IF NOT EXISTS 'duck_reader'@'%' IDENTIFIED BY 'duck_reader';"
for SF in ${TPCH_SCALES:-sf0_1 sf1}; do
  [ -d "/data/tpch/$SF/csv" ] || { echo "skip $SF (no data)"; continue; }
  $M -e "CREATE DATABASE $SF"
  sed "s/__S__/$SF/g" /docker-entrypoint-initdb.d/tpch-ddl.sql.tmpl | $M
  for T in $TABLES; do
    echo "loading $SF.$T"
    $M -e "SET SESSION unique_checks=0; SET SESSION foreign_key_checks=0;
           LOAD DATA LOCAL INFILE '/data/tpch/$SF/csv/$T.csv' INTO TABLE $SF.$T
           FIELDS TERMINATED BY ',' OPTIONALLY ENCLOSED BY '\"' LINES TERMINATED BY '\n' IGNORE 1 LINES;"
  done
  $M -e "CREATE INDEX idx_o_orderdate ON $SF.orders (o_orderdate);
         CREATE INDEX idx_o_custkey ON $SF.orders (o_custkey);
         CREATE INDEX idx_l_shipdate ON $SF.lineitem (l_shipdate);
         GRANT SELECT ON $SF.* TO 'duck_reader'@'%';
         ANALYZE TABLE $SF.orders, $SF.lineitem, $SF.customer;"
done
$M -e "SET GLOBAL local_infile=0;"
