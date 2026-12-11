#!/usr/bin/env python3
"""Benchmark harness: DuckDB (Spring Boot service) vs Apache Drill vs Trino.

All engines run in containers with identical CPU/memory limits (docker-compose ENGINE_CPUS/ENGINE_MEM) and are
called over HTTP from this client, so end-to-end latency includes one HTTP round trip for every engine.
Only the engine under test is running during its measurements (others are stopped) to avoid interference.

Resource metrics are read from cgroup v1 / procfs for the engine container (and MinIO / PostgreSQL / MySQL):
  cpu_avg_pct / cpu_peak_pct : CPU of the engine container (100 = one core)
  mem_peak_rss_mb            : peak RSS (memory.stat total_rss) of the engine container
  net_rx_mb                  : bytes received by the engine container (S3 / database reads)
  disk_read_mb               : block-device reads by engine processes (/proc/<pid>/io read_bytes)
  minio_tx_mb                : bytes sent by MinIO (= S3 read volume), s3_read_mbps = minio_tx_mb / seconds

Modes:
  single       single-user latency matrix (cold + warm runs)
  concurrency  closed-loop virtual users (1..100) for a fixed duration, mixed query set
  startup      time from container start to first successful query
"""
import argparse
import json
import os
import random
import shutil
import statistics
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import requests

import queries as Q

PROJECT = os.environ.get("COMPOSE_PROJECT", "springboot-duckdb")
COMPOSE = ["docker", "compose", "-p", PROJECT]
CONTAINER = {"duckdb": "duckdb-service", "drill": "drill", "trino": "trino"}
URL = {"duckdb": "http://localhost:8080", "drill": "http://localhost:8047", "trino": "http://localhost:8081"}
QUERY_TIMEOUT = 900
MIN_FREE_DISK = int(os.environ.get("MIN_FREE_DISK_GB", "4")) * 1024 ** 3


# ----------------------------------------------------------------------------------------------- engines
class EngineError(Exception):
    pass


def run_duckdb(sql, session=None):
    s = session or requests
    r = s.post(URL["duckdb"] + "/api/v1/query", json={"sql": sql, "maxRows": 1000, "timeoutSeconds": QUERY_TIMEOUT},
               timeout=QUERY_TIMEOUT + 30)
    d = r.json()
    if r.status_code != 200:
        raise EngineError(f"{r.status_code} {d.get('title')}: {str(d.get('detail'))[:300]}")
    return d["rows"], d["timings"]["executionMs"]


def run_direct(target, sql, session=None):
    s = session or requests
    r = s.post(URL["duckdb"] + f"/api/v1/direct/{target}", json={"sql": sql, "maxRows": 1000}, timeout=QUERY_TIMEOUT + 30)
    d = r.json()
    if r.status_code != 200:
        raise EngineError(f"{r.status_code} {d.get('title')}: {str(d.get('detail'))[:300]}")
    return d["rows"], d["timings"]["executionMs"]


def run_drill(sql, session=None):
    s = session or requests
    r = s.post(URL["drill"] + "/query.json", json={"queryType": "SQL", "query": sql, "autoLimit": 1000},
               timeout=QUERY_TIMEOUT + 30)
    try:
        d = r.json()
    except ValueError:
        raise EngineError(f"{r.status_code} non-JSON response: {r.text[:300]}")
    if r.status_code != 200 or d.get("queryState") not in (None, "COMPLETED"):
        raise EngineError(f"{r.status_code} {str(d.get('errorMessage', d))[:300]}")
    cols = d.get("columns", [])
    return [[row.get(c) for c in cols] for row in d.get("rows", [])], None


_trino_local = threading.local()


def run_trino(sql, session=None):
    import trino
    if not hasattr(_trino_local, "conn"):
        _trino_local.conn = trino.dbapi.connect(host="localhost", port=8081, user="bench",
                                                request_timeout=QUERY_TIMEOUT + 30)
    cur = _trino_local.conn.cursor()
    try:
        cur.execute(sql)
        return cur.fetchall(), None
    except Exception as e:
        raise EngineError(str(e)[:300])


RUNNERS = {"duckdb": run_duckdb, "drill": run_drill, "trino": run_trino}


