"""Benchmark query set: semantically equivalent SQL per engine.

Placeholders: {sf} = sf0_1 | sf1 | sf10. File queries are rendered per source ("s3" = MinIO, "local" = mounted
volume). DuckDB SQL runs through the Spring Boot service; Drill SQL through Drill's REST API; Trino SQL through
the Trino client.

Equivalence notes
- Drill reads CSV with a header as VARCHAR columns, hence the CASTs in its CSV queries (DuckDB infers types).
- Drill exposes hive-style directories as dir0 = 'l_year=1995'; DuckDB as the typed column l_year = 1995.
  Both prune the other partitions at planning time.
"""

# ----------------------------------------------------------------------------- Use case 1: files / S3
DUCK_PATH = {"s3": "s3://tpch/{sf}", "local": "/data/tpch/{sf}"}
DRILL_PATH = {"s3": "s3.root.`{sf}/{path}`", "local": "local.tpch.`{sf}/{path}`"}

Q1_SELECT = """l_returnflag, l_linestatus, sum(l_quantity) AS sum_qty, sum(l_extendedprice) AS sum_base_price,
 sum(l_extendedprice * (1 - l_discount)) AS sum_disc_price, sum(l_extendedprice * (1 - l_discount) * (1 + l_tax)) AS sum_charge,
 avg(l_quantity) AS avg_qty, avg(l_extendedprice) AS avg_price, avg(l_discount) AS avg_disc, count(*) AS count_order"""

