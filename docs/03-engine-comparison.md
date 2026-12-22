# 03: DuckDB vs Apache Drill vs Presto/Trino

The comparison is for **our deployment model**: Drill and Presto/Trino each run as a **single node** in production, called from a Java 25 / Spring Boot 3.5 application. Evidence tags follow the research report:

- **[DOC]** documented
- **[POC]** measured in this repository ([05-benchmark-results.md](05-benchmark-results.md))
- **[ASSUMPTION]** reasoned but not measured

## 1. Summary

| | DuckDB 2.0.1 | Apache Drill 1.22 | Trino 484 (single node) |
|---|---|---|---|
| **UC1 files: per-query speed** | Fastest: 3.3–146× Drill at equal CPU/RAM [POC] | Slowest [POC] | Not measured on raw files (needs a metastore) |
| **UC1 files: throughput at 1–100 users** | ~18.8 QPS, flat, 0 failures [POC] | ~0.6 QPS, 10–74% REST failures from 10 users up [POC] | – |
| **UC1 correctness** | Exact DECIMAL results [POC] | Wrong sums on Parquet v1 decimals; scale loss on DECIMAL arithmetic [POC] | – |
| **UC2 RDBMS: per-query speed** | Faster than Trino on 7/9 queries, within 6% on 2 [POC] | Not evaluated (not used for UC2 today) | Baseline [POC] |
| **UC2 throughput at 1–100 users** | ~20 QPS, limited by the source DBs; 0.8 vCPU used [POC] | – | 4.4–12.2 QPS, CPU-bound, 0 failures [POC] |
| **Idle memory / startup** | 342 MB / 5.3 s (with Spring Boot) [POC] | 1.3 GB / 6.8 s [POC] | 0.74 GB / 9.1 s [POC] |
| **Pushdown into MySQL/PG** | Single-database queries: the whole query (joins, aggregates, TopN) is sent to the source by default in 2.0. Cross-source: filters and projections. Explicit pass-through (`postgres_query`, `mysql_query`) also available [DOC][POC, phase 2 probe] | Filters and projections [DOC] | Filters, projections, aggregates, joins, TopN [DOC] |
| **Workload management** | None built in. The POC adds a bounded pool, a queue (429 when full), per-query timeouts and cancel [POC] | Basic queues [DOC] | Resource groups, spill, fault-tolerant execution [DOC] |
| **Raw S3 files without a metastore** | Yes [DOC][POC] | Yes [DOC][POC] | No: needs Hive Metastore, Glue or a table-format catalog [DOC][POC] |
| **Scale-out** | More replicas (stateless); no distributed query [DOC] | Distributed drillbits + ZooKeeper (not used by us) | Coordinator + workers (not used by us) |
| **Java integration** | In-process JDBC; JNI; needs `--enable-native-access=ALL-UNNAMED` on Java 25 [POC] | REST or JDBC to a server | JDBC/HTTP to a server |
| **Project health** | Very active; 2.0 LTS supported to at least Oct 2027 [DOC] | No release since June 2025 [DOC] | Very active, frequent releases [DOC] |
| **Operational footprint** | A library inside our own service | A separate JVM server | A separate JVM server, plus a metastore for files |

## 2. Use case 1: S3 and local files (replacing Drill)

**DuckDB is better on every axis we measured.**

- **Speed.** Without caching (cold runs), DuckDB is 35–146× faster on Parquet and 4.5–4.7× faster on CSV/JSON at SF1. At SF10 (~10 GB), the warm ratio is 18–87× on Parquet and 3.3× on CSV [POC].
- **Concurrency.** It holds ~30× Drill's throughput, with no failures at 100 users [POC].
- **Memory.** It uses less memory: 0.4–1.6 GB peak at SF1 vs 1.5–2.3 GB for Drill on the same query [POC].
- **Correctness.** It is correct where Drill is not (§6.1 of the results). Drill's DECIMAL defects affect financial sums silently, and its per-row WARN logging filled 11 GB of disk in 2 minutes [POC].
- **Maintenance.** Drill has had no release for ~18 months [DOC], so these defects are unlikely to be fixed upstream.

**Where Drill could still be needed:**

- Drill storage plugins that DuckDB has no equivalent for. The plugins in use must be inventoried before migration.
- Drill-specific SQL functions and syntax in existing queries, such as `FLATTEN`, `KVGEN` and `dfs.` workspace paths. These need rewriting; see the migration plan in [07](07-production-readiness-and-decision.md).

## 3. Use case 2: MySQL and PostgreSQL federation (replacing single-node Presto/Trino)

**DuckDB is at least as good as single-node Trino on our query patterns, with far fewer resources:**

- 1.9–9× faster on filtered aggregations, point lookups, TopN and cross-source joins.
- Equal on full scans and same-database joins.
- 1.6–2.1× the throughput, with ~1/6 of the memory [POC].

**Trino's real advantages, and whether they matter to us:**

| Trino advantage | Matters on a single node? |
|---|---|
| Aggregate, join and TopN pushdown | **Sometimes.** It saves network transfer when a query aggregates a large remote table. In our measurement it did not make Trino faster (R4 full scan: Trino 6.5 s vs DuckDB 6.9 s; both moved the whole table). DuckDB 2.0 also sends single-database queries whole to the source by default, so this gap is smaller than first assessed; the phase 2 probe shows it is not always faster (MySQL join: 1.66 s pushed vs 1.10 s in DuckDB). |
| Resource groups and per-user quotas | **Yes, if we have multi-tenant SLAs.** The POC provides global admission control only. Per-tenant pools are a straightforward addition in the service ([06-sizing.md](06-sizing.md)). |
| Distributed execution | **No.** We do not run Trino distributed. |
| Fault-tolerant execution (retries with spooling) | **No** on one node: it needs exchange storage and multiple workers. |
| Large connector ecosystem | **Only if** sources other than MySQL/PG are federated. Inventory needed. |

**The open risk** is the lack of a verified public case of DuckDB replacing Trino as a shared, multi-user federated service [research §6.3]. Our own measurements are the evidence, which is why the decision for UC2 includes a shadow-traffic phase.

## 4. Fairness notes

- All engines had identical container limits: 2 vCPU and 6 GB.
- DuckDB and Drill were both called over REST. Trino was called through its own HTTP client.
- DuckDB's in-memory external file cache (on by default) helps its warm S3 runs. Cold runs are reported separately and still show 4.5–146×.
- Drill's concurrency failures came from its REST server's 30 s idle timeout. A JDBC client would queue instead of fail, but Drill's throughput would stay at ~0.6 QPS.
- Trino's memory settings follow its documentation for a 6 GB node (`-Xmx4G`, `query.max-memory-per-node=2800MB`). Tuning was not exhaustive for any engine.
