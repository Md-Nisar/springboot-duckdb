import os, duckdb
PW = os.environ.get("DEV_DB_PASSWORD", "devpass")
def connect(remote_pushdown=True):
    c = duckdb.connect()
    v = str(remote_pushdown).lower()
    c.execute(f"SET pg_enable_remote_pushdown={v}; SET mysql_enable_remote_pushdown={v}")
    c.execute(f"CREATE SECRET pgs (TYPE postgres, HOST '127.0.0.1', PORT 55432, USER 'postgres', PASSWORD '{PW}', DATABASE 'postgres')")
    c.execute(f"CREATE SECRET mys (TYPE mysql, HOST '127.0.0.1', PORT 53306, USER 'root', PASSWORD '{PW}', DATABASE 'shop')")
    c.execute("ATTACH '' AS pg (TYPE postgres, SECRET pgs, READ_ONLY)")
    c.execute("ATTACH '' AS my (TYPE mysql, SECRET mys, READ_ONLY)")
    return c
