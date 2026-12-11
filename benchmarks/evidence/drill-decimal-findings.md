# Drill 1.22 DECIMAL findings (2026-12-11T14:02:37Z)

## 1. Wrong values on Parquet v1 INT64 PLAIN decimals (DuckDB default writer); pyarrow + DuckDB agree, Drill differs
Repro files: datasets/data/_drill_repro_parquet_v1.parquet (wrong in Drill) / _drill_repro_parquet_v2.parquet (correct)
sum(l_extendedprice) sf0_1: DuckDB=21615929280.24, pyarrow=21615929280.24, Drill(v1 file)=21613617472.23

## 2. Scale loss + per-row WARN flood on DECIMAL arithmetic
Drill: SELECT sum(l_extendedprice*(1-l_discount)*(1+l_tax)) on sf1 -> 226829358532 typed VARDECIMAL(38, 0)
DuckDB: see below (exact, DECIMAL(38,6))
DuckDB: 226829357828.867781
Drill logs 'Resulting precision: 41 may overflow max allowed precision: 38. Forced setting max allowed precision and 0 scale.' once per row: ~11 GB of logs in ~2 min for TPC-H Q1 at SF10 (disk exhausted).
