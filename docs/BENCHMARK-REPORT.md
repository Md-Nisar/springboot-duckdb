# Benchmark report: DuckDB vs Apache Drill vs Trino

*Measured on 11 December 2026. This document is the readable version. Full tables, method and raw data are in [05-benchmark-results.md](05-benchmark-results.md) and [`benchmarks/results/`](../benchmarks/results).*

## The short version

- **Files on S3 and local disk.** DuckDB was **3 to 146 times faster than Apache Drill** on every query. It handled about **30 times more queries per second**. It failed **no** queries with 100 users at once, while Drill failed up to 74%. Drill also returned **wrong totals** on some decimal (money) columns.
- **MySQL and PostgreSQL.** DuckDB was **faster than Trino on 7 of 9 queries** (2 to 9 times) and as fast on the other 2. It handled **about twice as many queries per second**, using about **one sixth of the memory**.
- **Verdict:** replace Drill now. Replace Trino after a 2-week trial on copied production traffic.

![How many times faster DuckDB is, per query](img/speedup_overview.png)

---

## 1. What was tested

### 1.1 The engines

| Engine | Version | How it ran |
|---|---|---|
| **DuckDB** | 2.0.1 (JDBC driver 2.0.1.0) | Inside our Spring Boot 3.5.16 service on Java 25 (the POC in this repo) |
| **Apache Drill** | 1.22.0 | Single node ("embedded" mode), official Docker image |
| **Trino** | 484 | Single node (one server does everything), official Docker image |
| *Direct database* | PostgreSQL 17, MySQL 8.4 | The same query sent straight to the database, as a reference |

Drill and Trino ran as **single nodes** because that is how they run in production today.

### 1.2 The machine

| Item | Value |
|---|---|
| Host | Cloud virtual machine, Linux |
| CPU | 4 vCPU, Intel Xeon (virtualised), 2.7 GHz, AVX-512, 1 thread per core |
| RAM | 15 GB |
| Disk | Virtual SSD (virtio) |
| **Limit for each engine** | **2 vCPU and 6 GB RAM**, identical for DuckDB, Drill and Trino, and **only one engine running at a time** |
| Databases | PostgreSQL and MySQL, each limited to 2 vCPU and 3 GB RAM |
| S3 | MinIO (S3-compatible storage) on the same machine |

This machine is much smaller than a production server. **Read the results as "how the engines compare on equal hardware", not as the latency you will see in production.**

### 1.3 The data

The data is the industry-standard **TPC-H** benchmark data set: a sales database with orders, order line items, customers, parts and suppliers. It was generated in three sizes. "SF" (scale factor) is TPC-H's name for the size.

| Size | Approx. raw size | Order line items (largest table) | Orders | Customers |
|---|---|---|---|---|
| **SF0.1** ("small") | ~100 MB | 600,572 | 150,000 | 15,000 |
| **SF1** ("medium") | ~1 GB | 6,001,215 | 1,500,000 | 150,000 |
| **SF10** ("large") | ~10 GB | 59,986,052 | 15,000,000 | 1,500,000 |

Every size was stored in the formats Drill reads today:

| Format | What it is | SF1 size on disk |
|---|---|---|
| CSV | Plain text, one file per table | 1.1 GB |
| Parquet | Compressed columns, one file per table | 199 MB |
| Parquet, multi-file | The same data split across many files | 132 MB |
| Parquet, partitioned | Folders by year (`year=1995/…`), so engines can skip folders | 126 MB |
| JSON (NDJSON) | One JSON object per line (orders table) | 362 MB |

The same SF0.1 and SF1 data was also loaded into **PostgreSQL and MySQL** for the federation tests.

**Not tested:**
- **50 GB and 100 GB:** the test machine is too small.
- **Real AWS S3:** the test environment's network blocked it, so MinIO stood in for S3.

### 1.4 The queries

