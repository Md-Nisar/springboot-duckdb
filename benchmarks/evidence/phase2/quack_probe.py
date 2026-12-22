"""DuckDB 2.0 Quack client-server: concurrent writers from separate clients, token auth."""
import subprocess, sys, time, threading, duckdb, os, tempfile
srv = r'''
import duckdb, time, sys
c = duckdb.connect(sys.argv[1]); c.execute("INSTALL quack; LOAD quack")
c.execute("CREATE OR REPLACE TABLE t AS SELECT range AS i FROM range(1000000)")
c.execute("CALL quack_serve(token='probe-token')"); print("ready", flush=True); time.sleep(30)
'''
db = os.path.join(tempfile.mkdtemp(), "srv.db")
p = subprocess.Popen([sys.executable, "-c", srv, db], stdout=subprocess.PIPE, text=True)
p.stdout.readline()
def client(n, out):
    c = duckdb.connect(); c.execute("LOAD quack")
    c.execute("ATTACH 'quack:localhost' AS qk (TOKEN 'probe-token')")
    for j in range(25):
        c.execute(f"INSERT INTO qk.t VALUES ({10_000_000 + n*100 + j})")
    t = time.perf_counter(); s = c.sql("SELECT sum(i) FROM qk.t").fetchall()[0][0]
    out.append((n, round((time.perf_counter() - t) * 1000, 1)))
out = []; th = [threading.Thread(target=client, args=(i, out)) for i in range(8)]
t0 = time.perf_counter(); [t.start() for t in th]; [t.join() for t in th]
c = duckdb.connect(); c.execute("LOAD quack"); c.execute("ATTACH 'quack:localhost' AS qk (TOKEN 'probe-token')")
print("8 clients x 25 INSERTs each, elapsed %.2f s" % (time.perf_counter() - t0))
print("rows after:", c.sql("SELECT count(*) FROM qk.t").fetchall()[0][0], "(expected 1000200)")
print("per-client sum(i) over 1M rows, ms:", sorted(x[1] for x in out))
try:
    b = duckdb.connect(); b.execute("LOAD quack"); b.execute("ATTACH 'quack:localhost' AS qk (TOKEN 'wrong')"); b.sql("SELECT 1 FROM qk.t LIMIT 1").fetchall()
    print("wrong token: ACCEPTED (bad)")
except Exception as e:
    print("wrong token ->", str(e).splitlines()[0][:100])
p.terminate()
