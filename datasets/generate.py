#!/usr/bin/env python3
"""Generate the TPC-H based POC datasets in CSV, Parquet and JSON.

The datasets are generated with DuckDB's own `tpch` extension (dbgen), so every
engine in the benchmark (DuckDB, Drill, Trino, MySQL, PostgreSQL) reads exactly
the same rows.

Size classes, measured as the raw CSV volume of all tables:
  sf0_1 ~ 100 MB, sf1 ~ 1 GB, sf10 ~ 10 GB (and sf50 / sf100 where disk permits)

Layout under <out>/<sf>/ :
  csv/<table>.csv                          one CSV file per table (header, comma)
  csv_part/lineitem/l_year=YYYY/*.csv       hive-partitioned CSV
  parquet/<table>.parquet                  one Parquet file per table
  parquet_multi/lineitem/*.parquet         lineitem split into ~64 MB files
  parquet_part/lineitem/l_year=YYYY/*.parquet  hive-partitioned Parquet
  json/orders.ndjson                       newline-delimited JSON (sf <= 1)

Parquet is written with PARQUET_VERSION v2: Apache Drill 1.22 returns WRONG values for
INT64 PLAIN-encoded DECIMAL columns (DuckDB's default v1 layout); see docs/05-benchmark-results.md.

Usage: python3 datasets/generate.py --out datasets/data --sf 0.1 1 10
"""
import argparse
import os
import shutil
import time

import duckdb

TABLES = ["region", "nation", "supplier", "customer", "part", "partsupp", "orders", "lineitem"]


def sf_name(sf: float) -> str:
    return "sf" + (str(sf).replace(".", "_") if sf != int(sf) else str(int(sf)))


def generate(out: str, sf: float, threads: int, mem: str) -> None:
    name = sf_name(sf)
    base = os.path.join(out, name)
    marker = os.path.join(base, "_SUCCESS")
    if os.path.exists(marker):
        print(f"[{name}] already generated, skipping")
        return
    shutil.rmtree(base, ignore_errors=True)
    for d in ["csv", "csv_part", "parquet", "parquet_multi", "parquet_part", "json"]:
        os.makedirs(os.path.join(base, d), exist_ok=True)

    tmp_db = os.path.join(out, f"_gen_{name}.duckdb")
    if os.path.exists(tmp_db):
        os.remove(tmp_db)
    con = duckdb.connect(tmp_db)
    con.execute(f"SET threads={threads}; SET memory_limit='{mem}'; SET preserve_insertion_order=false;")
    con.execute(f"SET temp_directory='{os.path.join(out, '_tmp')}'")
    con.execute("INSTALL tpch; LOAD tpch;")
    t0 = time.time()
    if sf >= 10:
        # Generate in chunks to bound memory on small machines.
        children = int(sf)
        for step in range(children):
            con.execute(f"CALL dbgen(sf={sf}, children={children}, step={step})")
    else:
        con.execute(f"CALL dbgen(sf={sf})")
    print(f"[{name}] dbgen done in {time.time() - t0:.1f}s")

    for t in TABLES:
        con.execute(f"COPY {t} TO '{base}/csv/{t}.csv' (FORMAT csv, HEADER true)")
        con.execute(f"COPY {t} TO '{base}/parquet/{t}.parquet' (FORMAT parquet, COMPRESSION zstd, PARQUET_VERSION v2)")
    if sf < 10:
        con.execute(
            f"""COPY (SELECT *, year(l_shipdate) AS l_year FROM lineitem)
                TO '{base}/parquet_part/lineitem' (FORMAT parquet, COMPRESSION zstd, PARQUET_VERSION v2, PARTITION_BY (l_year))"""
        )
        con.execute(
            f"""COPY (SELECT *, year(l_shipdate) AS l_year FROM lineitem)
                TO '{base}/csv_part/lineitem' (FORMAT csv, HEADER true, PARTITION_BY (l_year))"""
        )
    else:
        # FINDING: a single PARTITION_BY write of SF10 lineitem to CSV ran out of memory with
        # memory_limit=10GB (per-thread, per-partition buffers). Writing one partition at a time
        # keeps memory bounded. Partitioned CSV is skipped at SF>=10 to save disk.
        years = [r[0] for r in con.execute("SELECT DISTINCT year(l_shipdate) FROM lineitem ORDER BY 1").fetchall()]
        for y in years:
            d = f"{base}/parquet_part/lineitem/l_year={y}"
            os.makedirs(d, exist_ok=True)
            con.execute(
                f"""COPY (SELECT * FROM lineitem WHERE year(l_shipdate) = {y})
                    TO '{d}/data_0.parquet' (FORMAT parquet, COMPRESSION zstd, PARQUET_VERSION v2)"""
            )
    con.execute(
        f"""COPY lineitem TO '{base}/parquet_multi/lineitem'
            (FORMAT parquet, COMPRESSION zstd, PARQUET_VERSION v2, FILE_SIZE_BYTES '64MB', PER_THREAD_OUTPUT true)"""
    )
    if sf <= 1:
        con.execute(f"COPY orders TO '{base}/json/orders.ndjson' (FORMAT json)")
    con.close()
    os.remove(tmp_db)
    with open(marker, "w") as f:
        f.write(f"sf={sf}\n")
    print(f"[{name}] all formats written in {time.time() - t0:.1f}s")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="datasets/data")
    ap.add_argument("--sf", nargs="+", type=float, default=[0.1, 1])
    ap.add_argument("--threads", type=int, default=os.cpu_count())
    ap.add_argument("--memory", default="8GB")
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    for sf in a.sf:
        generate(a.out, sf, a.threads, a.memory)


if __name__ == "__main__":
    main()