**Files (Drill's job today):**

| ID | What it does |
|---|---|
| F1 | Reads a whole table and summarises it (TPC-H query 1) |
| F2 | Finds a small subset of rows with a filter |
| F3 | Filters on the partition folder, so most files can be skipped |
| F4 | Reads many files at once with a wildcard path |
| F5 | Reads and summarises a large CSV file |
| F6 | Reads and summarises a JSON file |
| F7 | Joins three tables (TPC-H query 3) |
| F8 | Groups by a column with a very large number of distinct values (high-cardinality grouping) |
| F9 | Sorts every row (window function over the whole table) |

**Databases (Trino's job today):**

| ID | What it does |
|---|---|
| R1, R2 | Filtered summary on PostgreSQL (R1) and MySQL (R2) |
| R3, R4 | Full-table summary of 6 million rows on PostgreSQL (R3) and MySQL (R4) |
| R5 | Look up one row by its key (PostgreSQL) |
| R6 | Join two tables inside MySQL |
| R7 | Top 20 rows by value (PostgreSQL) |
| R8 | Join a PostgreSQL table with a MySQL table |
| R9 | Join S3 files, PostgreSQL and MySQL in one query |

### 1.5 How it was measured

- **Single-query speed:** each query ran once to warm up and then 3 times. We report the **middle (median) time** of the 3. At SF1, we also measured a **"cold" first run** after restarting the engine and clearing the operating system's file cache.
- **Many users:** 1, 5, 10, 25, 50 and 100 simulated users sent queries non-stop for 40 seconds per level. We counted completed queries per second, response times and failures.
- **Resources:** CPU and memory of each engine's container were sampled 5 times per second.
- **Correctness:** answers were compared across all engines.

---

## 2. Results: files (DuckDB vs Drill)

### 2.1 Speed on the large data set (~10 GB, S3)

![SF10 S3: DuckDB vs Drill](img/uc1_sf10_s3.png)

| Query | DuckDB | Drill | DuckDB is … |
|---|---|---|---|
| F1 Full-table summary | 0.9 s | 1 min 13 s | 79× faster |
| F2 Filtered subset | 0.3 s | 14 s | 43× faster |
| F3 Partition skip | 0.05 s | 2.1 s | 46× faster |
| F4 Many files | 0.1 s | 10 s | 87× faster |
| F5 Large CSV | 12 s | 40 s | 3.3× faster |
| F7 3-table join | 0.9 s | 17 s | 18× faster |
| F8 High-cardinality grouping | 1.5 s | 50 s | 34× faster |
| F9 Sort everything | 6.9 s | 4 min 48 s | 42× faster |

From local disk, both engines were about as fast as from MinIO, within ~20%.

### 2.2 First-run speed, with no caching (~1 GB)

DuckDB keeps recently read S3 data in memory, which helps repeat queries. To make sure that isn't the whole story, these are the **very first** runs after a restart:

| Query | DuckDB | Drill | DuckDB is … |
|---|---|---|---|
| F1 Full-table summary | 0.13 s | 18.4 s | 146× faster |
| F5 Large CSV | 1.4 s | 6.1 s | 4.5× faster |
| F6 JSON | 0.7 s | 3.1 s | 4.7× faster |
| F7 3-table join | 0.14 s | 5.5 s | 38× faster |
| F9 Sort everything | 0.6 s | 22 s | 35× faster |

### 2.3 Does it stay fast as data grows?

![Scaling with data size](img/uc1_scaling_s3.png)

Yes. Both engines slow down roughly in proportion to data size (10× the data takes about 10× the time). The gap between them stays the same at every size.

### 2.4 Many users at once

![Concurrency on files](img/concurrency_files.png)

| Users | DuckDB queries/sec | DuckDB slowest 5% wait | DuckDB failed | Drill queries/sec | Drill slowest 5% wait | Drill failed |
|---|---|---|---|---|---|---|
| 1 | 18.0 | 0.1 s | 0% | 0.3 | 7 s | 0% |
| 10 | 18.6 | 1.0 s | 0% | 0.6 | 28 s | 10% |
| 25 | 18.9 | 1.9 s | 0% | 0.7 | 47 s | 23% |
| 100 | 18.8 | 6.1 s | 0% | 0.6 | 54 s | **74%** |

- **DuckDB** keeps the same throughput however many users there are. Extra users simply wait in a queue, and nothing fails.
- **Drill** handles about 30× less work. From 10 users onward it starts dropping requests: its web server gives up after 30 seconds.

### 2.5 Correctness problems found in Drill

- **Wrong money totals.** On Parquet files in the older v1 format, Drill summed a price column to **21,613,617,472.23**. The correct answer, confirmed by DuckDB and by a second independent tool (pyarrow), is **21,615,929,280.24**.
- **Lost decimals.** On a revenue calculation, Drill returned **226,829,358,532** with no decimal places. The exact answer is **226,829,357,828.87**.
- **Log flood.** The same calculation made Drill write one warning per row: **11 GB of log files in 2 minutes**, which filled the disk.

---

## 3. Results: MySQL and PostgreSQL (DuckDB vs Trino)

### 3.1 Speed (~1 GB)

![SF1 databases: DuckDB vs Trino vs direct](img/uc2_sf1.png)

| Query | DuckDB | Trino | Database directly | DuckDB vs Trino |
|---|---|---|---|---|
| R1 Filtered summary (PostgreSQL) | 0.08 s | 0.39 s | 0.10 s | 4.8× faster |
| R2 Filtered summary (MySQL) | 0.26 s | 0.49 s | 0.26 s | 1.9× faster |
| R3 Full-table summary (PostgreSQL) | 2.0 s | 5.0 s | 3.8 s | 2.5× faster |
| R4 Full-table summary (MySQL) | 6.9 s | 6.5 s | 7.2 s | about the same |
| R5 Key lookup (PostgreSQL) | 0.011 s | 0.10 s | 0.006 s | 9.1× faster |
| R6 Join inside MySQL | 0.75 s | 0.71 s | 3.1 s | about the same |
| R7 Top 20 (PostgreSQL) | 0.16 s | 0.41 s | 0.33 s | 2.6× faster |
| R8 PostgreSQL × MySQL join | 0.18 s | 0.59 s | — | 3.3× faster |
| R9 S3 × PostgreSQL × MySQL join | 0.23 s | 1.8 s | — | 7.7× faster |

All three returned identical answers. DuckDB was often **faster than asking the database directly**, because it reads tables in parallel and summarises them with a faster engine.

### 3.2 Many users at once

![Concurrency on databases](img/concurrency_rdbms.png)

| Users | DuckDB queries/sec | DuckDB slowest 5% wait | DuckDB memory | Trino queries/sec | Trino slowest 5% wait | Trino memory |
|---|---|---|---|---|---|---|
| 1 | 8.1 | 0.3 s | 0.4 GB | 4.4 | 0.4 s | 2.5 GB |
| 10 | 19.8 | 1.1 s | 0.6 GB | 12.2 | 1.5 s | 2.6 GB |
| 50 | 20.1 | 3.3 s | 0.6 GB | 11.0 | 8.7 s | 3.5 GB |
| 100 | 20.1 | 6.1 s | 0.6 GB | 9.5 | 21 s | 4.2 GB |

- Neither engine failed any query.
- DuckDB did 1.6 to 2.1 times more work while using **less than half of its 2 CPUs**. The databases, not DuckDB, were the limit.
- Trino used its full 2 CPUs and up to 4.2 GB of memory, and got slower as users were added.

---

## 4. Resources and startup

| | DuckDB service | Drill | Trino |
|---|---|---|---|
| Time from start to first answer | 5.3 s | 6.8 s | 9.1 s |
| Memory when idle | 0.34 GB | 1.3 GB | 0.74 GB |
| Memory with 100 users | 0.6–0.75 GB | 3.4 GB | 4.2 GB |
| Largest single query (10 GB data) | 4.8 GB | 4.6 GB | not run at 10 GB |

Opening a DuckDB connection from Java takes **0.003 ms** once the service is running, so no connection pool is needed.

---

## 5. What this means, and what it doesn't

**It means:**
- **On equal hardware, DuckDB clearly beats Drill** at speed, capacity and correctness.
- **DuckDB is at least as good as single-node Trino** for our query patterns, and uses far less memory.

**It does not tell us:**
- **Exact production response times:** production hardware is bigger.
- **Behaviour at 50–100 GB, or on real AWS S3.** Both are tested during the rollout.
- **How *your* queries behave.** TPC-H is a standard stand-in. The 2-week trial alongside the current engines checks real queries before anything is switched off.

**Next:** [implementation guide](08-implementation-guide.md) · [sizing](06-sizing.md) · [decision and risks](07-production-readiness-and-decision.md)

## 6. Re-running the benchmark

```bash
python3 datasets/generate.py --sf 0.1 1 10      # create the data
docker compose up -d --build                    # start DuckDB service, MinIO, PostgreSQL, MySQL
docker compose --profile compare up -d          # start Drill and Trino
sh docker/drill/configure.sh && python3 benchmarks/setup_trino.py
./benchmarks/run_staged.sh                      # run everything (several hours on 4 vCPU; Drill at 10 GB is the slowest part)
python3 benchmarks/report.py                    # regenerate tables and charts
```