# ----------------------------------------------------------------------------------------------- containers
def container_id(service):
    out = subprocess.run(COMPOSE + ["ps", "-q", service], capture_output=True, text=True).stdout.strip()
    return out or None


def ensure_only(engine, all_engines=("duckdb", "drill", "trino")):
    """Stop the other engines, start this one, wait until ready."""
    for e in all_engines:
        if e != engine and container_id(CONTAINER[e]):
            subprocess.run(COMPOSE + ["--profile", "compare", "stop", CONTAINER[e]], capture_output=True)
    if not running(CONTAINER[engine]):
        start_engine(engine)


def running(service):
    cid = container_id(service)
    if not cid:
        return False
    st = subprocess.run(["docker", "inspect", "-f", "{{.State.Running}}", cid], capture_output=True, text=True).stdout
    return st.strip() == "true"


def wait_ready(engine, timeout=300):
    probe = {"duckdb": "SELECT 1", "drill": "SELECT 1 FROM (VALUES(1))", "trino": "SELECT 1"}[engine]
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            if engine == "trino":
                info = requests.get(URL["trino"] + "/v1/info", timeout=2).json()
                if info.get("starting"):
                    raise EngineError("starting")
            RUNNERS[engine](probe)
            return time.time() - t0
        except Exception:
            time.sleep(0.25)
    raise TimeoutError(f"{engine} not ready after {timeout}s")


def start_engine(engine):
    subprocess.run(COMPOSE + ["--profile", "compare", "up", "-d", CONTAINER[engine]], capture_output=True, check=True)
    t = wait_ready(engine)
    if engine == "drill":
        subprocess.run(["sh", "docker/drill/configure.sh"], capture_output=True, env={**os.environ, "DRILL_URL": URL["drill"]})
    return t


def restart_engine(engine):
    subprocess.run(COMPOSE + ["--profile", "compare", "stop", CONTAINER[engine]], capture_output=True, check=True)
    drop_page_cache()
    t0 = time.time()
    subprocess.run(COMPOSE + ["--profile", "compare", "up", "-d", CONTAINER[engine]], capture_output=True, check=True)
    wait_ready(engine)
    ready = time.time() - t0
    if engine == "drill":
        subprocess.run(["sh", "docker/drill/configure.sh"], capture_output=True, env={**os.environ, "DRILL_URL": URL["drill"]})
    return ready


def drop_page_cache():
    try:
        subprocess.run(["sync"])
        with open("/proc/sys/vm/drop_caches", "w") as f:
            f.write("3")
        return True
    except OSError:
        return False


