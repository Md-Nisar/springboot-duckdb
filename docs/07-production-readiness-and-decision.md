# 07: Production readiness, limitations and risks, migration strategy, Go/No-Go

## 1. Go/No-Go

| Use case | Decision | Condition |
|---|---|---|
| **UC1: replace Apache Drill** (S3 and local CSV/Parquet/JSON) | **GO** | Complete the production-readiness items marked *Required* in §2, then migrate as in §4 |
| **UC2: replace single-node Presto/Trino** (MySQL/PostgreSQL federation) | **CONDITIONAL GO** | Same, plus the shadow-traffic gate in [ADR-001 §5](adr/ADR-001-duckdb-query-engine.md#5-gate-for-decommissioning-trino-use-case-2) before Trino is turned off |
| Embed DuckDB inside the business application | **NO-GO** | Use the separate `duckdb-query-service` |

Summary of the evidence ([05](05-benchmark-results.md)):

- **Against Drill:** DuckDB is 3.3–146× faster, has ~30× the throughput under load and no failures, and returns correct DECIMAL results where Drill does not.
- **Against single-node Trino:** DuckDB is faster on 7 of 9 queries and equal on the other 2, with 1.6–2.1× the throughput and ~1/6 of the memory.
- **On Java 25 / Boot 3.5.16:** all 7 tests pass. One JVM flag is required.

UC2 is conditional for two reasons. No verified public reference exists for DuckDB as a shared, multi-user federation service. Our tests also used TPC-H data and patterns, not production queries.

## 2. Production readiness

### 2.1 Already in the POC

| Area | Implementation |
|---|---|
| Isolation | Separate Spring Boot service; DuckDB native memory capped with `memory_limit`; spill to a disk volume; `ExitOnOutOfMemoryError` |
| Admission control | Bounded platform-thread query pool (JNI calls pin virtual threads, so none are used for queries), bounded queue, HTTP 429 when full |
| Timeouts and cancel | Per-request deadline (max 900 s); `Statement.cancel()` on timeout; queued requests expire too |
| SQL safety | Parsed-statement check (`json_serialize_sql`): SELECT only, a single statement, and a denylist of file, HTTP and extension functions |
| Sandbox | `allowed_directories` limited to the data roots and S3 scopes; `enable_external_access=false` after bootstrap; `lock_configuration=true`; extension autoinstall off after bootstrap (bundled extensions still autoload); extensions bundled in the image |
| Credentials | S3 via DuckDB secrets (`credential_chain`, so instance role or IRSA, no keys in config); database users are read-only (`duck_reader`) |
| Observability | Micrometer metrics (latency, active, queued, rejected, timed out), `/actuator/health` with a DuckDB check, `/api/v1/engine/status` |
| Results | Row cap (`maxRows`), streamed result sets, type mapping for DECIMAL, dates, lists and structs |
| Tests | 7 integration tests on JDK 25 (`EngineTest`) |

### 2.2 Required before production

| # | Item | Why |
|---|---|---|
| R1 | **Authentication and authorisation** (OAuth2 resource server or mTLS, service-to-service) | The POC endpoints are unauthenticated |
| R2 | **Per-user/tenant data access rules**: which S3 prefixes and which database schemas each caller may read | DuckDB has no users or grants; the service must enforce them, e.g. a secret and ATTACH per role, or a catalogue of allowed views |
| R3 | **Audit log** of each query: caller, SQL hash, duration, rows, outcome | Compliance and incident analysis |
| R4 | **Query templates or a whitelist** for application traffic; ad-hoc SQL only for trusted roles | Smaller attack surface than free SQL, even with the guard |
| R5 | `max_temp_directory_size` and alerting on spill volume | A runaway query must not fill the node disk |
| R6 | ≥ 2 replicas, a PodDisruptionBudget, readiness that waits for extensions and ATTACH | Availability through deploys and crashes |
| R7 | Container image built with pinned extension versions; dependency and CVE scanning; DuckDB patch upgrades within the 2.0 LTS line | Supply chain; the network may block `extensions.duckdb.org` |
| R8 | Dashboards and alerts: p95 per query class, queue depth, 429 rate, RSS vs limit, OOM kills, spill bytes | Operate against the SLA |
| R9 | Load test with replayed production queries ([06 §5](06-sizing.md#5-what-to-measure-before-final-sizing)) | TPC-H is not our workload |
| R10 | Federation through **read replicas**, with per-database connection limits | DuckDB parallel scans open several connections per query |
| R11 | **Attach MySQL/PostgreSQL through DuckDB secrets** (`CREATE SECRET (TYPE postgres, …)` + `ATTACH '' AS pg (TYPE postgres, SECRET …)`), not a connection string with the password in it | Found in review: `duckdb_databases().path` returns the full ATTACH string, password included. The POC now denies `duckdb_databases()` in the SQL guard, but a denylist is a second line of defence, not the fix |

### 2.3 Recommended

- Per-tenant query pools, if different callers have different SLAs.
- A result cache for repeated dashboard queries.
- Materialise frequently federated RDBMS data to Parquet on S3 (DuckDB `COPY … TO`), to take load off operational databases.
- Spring Boot 4.x upgrade, or commercial support for 3.5 (OSS support ended 2026-06-30).

## 3. Limitations and risks

| # | Risk | Likelihood | Impact | Mitigation |
|---|---|---|---|---|
| 1 | A single query needs more than one node (very large joins/sorts at SF100+) | Medium | High | Memory-optimised nodes with NVMe spill; pre-aggregation; keep Trino for that query class if the gate fails. Not measured above SF10 |
| 2 | Native crash (segfault) or OOM kill takes a replica down | Low–medium (Atlan reported early segfaults) | Medium (in-flight queries fail; other replicas serve) | Separate service, replicas, client retry for idempotent reads, memory budget rules ([06](06-sizing.md)) |
| 3 | Cross-source joins move filtered rows over the network; single-database queries are pushed whole to the source (2.0 default), which moves the load onto that database | Medium | Medium | Read replicas; choose `*_enable_remote_pushdown` per source from measurements; pass-through functions; materialisation |
| 4 | No built-in WLM: a heavy user starves others | Medium | Medium | Admission control (done); per-tenant pools; per-query timeouts |
| 5 | Ad-hoc SQL abuses file, HTTP or extension features | Low with the sandbox | High | Guard + sandbox (done) + authN/Z + templates (R1–R4) |
| 6 | SQL dialect differences break migrated Drill/Trino queries | High | Low–medium | Query inventory, automated translation checks, result diffing in shadow mode |
| 7 | DuckDB version churn (2.0 is new; 2.x breaking changes) | Medium | Low–medium | Pin the LTS line; upgrade with the regression suite and result diffing |
| 8 | Java native-access restrictions tighten in future JDKs | Low | Medium | `--enable-native-access=ALL-UNNAMED` is set now; track JEP 472 follow-ups |
| 9 | Spring Boot 3.5 out of OSS support | Certain | Medium | Boot 4.x upgrade or commercial support (independent of DuckDB) |
| 10 | Real AWS S3 behaves differently from MinIO (latency, throttling, cost per request) | Medium | Medium | Re-run UC1 benchmarks from the target VPC; S3 gateway endpoint; rely on the file cache and partition pruning |
| 11 | Benchmark host smaller than production; 50/100 GB not measured | Certain | Medium | Shadow phase and production-like load test before final sizing |

## 4. Migration strategy

The pattern is **strangler + shadow traffic**, as Mode used to move to DuckDB [research §6].

```mermaid
flowchart LR
  A[App] --> G[QueryGateway interface]
  G -- primary --> L[Legacy engine<br/>Drill / Trino]
  G -. mirror (async) .-> D[duckdb-query-service]
  D --> C[(Result comparator<br/>+ metrics)]
  L --> C
```

| Phase | Duration (estimate) | Work | Exit criterion |
|---|---|---|---|
| 0. Inventory | 1–2 weeks | Export the Drill and Trino query logs; group them into query classes; list the storage plugins, connectors, UDFs and dialect features in use | Every class has an owner and a DuckDB translation plan |
| 1. Platform | 2–3 weeks | Productionise the POC service (R1–R10); deploy 2 replicas next to the legacy engines; introduce a `QueryGateway` abstraction in the app | Service passes load and security tests |
| 2. Shadow UC1 | 2 weeks | Mirror Drill traffic to DuckDB asynchronously; diff results and latency per class | ≥ 99% identical results (differences explained, e.g. Drill DECIMAL defects); p95 met |
| 3. Cut over UC1 | 1–2 weeks | Move classes to DuckDB primary one by one behind a feature flag; Drill on standby | All classes on DuckDB for 2 weeks without rollback |
| 4. Retire Drill | 1 week | Remove Drill, its plugins and its logs | — |
| 5. Shadow UC2 | ≥ 2 weeks | Mirror Trino traffic; diff; measure read-replica load | ADR-001 §5 gate |
| 6. Cut over UC2 | 2 weeks | Per class behind a flag; Trino on standby | Gate held for 2 weeks |
| 7. Retire or shrink Trino | 1 week | Decommission, or keep only for classes that failed the gate | — |

**Rollback:** each cut-over is a feature flag per query class, so going back is a configuration change while the legacy engine is still running. Engines are retired only after the standby period.

**Dialect notes for translation:**

- Drill: backtick identifiers become double quotes. `dfs.\`/path\`` becomes `read_parquet('s3://…')` or a view. `FLATTEN` becomes `unnest`. `KVGEN` becomes `map_entries`. Implicit casts are stricter in DuckDB.
- Trino: `catalog.schema.table` becomes the ATTACHed name `pg.schema.table` / `my.schema.table`. Most ANSI functions are the same; check date/time functions and `approx_*` names.

## 5. Deliverables checklist

| # | Deliverable | Location |
|---|---|---|
| 1 | Research report | [01-research-report.md](01-research-report.md) |
| 2 | References and industry adoption | [01 §6](01-research-report.md#6-industry-adoption) |
| 3 | Architecture diagrams | [02-architecture-assessment.md](02-architecture-assessment.md), §4 above |
| 4 | ADR | [adr/ADR-001-duckdb-query-engine.md](adr/ADR-001-duckdb-query-engine.md) |
| 5 | Engine comparison | [03-engine-comparison.md](03-engine-comparison.md) |
| 6 | POC code | [poc/duckdb-query-service](../poc/duckdb-query-service) |
| 7 | Docker files | [docker-compose.yml](../docker-compose.yml), [docker/](../docker) |
| 8 | Datasets and init scripts | [datasets/generate.py](../datasets/generate.py), [docker/postgres](../docker/postgres), [docker/mysql](../docker/mysql) |
| 9 | REST API docs | [04-rest-api.md](04-rest-api.md) |
| 10 | Benchmark results and charts | [05-benchmark-results.md](05-benchmark-results.md), [benchmarks/results](../benchmarks/results) |
| 11 | Sizing | [06-sizing.md](06-sizing.md) |
| 12 | Production readiness | §2 |
| 13 | Limitations and risks | §3 |
| 14 | Migration strategy | §4 |
| 15 | Go/No-Go | §1 |
| — | Implementation guide | [08-implementation-guide.md](08-implementation-guide.md) |
| — | Readable benchmark report | [BENCHMARK-REPORT.md](BENCHMARK-REPORT.md) |
| — | Phase 2: capabilities and industry adoption | [09-duckdb-capabilities-and-adoption.md](09-duckdb-capabilities-and-adoption.md) |