FILE_QUERIES = {
    "F1_parquet_q1_fullscan": {
        "pattern": "full scan + aggregation",
        "duckdb": "SELECT " + Q1_SELECT + " FROM read_parquet('{base}/parquet/lineitem.parquet') "
                  "WHERE l_shipdate <= DATE '1998-09-02' GROUP BY l_returnflag, l_linestatus ORDER BY 1, 2",
        "drill": "SELECT " + Q1_SELECT + " FROM {t:parquet/lineitem.parquet} "
                 "WHERE l_shipdate <= DATE '1998-09-02' GROUP BY l_returnflag, l_linestatus ORDER BY 1, 2",
    },
    "F2_parquet_selective": {
        "pattern": "selective filter (row-group pruning)",
        "duckdb": "SELECT count(*) AS n, sum(l_extendedprice * l_discount) AS revenue FROM read_parquet('{base}/parquet/lineitem.parquet') "
                  "WHERE l_shipdate BETWEEN DATE '1995-03-01' AND DATE '1995-03-07' AND l_discount BETWEEN 0.05 AND 0.07 AND l_quantity < 24",
        "drill": "SELECT count(*) AS n, sum(l_extendedprice * l_discount) AS revenue FROM {t:parquet/lineitem.parquet} "
                 "WHERE l_shipdate BETWEEN DATE '1995-03-01' AND DATE '1995-03-07' AND l_discount BETWEEN 0.05 AND 0.07 AND l_quantity < 24",
    },
    "F3_parquet_partition_pruning": {
        "pattern": "hive partition pruning",
        "duckdb": "SELECT l_shipmode, count(*) AS n, sum(l_extendedprice) AS revenue FROM "
                  "read_parquet('{base}/parquet_part/lineitem/*/*.parquet', hive_partitioning = true) "
                  "WHERE l_year = 1995 GROUP BY l_shipmode ORDER BY revenue DESC",
        "drill": "SELECT l_shipmode, count(*) AS n, sum(l_extendedprice) AS revenue FROM {t:parquet_part/lineitem} "
                 "WHERE dir0 = 'l_year=1995' GROUP BY l_shipmode ORDER BY revenue DESC",
    },
    "F4_parquet_multifile": {
        "pattern": "multi-file directory/glob scan",
        # per-file aggregation then roll-up (Drill fails on count(DISTINCT filename) over its implicit column)
        "duckdb": "SELECT count(*) AS file_count, sum(n) AS n, sum(q) AS qty FROM (SELECT filename, count(*) AS n, sum(l_quantity) AS q "
                  "FROM read_parquet('{base}/parquet_multi/lineitem/*.parquet', filename = true) GROUP BY filename) t",
        "drill": "SELECT count(*) AS file_count, sum(n) AS n, sum(q) AS qty FROM (SELECT filename, count(*) AS n, sum(l_quantity) AS q "
                 "FROM {t:parquet_multi/lineitem} GROUP BY filename) t",
    },
    "F5_csv_fullscan": {
        "pattern": "large CSV full scan + aggregation",
        "duckdb": "SELECT l_returnflag, l_linestatus, count(*) AS n, sum(l_extendedprice) AS revenue FROM read_csv('{base}/csv/lineitem.csv') "
                  "WHERE l_shipdate <= DATE '1998-09-02' GROUP BY l_returnflag, l_linestatus ORDER BY 1, 2",
        "drill": "SELECT l_returnflag, l_linestatus, count(*) AS n, sum(CAST(l_extendedprice AS DOUBLE)) AS revenue FROM {t:csv/lineitem.csv} "
                 "WHERE CAST(l_shipdate AS DATE) <= DATE '1998-09-02' GROUP BY l_returnflag, l_linestatus ORDER BY 1, 2",
    },
    "F6_json_aggregation": {
        "pattern": "NDJSON scan + aggregation",
        "max_sf": "sf1",
        "duckdb": "SELECT o_orderpriority, count(*) AS n, avg(o_totalprice) AS avg_price "
                  "FROM read_json('{base}/json/orders.ndjson', format = 'newline_delimited') GROUP BY o_orderpriority ORDER BY 1",
        "drill": "SELECT o_orderpriority, count(*) AS n, avg(o_totalprice) AS avg_price FROM {t:json/orders.ndjson} GROUP BY o_orderpriority ORDER BY 1",
    },
    "F7_parquet_join_q3": {
        "pattern": "3-way join (TPC-H Q3)",
        "duckdb": "SELECT l_orderkey, sum(l_extendedprice * (1 - l_discount)) AS revenue, o_orderdate, o_shippriority "
                  "FROM read_parquet('{base}/parquet/customer.parquet') c JOIN read_parquet('{base}/parquet/orders.parquet') o ON c.c_custkey = o.o_custkey "
                  "JOIN read_parquet('{base}/parquet/lineitem.parquet') l ON l.l_orderkey = o.o_orderkey "
                  "WHERE c.c_mktsegment = 'BUILDING' AND o.o_orderdate < DATE '1995-03-15' AND l.l_shipdate > DATE '1995-03-15' "
                  "GROUP BY l_orderkey, o_orderdate, o_shippriority ORDER BY revenue DESC, o_orderdate LIMIT 10",
        "drill": "SELECT l.l_orderkey, sum(l.l_extendedprice * (1 - l.l_discount)) AS revenue, o.o_orderdate, o.o_shippriority "
                 "FROM {t:parquet/customer.parquet} c JOIN {t:parquet/orders.parquet} o ON c.c_custkey = o.o_custkey "
                 "JOIN {t:parquet/lineitem.parquet} l ON l.l_orderkey = o.o_orderkey "
                 "WHERE c.c_mktsegment = 'BUILDING' AND o.o_orderdate < DATE '1995-03-15' AND l.l_shipdate > DATE '1995-03-15' "
                 "GROUP BY l.l_orderkey, o.o_orderdate, o.o_shippriority ORDER BY revenue DESC, o.o_orderdate LIMIT 10",
    },
    "F8_parquet_highcard_groupby": {
        "pattern": "high-cardinality grouping",
        "duckdb": "SELECT count(*) AS parts, sum(q) AS qty FROM (SELECT l_partkey, sum(l_quantity) AS q "
                  "FROM read_parquet('{base}/parquet/lineitem.parquet') GROUP BY l_partkey HAVING count(*) > 30) t",
        "drill": "SELECT count(*) AS parts, sum(q) AS qty FROM (SELECT l_partkey, sum(l_quantity) AS q "
                 "FROM {t:parquet/lineitem.parquet} GROUP BY l_partkey HAVING count(*) > 30) t",
    },
    "F9_parquet_sort_window": {
        "pattern": "full sort (window over all rows)",
        "duckdb": "SELECT count(*) AS n, max(l_extendedprice) AS mx FROM (SELECT l_extendedprice, "
                  "row_number() OVER (ORDER BY l_extendedprice DESC, l_orderkey, l_linenumber) AS rn "
                  "FROM read_parquet('{base}/parquet/lineitem.parquet')) t WHERE rn % 1000 = 0",
        "drill": "SELECT count(*) AS n, max(l_extendedprice) AS mx FROM (SELECT l_extendedprice, "
                 "row_number() OVER (ORDER BY l_extendedprice DESC, l_orderkey, l_linenumber) AS rn "
                 "FROM {t:parquet/lineitem.parquet}) t WHERE mod(rn, 1000) = 0",
    },
}