# ----------------------------------------------------------------------------------------------- sampling
class Sampler:
    """Samples cgroup/procfs counters of the engine container (+ MinIO) every `interval` seconds."""

    def __init__(self, service, interval=0.2):
        self.service = service
        self.disk_abort = False
        self.cid = container_id(service)
        self.minio = container_id("minio")
        self.interval = interval
        self.samples = []
        self._stop = threading.Event()

    def _read(self, path, default=0):
        try:
            with open(path) as f:
                return f.read()
        except OSError:
            return default

    def _cpu_ns(self, cid):
        return int(self._read(f"/sys/fs/cgroup/cpuacct/docker/{cid}/cpuacct.usage", "0") or 0)

    def _rss(self, cid):
        for line in str(self._read(f"/sys/fs/cgroup/memory/docker/{cid}/memory.stat", "")).splitlines():
            if line.startswith("total_rss "):
                return int(line.split()[1])
        return 0

    def _pids(self, cid):
        return [p for p in str(self._read(f"/sys/fs/cgroup/memory/docker/{cid}/cgroup.procs", "")).split() if p]

    def _disk_read(self, cid):
        total = 0
        for p in self._pids(cid):
            for line in str(self._read(f"/proc/{p}/io", "")).splitlines():
                if line.startswith("read_bytes:"):
                    total += int(line.split()[1])
        return total

    def _net(self, cid):
        pids = self._pids(cid)
        if not pids:
            return 0, 0
        for line in str(self._read(f"/proc/{pids[0]}/net/dev", "")).splitlines():
            if "eth0:" in line:
                parts = line.split(":")[1].split()
                return int(parts[0]), int(parts[8])
        return 0, 0

    def snapshot(self):
        rx, _ = self._net(self.cid)
        _, mtx = self._net(self.minio) if self.minio else (0, 0)
        return {"t": time.time(), "cpu": self._cpu_ns(self.cid), "rss": self._rss(self.cid), "rx": rx,
                "disk": self._disk_read(self.cid), "minio_tx": mtx}

    def _loop(self):
        while not self._stop.is_set():
            self.samples.append(self.snapshot())
            if self.service and shutil.disk_usage("/").free < MIN_FREE_DISK:
                # Spill files are about to exhaust the host disk: kill the engine, the query fails and is recorded.
                self.disk_abort = True
                subprocess.run(COMPOSE + ["--profile", "compare", "kill", self.service], capture_output=True)
                self._stop.set()
            self._stop.wait(self.interval)

    def __enter__(self):
        self.samples = [self.snapshot()]
        self._thr = threading.Thread(target=self._loop, daemon=True)
        self._thr.start()
        return self

    def __exit__(self, *a):
        self._stop.set()
        self._thr.join()
        self.samples.append(self.snapshot())

    def summary(self):
        s = self.samples
        if len(s) < 2:
            return {}
        dt = s[-1]["t"] - s[0]["t"]
        cpu_pcts = [(b["cpu"] - a["cpu"]) / 1e9 / max(b["t"] - a["t"], 1e-6) * 100 for a, b in zip(s, s[1:])]
        mb = 1024 * 1024
        minio = (s[-1]["minio_tx"] - s[0]["minio_tx"]) / mb
        return {
            "seconds": round(dt, 3),
            "cpu_avg_pct": round((s[-1]["cpu"] - s[0]["cpu"]) / 1e9 / max(dt, 1e-6) * 100, 1),
            "cpu_peak_pct": round(max(cpu_pcts), 1) if cpu_pcts else None,
            "mem_peak_rss_mb": round(max(x["rss"] for x in s) / mb, 1),
            "mem_start_rss_mb": round(s[0]["rss"] / mb, 1),
            "net_rx_mb": round((s[-1]["rx"] - s[0]["rx"]) / mb, 2),
            "disk_read_mb": round((s[-1]["disk"] - s[0]["disk"]) / mb, 2),
            "minio_tx_mb": round(minio, 2),
            "s3_read_mbps": round(minio / dt, 1) if dt > 0 else None,
        }


# ----------------------------------------------------------------------------------------------- helpers
def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def pct(values, p):
    if not values:
        return None
    v = sorted(values)
    k = (len(v) - 1) * p / 100
    f, c = int(k), min(int(k) + 1, len(v) - 1)
    return v[f] + (v[c] - v[f]) * (k - f)


def fingerprint(rows):
    """Small, order-sensitive result fingerprint to check cross-engine equivalence."""
    if not rows:
        return "0 rows"
    first = rows[0]
    nums = []
    for x in first:
        try:
            nums.append(round(float(x), 0))
        except (TypeError, ValueError):
            nums.append(str(x).strip())
    return f"{len(rows)} rows; first={nums[:4]}"


def timed(engine_fn, sql, service):
    with Sampler(service) as s:
        t0 = time.perf_counter()
        err, rows, server_ms = None, None, None
        try:
            rows, server_ms = engine_fn(sql)
        except Exception as e:  # noqa: BLE001
            err = str(e)[:300]
        elapsed = time.perf_counter() - t0
    if s.disk_abort:
        err = f"ABORTED: free disk fell below {MIN_FREE_DISK // 1024 ** 3} GB (engine spill); engine killed"
        start_engine(next(e for e, svc in CONTAINER.items() if svc == service))
    return {"latency_s": round(elapsed, 4), "server_ms": server_ms, "error": err,
            "result": fingerprint(rows) if rows is not None else None, **s.summary()}


def append(path, rec):
    with open(path, "a") as f:
        f.write(json.dumps(rec) + "\n")


