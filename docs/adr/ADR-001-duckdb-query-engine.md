# ADR-001: Adopt DuckDB as the query engine for file/S3 analytics and MySQL/PostgreSQL federation

| | |
|---|---|
| Status | **Proposed**: accepted for Use Case 1; accepted for Use Case 2 subject to the shadow-traffic gate in §5 |
| Date | 2026-12-11 |
| Context documents | [01 research](../01-research-report.md), [02 architecture](../02-architecture-assessment.md), [03 comparison](../03-engine-comparison.md), [05 benchmarks](../05-benchmark-results.md), [06 sizing](../06-sizing.md), [07 decision](../07-production-readiness-and-decision.md) |

## 1. Context

A Java 25 / Spring Boot 3.5 application uses two single-node engines today:

- **Apache Drill** queries CSV, Parquet and JSON on S3 and local storage.
- **Presto/Trino** federates MySQL and PostgreSQL.

Two separate JVM servers, with two SQL dialects, have to be run, patched and sized. Drill has had no release since June 2025.

## 2. Decision

1. **Use Case 1 (files on S3 and local storage):** replace Drill with DuckDB 2.0.1 LTS (`org.duckdb:duckdb_jdbc:2.0.1.0`). It runs in a dedicated **`duckdb-query-service`** (architecture Option B1, replicated as Option C). Drill is retired after migration.
2. **Use Case 2 (MySQL/PostgreSQL federation):** serve it from the same DuckDB query service, and run single-node Trino **in parallel during a shadow-traffic period**. Trino is decommissioned when the gate in §5 is met; it is kept only for query classes that fail the gate.
3. **DuckDB will not be embedded in the business application** (Option A rejected). A native crash or OOM kill must not take business functions down.

This refines the preliminary recommendation in [02 §6](../02-architecture-assessment.md#6-preliminary-recommendation): it was Option D (hybrid with a permanently reduced Trino). The measurements and the confirmation that production Trino runs on a single node show that a permanent Trino role is not justified by performance. Trino stays only as a fallback until the shadow phase proves parity.

## 3. Rationale (evidence)

| Driver | Evidence |
|---|---|
| UC1 speed | 3.3–146× faster than Drill at equal CPU/RAM, SF0.1–SF10, S3 and local, cold and warm [POC] |
| UC1 concurrency | 18.8 QPS flat, 0 failures at 100 users, vs Drill's 0.6 QPS and up to 74% failed requests [POC] |
| UC1 correctness | Drill returns wrong DECIMAL sums on Parquet v1 files and loses DECIMAL scale; DuckDB is exact [POC] |
| UC2 speed and throughput | Faster than single-node Trino on 7 of 9 queries and within 6% on 2; 1.6–2.1× the throughput with ~1/6 of the memory [POC] |
| Java 25 | Runs on Temurin 25 / Boot 3.5.16 with one JVM flag (`--enable-native-access=ALL-UNNAMED`) [POC] |
| Footprint | A library in our own service: no extra server, no metastore; idle 342 MB [POC] |
| Support horizon | DuckDB 2.0 LTS is supported to at least October 2027 [DOC]; Drill is stagnant [DOC] |

## 4. Consequences

**Positive**

- One SQL dialect and one engine for files and databases, including cross-source joins (S3 × PG × MySQL in one query).
- Less infrastructure: two JVM servers and a Hive metastore (needed for Trino on S3) are removed.
- The application owns admission control, timeouts, auditing and security policy in code, using the service built in the POC.

**Negative, and how each is mitigated**

| Consequence | Mitigation |
|---|---|
| No distributed execution: a single query is bounded by one node | Memory-optimised nodes with local NVMe for spill ([06](../06-sizing.md)); scale out with stateless replicas; route the rare very large queries to pre-aggregated data |
| No built-in workload management | Bounded query pool, queue with 429 responses, per-query deadlines and cancel (implemented); per-tenant pools if needed |
| Cross-source RDBMS queries push down only filters and projections (single-database queries are sent whole by default in 2.0, which moves load onto the source) | Point federation at read replicas; use `postgres_query()` / `mysql_query()` pass-through for heavy aggregates; materialise hot data to Parquet where possible |
| Native code in the JVM | Dedicated service; container memory = heap + non-heap + `memory_limit` + headroom; `ExitOnOutOfMemoryError`; at least 2 replicas |
| Ad-hoc SQL can reach files, HTTP and extensions | SELECT-only guard on the parsed statement, function denylist, `allowed_directories`, `enable_external_access=false`, `lock_configuration=true`, extensions pre-bundled (implemented in the POC) |
| Spring Boot 3.5 is past OSS end of life (2026-06-30) | Not caused by this decision; the integration is plain JDBC. Plan the Boot 4.x upgrade (or commercial support) on the same roadmap |

## 5. Gate for decommissioning Trino (Use Case 2)

Trino is turned off when, over **at least 2 weeks of mirrored production traffic**:

1. ≥ 99% of query classes return identical results on DuckDB and Trino.
2. DuckDB's p95 latency per query class is ≤ Trino's p95 × 1.2.
3. No DuckDB replica is OOM-killed, and no query fails for memory.
4. Source-database load from DuckDB stays within the read replicas' capacity.

Query classes that fail the gate stay on Trino. They are reviewed again for rewriting with pass-through or pre-aggregation.

## 6. Alternatives considered

| Alternative | Why not chosen |
|---|---|
| Keep Drill and Trino | Drill: correctness defects, 3.3–146× slower (most Parquet queries 20–90×), unmaintained. Trino: slower and heavier here, and a separate server and metastore |
| Trino for both use cases | Needs a metastore for raw S3 files; slower and heavier than DuckDB on the measured patterns |
| DuckDB embedded in the application (Option A) | Shared failure domain and memory with business logic |
| DuckDB Quack server mode (Option B2) | New in 2.0, and binding beyond localhost is documented as for testing only |