# ----------------------------------------------------------------------------- Use case 2: RDBMS
# DuckDB: pg / my = ATTACHed databases.  Trino: postgresql / mysql catalogs.  Schemas: sf0_1, sf1.
RDB_QUERIES = {
    "R1_pg_filtered_agg": {
        "pattern": "filtered aggregation (PostgreSQL)",
        "duckdb": "SELECT o_orderpriority, count(*) AS n, sum(o_totalprice) AS total FROM pg.{sf}.orders "
                  "WHERE o_orderdate >= DATE '1995-01-01' AND o_orderdate < DATE '1996-01-01' GROUP BY o_orderpriority ORDER BY 1",
        "trino": "SELECT o_orderpriority, count(*) AS n, sum(o_totalprice) AS total FROM postgresql.{sf}.orders "
                 "WHERE o_orderdate >= DATE '1995-01-01' AND o_orderdate < DATE '1996-01-01' GROUP BY o_orderpriority ORDER BY 1",
        "direct": ("postgres", "SELECT o_orderpriority, count(*) AS n, sum(o_totalprice) AS total FROM {sf}.orders "
                   "WHERE o_orderdate >= DATE '1995-01-01' AND o_orderdate < DATE '1996-01-01' GROUP BY o_orderpriority ORDER BY 1"),
    },
    "R2_my_filtered_agg": {
        "pattern": "filtered aggregation (MySQL)",
        "duckdb": "SELECT o_orderpriority, count(*) AS n, sum(o_totalprice) AS total FROM my.{sf}.orders "
                  "WHERE o_orderdate >= DATE '1995-01-01' AND o_orderdate < DATE '1996-01-01' GROUP BY o_orderpriority ORDER BY 1",
        "trino": "SELECT o_orderpriority, count(*) AS n, sum(o_totalprice) AS total FROM mysql.{sf}.orders "
                 "WHERE o_orderdate >= DATE '1995-01-01' AND o_orderdate < DATE '1996-01-01' GROUP BY o_orderpriority ORDER BY 1",
        "direct": ("mysql", "SELECT o_orderpriority, count(*) AS n, sum(o_totalprice) AS total FROM {sf}.orders "
                   "WHERE o_orderdate >= DATE '1995-01-01' AND o_orderdate < DATE '1996-01-01' GROUP BY o_orderpriority ORDER BY 1"),
    },
    "R3_pg_q1_fullscan": {
        "pattern": "full table scan + aggregation (PostgreSQL lineitem)",
        "duckdb": "SELECT " + Q1_SELECT + " FROM pg.{sf}.lineitem WHERE l_shipdate <= DATE '1998-09-02' GROUP BY l_returnflag, l_linestatus ORDER BY 1, 2",
        "trino": "SELECT " + Q1_SELECT + " FROM postgresql.{sf}.lineitem WHERE l_shipdate <= DATE '1998-09-02' GROUP BY l_returnflag, l_linestatus ORDER BY 1, 2",
        "direct": ("postgres", "SELECT " + Q1_SELECT + " FROM {sf}.lineitem WHERE l_shipdate <= DATE '1998-09-02' GROUP BY l_returnflag, l_linestatus ORDER BY 1, 2"),
    },
    "R4_my_q1_fullscan": {
        "pattern": "full table scan + aggregation (MySQL lineitem)",
        "duckdb": "SELECT " + Q1_SELECT + " FROM my.{sf}.lineitem WHERE l_shipdate <= DATE '1998-09-02' GROUP BY l_returnflag, l_linestatus ORDER BY 1, 2",
        "trino": "SELECT " + Q1_SELECT + " FROM mysql.{sf}.lineitem WHERE l_shipdate <= DATE '1998-09-02' GROUP BY l_returnflag, l_linestatus ORDER BY 1, 2",
        "direct": ("mysql", "SELECT " + Q1_SELECT + " FROM {sf}.lineitem WHERE l_shipdate <= DATE '1998-09-02' GROUP BY l_returnflag, l_linestatus ORDER BY 1, 2"),
    },
    "R5_pg_point_lookup": {
        "pattern": "point lookup by primary key (PostgreSQL)",
        "duckdb": "SELECT * FROM pg.{sf}.orders WHERE o_orderkey = 4000001",
        "trino": "SELECT * FROM postgresql.{sf}.orders WHERE o_orderkey = 4000001",
        "direct": ("postgres", "SELECT * FROM {sf}.orders WHERE o_orderkey = 4000001"),
    },
    "R6_my_join_same_db": {
        "pattern": "join of two tables in the same database (MySQL)",
        "duckdb": "SELECT c_mktsegment, count(*) AS orders, sum(o_totalprice) AS total FROM my.{sf}.customer c JOIN my.{sf}.orders o "
                  "ON c.c_custkey = o.o_custkey WHERE o_orderdate >= DATE '1997-01-01' GROUP BY c_mktsegment ORDER BY 1",
        "trino": "SELECT c_mktsegment, count(*) AS orders, sum(o_totalprice) AS total FROM mysql.{sf}.customer c JOIN mysql.{sf}.orders o "
                 "ON c.c_custkey = o.o_custkey WHERE o_orderdate >= DATE '1997-01-01' GROUP BY c_mktsegment ORDER BY 1",
        "direct": ("mysql", "SELECT c_mktsegment, count(*) AS orders, sum(o_totalprice) AS total FROM {sf}.customer c JOIN {sf}.orders o "
                   "ON c.c_custkey = o.o_custkey WHERE o_orderdate >= DATE '1997-01-01' GROUP BY c_mktsegment ORDER BY 1"),
    },
    "R7_pg_topn": {
        "pattern": "sort / TopN (PostgreSQL)",
        "duckdb": "SELECT o_orderkey, o_totalprice FROM pg.{sf}.orders ORDER BY o_totalprice DESC, o_orderkey LIMIT 20",
        "trino": "SELECT o_orderkey, o_totalprice FROM postgresql.{sf}.orders ORDER BY o_totalprice DESC, o_orderkey LIMIT 20",
        "direct": ("postgres", "SELECT o_orderkey, o_totalprice FROM {sf}.orders ORDER BY o_totalprice DESC, o_orderkey LIMIT 20"),
    },
    "R8_cross_pg_my": {
        "pattern": "cross-source join PostgreSQL orders x MySQL customer",
        "duckdb": "SELECT c_nationkey, count(*) AS n, sum(o_totalprice) AS total FROM my.{sf}.customer c JOIN pg.{sf}.orders o "
                  "ON c.c_custkey = o.o_custkey WHERE o_orderdate >= DATE '1998-01-01' GROUP BY c_nationkey ORDER BY 1",
        "trino": "SELECT c_nationkey, count(*) AS n, sum(o_totalprice) AS total FROM mysql.{sf}.customer c JOIN postgresql.{sf}.orders o "
                 "ON c.c_custkey = o.o_custkey WHERE o_orderdate >= DATE '1998-01-01' GROUP BY c_nationkey ORDER BY 1",
    },
    "R9_cross_s3_pg_my_q3": {
        "pattern": "cross-source join S3 Parquet x PostgreSQL x MySQL (TPC-H Q3)",
        "only_sf": ["sf1"],
        "duckdb": "SELECT l_orderkey, sum(l_extendedprice * (1 - l_discount)) AS revenue, o_orderdate, o_shippriority "
                  "FROM my.{sf}.customer c JOIN pg.{sf}.orders o ON c.c_custkey = o.o_custkey "
                  "JOIN read_parquet('s3://tpch/{sf}/parquet_multi/lineitem/*.parquet') l ON l.l_orderkey = o.o_orderkey "
                  "WHERE c_mktsegment = 'BUILDING' AND o_orderdate < DATE '1995-03-15' AND l_shipdate > DATE '1995-03-15' "
                  "GROUP BY l_orderkey, o_orderdate, o_shippriority ORDER BY revenue DESC, o_orderdate LIMIT 10",
        "trino": "SELECT l_orderkey, sum(l_extendedprice * (1 - l_discount)) AS revenue, o_orderdate, o_shippriority "
                 "FROM mysql.{sf}.customer c JOIN postgresql.{sf}.orders o ON c.c_custkey = o.o_custkey "
                 "JOIN hive.{sf}.lineitem l ON l.l_orderkey = o.o_orderkey "
                 "WHERE c_mktsegment = 'BUILDING' AND o_orderdate < DATE '1995-03-15' AND l_shipdate > DATE '1995-03-15' "
                 "GROUP BY l_orderkey, o_orderdate, o_shippriority ORDER BY revenue DESC, o_orderdate LIMIT 10",
    },
    "R10_pg_passthrough_agg": {
        "pattern": "aggregation pushed down explicitly (postgres_query) - DuckDB only",
        "duckdb": "SELECT * FROM postgres_query('pg', 'SELECT o_orderpriority, count(*) AS n, sum(o_totalprice) AS total FROM {sf}.orders "
                  "WHERE o_orderdate >= DATE ''1995-01-01'' AND o_orderdate < DATE ''1996-01-01'' GROUP BY o_orderpriority ORDER BY 1')",
    },
}


def render_file_query(q: dict, engine: str, source: str, sf: str) -> str:
    sql = q[engine]
    if engine == "duckdb":
        return sql.replace("{base}", DUCK_PATH[source].format(sf=sf))
    # drill: {t:relative/path}
    import re
    return re.sub(r"\{t:([^}]+)}", lambda m: DRILL_PATH[source].format(sf=sf, path=m.group(1)), sql)


def render_rdb_query(q: dict, engine: str, sf: str):
    v = q.get(engine)
    if v is None:
        return None
    if isinstance(v, tuple):
        return v[0], v[1].replace("{sf}", sf)
    return v.replace("{sf}", sf)