# ----------------------------------------------------------------------------------------------- modes
def mode_single(args):
    for engine in args.engines:
        ensure_only(engine)
        workload = []
        if args.usecase in ("files", "all") and engine in ("duckdb", "drill"):
            for sf in args.sf:
                for src in args.sources:
                    for qid, q in Q.FILE_QUERIES.items():
                        if q.get("max_sf") and sf == "sf10" and q["max_sf"] == "sf1":
                            continue
                        if src == "s3" and sf == "sf10" and qid in ("F5_csv_fullscan",) and False:
                            continue
                        workload.append(("files", sf, src, qid, Q.render_file_query(q, engine, src, sf)))
        if args.usecase in ("rdbms", "all") and engine in ("duckdb", "trino"):
            for sf in [s for s in args.sf if s in ("sf0_1", "sf1")]:
                for qid, q in Q.RDB_QUERIES.items():
                    if q.get("only_sf") and sf not in q["only_sf"]:
                        continue
                    sql = Q.render_rdb_query(q, engine, sf)
                    if sql:
                        workload.append(("rdbms", sf, "rdbms", qid, sql))
                    if engine == "duckdb" and args.direct and q.get("direct"):
                        target, dsql = Q.render_rdb_query(q, "direct", sf)
                        workload.append(("rdbms", sf, "direct-" + target, qid, ("direct", target, dsql)))
        done = set()
        if args.resume and os.path.exists(args.out):
            for line in open(args.out):
                r = json.loads(line)
                if r.get("mode") == "single":
                    done.add((r["engine"], r["sf"], r["source"], r["query"]))
        for (uc, sf, src, qid, sql) in workload:
            if args.only and not any(o in qid for o in args.only):
                continue
            label0 = src if isinstance(sql, tuple) else engine
            if (label0, sf, src, qid) in done:
                continue
            if isinstance(sql, tuple):
                fn = lambda s, t=sql[1]: run_direct(t, s)  # noqa: E731
                sql = sql[2]
                label = src
            else:
                fn = RUNNERS[engine]
                label = engine
            runs = []
            cold = None
            if args.cold and sf in args.cold:
                restart_s = restart_engine(engine)
                cold = timed(fn, sql, CONTAINER[engine])
                cold["restart_to_ready_s"] = round(restart_s, 2)
            else:
                timed(fn, sql, CONTAINER[engine])  # warm-up, discarded
            if cold and cold.get("error", "") and cold["error"].startswith("ABORTED"):
                runs.append(cold)
            else:
                for _ in range(args.reps):
                    runs.append(timed(fn, sql, CONTAINER[engine]))
                    if runs[-1]["error"] and runs[-1]["error"].startswith("ABORTED"):
                        break
            ok = [r for r in runs if not r["error"]]
            lat = [r["latency_s"] for r in ok]
            rec = {"ts": now(), "mode": "single", "usecase": uc, "engine": label, "sf": sf, "source": src, "query": qid,
                   "pattern": (Q.FILE_QUERIES.get(qid) or Q.RDB_QUERIES.get(qid))["pattern"],
                   "cold": cold, "runs": runs, "errors": len(runs) - len(ok),
                   "warm_median_s": round(statistics.median(lat), 4) if lat else None,
                   "warm_min_s": round(min(lat), 4) if lat else None,
                   "cpu_avg_pct": statistics.median([r["cpu_avg_pct"] for r in ok]) if ok else None,
                   "mem_peak_rss_mb": max([r["mem_peak_rss_mb"] for r in ok]) if ok else None,
                   "net_rx_mb": statistics.median([r["net_rx_mb"] for r in ok]) if ok else None,
                   "s3_read_mbps": statistics.median([r["s3_read_mbps"] or 0 for r in ok]) if ok else None,
                   "result": ok[0]["result"] if ok else runs[0]["error"]}
            append(args.out, rec)
            print(f"[{label:16}] {sf:6} {src:14} {qid:30} warm={rec['warm_median_s']}s "
                  f"cold={(cold or {}).get('latency_s')} err={rec['errors']} {rec['result'][:60] if rec['result'] else ''}",
                  flush=True)


