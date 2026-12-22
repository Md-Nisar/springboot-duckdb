# Phase 2 capability probes

Small, repeatable checks behind `docs/09-duckdb-capabilities-and-adoption.md`.
They run with the Python `duckdb` 2.0.1 package against throwaway containers:

```bash
docker run -d --name pgtest -e POSTGRES_PASSWORD=devpass -p 55432:5432 postgres:17
docker run -d --name mytest -e MYSQL_ROOT_PASSWORD=devpass -e MYSQL_DATABASE=shop -p 53306:3306 mysql:8.4
export DEV_DB_PASSWORD=devpass
python3 seed.py                      # TPC-H SF1: orders + lineitem -> PG, customer + orders -> MySQL
python3 pushdown_probe.py | tee pushdown_probe.txt
python3 quack_probe.py   | tee quack_probe.txt
docker rm -f pgtest mytest
```

The password is a local dev value for disposable containers; never reuse it.
