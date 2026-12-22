import os, duckdb
PW = os.environ.get("DEV_DB_PASSWORD", "devpass")
c = duckdb.connect()
c.execute("CALL dbgen(sf=1)")
c.execute(f"CREATE SECRET pgs (TYPE postgres, HOST '127.0.0.1', PORT 55432, USER 'postgres', PASSWORD '{PW}', DATABASE 'postgres')")
c.execute(f"CREATE SECRET mys (TYPE mysql, HOST '127.0.0.1', PORT 53306, USER 'root', PASSWORD '{PW}', DATABASE 'shop')")
c.execute("ATTACH '' AS pg (TYPE postgres, SECRET pgs)")
c.execute("ATTACH '' AS my (TYPE mysql, SECRET mys)")
for t in ["orders", "lineitem"]:
    c.execute(f"DROP TABLE IF EXISTS pg.public.{t}")
    c.execute(f"CREATE TABLE pg.public.{t} AS SELECT * FROM {t}")
for t in ["customer", "orders"]:
    c.execute(f"DROP TABLE IF EXISTS my.shop.{t}")
    c.execute(f"CREATE TABLE my.shop.{t} AS SELECT * FROM {t}")
c.execute("CALL postgres_execute('pg', 'ALTER TABLE orders ADD PRIMARY KEY (o_orderkey)')")
c.execute("CALL postgres_execute('pg', 'ANALYZE')")
c.execute("CALL mysql_execute('my', 'ALTER TABLE orders ADD PRIMARY KEY (o_orderkey)')")
c.execute("CALL mysql_execute('my', 'ALTER TABLE customer ADD PRIMARY KEY (c_custkey)')")
print("seeded")