def mode_concurrency(args):
    global QUERY_TIMEOUT
    QUERY_TIMEOUT = args.request_timeout
    for engine in args.engines:
        ensure_only(engine)
        if args.usecase == "files":
            pool = [(qid, Q.render_file_query(Q.FILE_QUERIES[qid], engine, "s3", args.sf[0]))
                    for qid in ("F2_parquet_selective", "F3_parquet_partition_pruning", "F1_parquet_q1_fullscan", "F7_parquet_join_q3")]
        else:
            pool = [(qid, Q.render_rdb_query(Q.RDB_QUERIES[qid], engine, args.sf[0]))
                    for qid in ("R1_pg_filtered_agg", "R2_my_filtered_agg", "R5_pg_point_lookup", "R8_cross_pg_my")]
        for qid, sql in pool:  # warm caches once
            try:
                RUNNERS[engine](sql)
            except Exception as e:  # noqa: BLE001
                print("warmup error", engine, qid, e)
        for users in args.users:
            results = []
            lock = threading.Lock()
            deadline = time.time() + args.duration

            def user(uid):
                rnd = random.Random(uid)
                sess = requests.Session()
                while time.time() < deadline:
                    qid, sql = pool[rnd.randrange(len(pool))]
                    t0 = time.perf_counter()
                    err = None
                    try:
                        RUNNERS[engine](sql, sess) if engine != "trino" else RUNNERS[engine](sql)
                    except Exception as e:  # noqa: BLE001
                        err = str(e)[:200]
                    with lock:
                        results.append((qid, time.perf_counter() - t0, err, time.time()))

            with Sampler(CONTAINER[engine]) as s:
                t_start = time.time()
                with ThreadPoolExecutor(max_workers=users) as ex:
                    list(ex.map(user, range(users)))
                wall = time.time() - t_start
            ok = [r for r in results if not r[2]]
            lat = [r[1] for r in ok]
            errs = [r[2] for r in results if r[2]]
            rec = {"ts": now(), "mode": "concurrency", "usecase": args.usecase, "engine": engine, "sf": args.sf[0],
                   "users": users, "duration_s": round(wall, 1), "completed": len(ok), "failed": len(errs),
                   "failure_rate": round(len(errs) / max(len(results), 1), 4),
                   "qps": round(len(ok) / wall, 3), "lat_p50_s": pct(lat, 50), "lat_p95_s": pct(lat, 95),
                   "lat_p99_s": pct(lat, 99), "lat_max_s": max(lat) if lat else None,
                   "error_samples": sorted(set(e[:120] for e in errs))[:3], **s.summary()}
            append(args.out, rec)
            print(f"[{engine}] users={users:3} qps={rec['qps']:7} p50={rec['lat_p50_s'] and round(rec['lat_p50_s'], 3)} "
                  f"p95={rec['lat_p95_s'] and round(rec['lat_p95_s'], 3)} fail={rec['failure_rate']} "
                  f"cpu={rec.get('cpu_avg_pct')} rss={rec.get('mem_peak_rss_mb')}MB", flush=True)
            time.sleep(3)


def mode_startup(args):
    for engine in args.engines:
        ensure_only(engine)
        for i in range(args.reps):
            ready = restart_engine(engine)
            rss = Sampler(CONTAINER[engine]).snapshot()["rss"] / 1024 / 1024
            rec = {"ts": now(), "mode": "startup", "engine": engine, "run": i, "start_to_first_query_s": round(ready, 2),
                   "idle_rss_mb": round(rss, 1)}
            append(args.out, rec)
            print(rec, flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["single", "concurrency", "startup"])
    ap.add_argument("--engines", nargs="+", default=["duckdb"])
    ap.add_argument("--usecase", choices=["files", "rdbms", "all"], default="all")
    ap.add_argument("--sf", nargs="+", default=["sf1"])
    ap.add_argument("--sources", nargs="+", default=["s3", "local"])
    ap.add_argument("--reps", type=int, default=3)
    ap.add_argument("--cold", nargs="*", default=[], help="scale factors for which a cold run (restart + drop caches) is measured")
    ap.add_argument("--direct", action="store_true", help="also run direct MySQL/PostgreSQL baselines")
    ap.add_argument("--only", nargs="*")
    ap.add_argument("--resume", action="store_true", help="skip (engine, sf, source, query) already in --out")
    ap.add_argument("--users", nargs="+", type=int, default=[1, 5, 10, 25, 50, 100])
    ap.add_argument("--duration", type=int, default=40)
    ap.add_argument("--request-timeout", type=int, default=120, help="per-request timeout in concurrency mode")
    ap.add_argument("--out", default="benchmarks/results/results.jsonl")
    args = ap.parse_args()
    os.makedirs(os.path.dirname(args.out), exist_ok=True)
    {"single": mode_single, "concurrency": mode_concurrency, "startup": mode_startup}[args.mode](args)


if __name__ == "__main__":
    main()
