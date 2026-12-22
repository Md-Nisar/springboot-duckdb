"""Which path does DuckDB 2.0.1 take for queries over ATTACHed PostgreSQL/MySQL, and what does it cost?"""
import time, duckdb
from common import connect, PW

Q = {
 "pg_filtered_agg": "SELECT o_orderpriority, count(*), sum(o_totalprice) FROM pg.public.orders WHERE o_orderdate >= DATE '1995-01-01' AND o_orderdate < DATE '1996-01-01' GROUP BY 1 ORDER BY 1",
 "pg_fullscan_agg_6M": "SELECT l_returnflag, l_linestatus, sum(l_quantity), sum(l_extendedprice*(1-l_discount)), avg(l_discount), count(*) FROM pg.public.lineitem WHERE l_shipdate <= DATE '1998-09-02' GROUP BY 1,2 ORDER BY 1,2",
 "pg_join_same_db": "SELECT o_orderpriority, count(*) FROM pg.public.orders o JOIN pg.public.lineitem l ON l.l_orderkey = o.o_orderkey WHERE o.o_orderdate >= DATE '1993-07-01' AND o.o_orderdate < DATE '1993-10-01' AND l.l_commitdate < l.l_receiptdate GROUP BY 1 ORDER BY 1",
 "pg_topn": "SELECT o_orderkey, o_totalprice FROM pg.public.orders ORDER BY o_totalprice DESC, o_orderkey LIMIT 20",
 "pg_point_lookup": "SELECT * FROM pg.public.orders WHERE o_orderkey = 4242",
 "my_join_same_db": "SELECT c_mktsegment, count(*), sum(o_totalprice) FROM my.shop.customer c JOIN my.shop.orders o ON c.c_custkey = o.o_custkey WHERE o_orderdate >= DATE '1997-01-01' GROUP BY 1 ORDER BY 1",
 "cross_pg_x_my": "SELECT c.c_mktsegment, count(*), sum(o.o_totalprice) FROM pg.public.orders o JOIN my.shop.customer c ON c.c_custkey = o.o_custkey WHERE o.o_orderdate >= DATE '1998-01-01' GROUP BY 1 ORDER BY 1",
}

def path(plan):
    if "Postgres Query" in plan or "MYSQL_QUERY" in plan or "Mysql Query" in plan:
        return "whole query sent to source"
    if "Postgres Scan" in plan or "Mysql Scan" in plan:
        return "scan (filters+projection) then DuckDB"
    return "?"

def best_ms(c, sql, n=5):
    c.sql(sql).fetchall()
    ts = []
    for _ in range(n):
        t = time.perf_counter(); c.sql(sql).fetchall(); ts.append(time.perf_counter() - t)
    return min(ts) * 1000

print("duckdb", duckdb.__version__)
c = connect()
print("\n## Secrets-based ATTACH: does the password show up in introspection?")
hits = [q for q in ["SELECT * FROM duckdb_databases()", "SELECT * FROM duckdb_secrets()", "SELECT * FROM duckdb_settings()"]
        if any(PW in str(v) for row in c.sql(q).fetchall() for v in row)]
print("duckdb_databases() path for pg/my:", c.sql("SELECT database_name, path FROM duckdb_databases() WHERE database_name IN ('pg','my') ORDER BY 1").fetchall())
print("password visible in:", hits or "nowhere")

res = {}
for remote in (True, False):
    c = connect(remote)
    for k, q in Q.items():
        plan = c.sql("EXPLAIN " + q).fetchall()[0][1]
        res[(k, remote)] = (path(plan), best_ms(c, q))
print("\n## Execution path and best-of-5 latency (ms)")
print(f"| query | pg/mysql_enable_remote_pushdown=true (default) | ms | =false | ms |")
print("|---|---|---|---|---|")
for k in Q:
    a, b = res[(k, True)], res[(k, False)]
    print(f"| {k} | {a[0]} | {a[1]:.1f} | {b[0]} | {b[1]:.1f} |")
