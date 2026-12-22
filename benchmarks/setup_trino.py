#!/usr/bin/env python3
"""Registers the S3 (MinIO) Parquet lineitem tables in Trino's file metastore.

Trino cannot query raw files on object storage without a metastore entry (Hive Metastore, Glue, or - for
a POC - the file metastore configured in docker/trino/catalog/hive.properties). DuckDB and Drill need no
such step. This script is that extra operational step, made explicit.
"""
import trino

DDL = """CREATE TABLE IF NOT EXISTS hive.{sf}.lineitem (
  l_orderkey bigint, l_partkey bigint, l_suppkey bigint, l_linenumber bigint, l_quantity decimal(15,2),
  l_extendedprice decimal(15,2), l_discount decimal(15,2), l_tax decimal(15,2), l_returnflag varchar,
  l_linestatus varchar, l_shipdate date, l_commitdate date, l_receiptdate date, l_shipinstruct varchar,
  l_shipmode varchar, l_comment varchar)
WITH (external_location = 's3://tpch/{sf}/parquet_multi/lineitem', format = 'PARQUET')"""

cur = trino.dbapi.connect(host="localhost", port=8081, user="setup").cursor()
for sf in ("sf0_1", "sf1"):
    cur.execute(f"CREATE SCHEMA IF NOT EXISTS hive.{sf} WITH (location = 's3://tpch/_trino_wh/{sf}')")
    cur.fetchall()
    cur.execute(DDL.format(sf=sf))
    cur.fetchall()
    cur.execute(f"SELECT count(*) FROM hive.{sf}.lineitem")
    print(sf, "lineitem rows:", cur.fetchall()[0][0])
