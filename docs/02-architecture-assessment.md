# Phase 2: Architecture and Feasibility Assessment

This is the preliminary assessment. It was written before the POC, and `docs/05-benchmark-results.md` confirms or revises it with measurements. Diagrams use Mermaid, which renders on GitHub.

## 1. Current state (confirmed by the team, 2026-12-11)

**Drill and Presto run as single-node deployments in production. Neither runs in distributed mode.**

This changes the comparison materially:

- DuckDB's main structural limitation, that it has no distributed execution, is **not a regression** against today's production. Drill and Presto are already bounded by one node's CPU and RAM per query.
- The POC's single-node setup (Drill embedded, Trino coordinator with `node-scheduler.include-coordinator=true`) therefore **mirrors the production topology**. The like-for-like benchmarks are representative of the real choice, not a best case for DuckDB.
- What Drill and Presto still offer that DuckDB lacks, even on one node:
  - a separate server process that isolates failures from the application,
  - Trino's resource groups and queueing,
  - cost-based pushdown of aggregates and joins into MySQL/PostgreSQL. (Phase 2 correction: DuckDB 2.0 sends single-database queries whole to the source by default; only cross-source queries are limited to filter/projection pushdown.)

  The remaining comparison focuses on these.

```mermaid
flowchart LR
  subgraph App["Spring Boot 3.5 / Java 25 application"]
    SVC[Business services]
  end
  SVC -- REST/JDBC --> DRILL[Apache Drill<br/>single node]
  SVC -- JDBC --> TRINO[Presto<br/>single node]
  DRILL --> S3[(AWS S3: CSV/Parquet/JSON)]
  DRILL --> NAS[(On-prem files / NFS)]
  TRINO --> MY[(MySQL)]
  TRINO --> PG[(PostgreSQL)]
```

## 2. Options evaluated

### Option A: DuckDB embedded directly in the existing Spring Boot application

```mermaid
flowchart LR
  subgraph JVM["Existing Spring Boot JVM (one container)"]
    SVC[Business services] --> QS[QueryService]
    QS --> DUCK[(DuckDB in-process<br/>native memory)]
  end
  DUCK --> S3[(S3 / MinIO)]
  DUCK --> NAS[(Local / mounted files)]
  DUCK --> MY[(MySQL)]
  DUCK --> PG[(PostgreSQL)]
```

### Option B: DuckDB as a separate containerised query service

There are two variants:

- **B1:** a dedicated Spring Boot query service that embeds DuckDB and exposes REST. This is the POC.
- **B2:** a DuckDB Quack server.

```mermaid
flowchart LR
  APP[Existing Spring Boot app] -- REST / JSON or Arrow --> QSVC
  subgraph QSVC["duckdb-query-service container"]
    API[REST API + admission control] --> DUCK[(DuckDB in-process)]
  end
  DUCK --> S3[(S3)]
  DUCK --> NAS[(Files)]
  DUCK --> MY[(MySQL)]
  DUCK --> PG[(PostgreSQL)]
```

### Option C: Multiple DuckDB instances with application-level workload distribution

```mermaid
flowchart LR
  APP[Existing app] --> LB[LB / router<br/>route by workload class]
  LB -- interactive --> Q1[query-svc #1<br/>DuckDB]
  LB -- interactive --> Q2[query-svc #2<br/>DuckDB]
  LB -- heavy/batch --> QH[query-svc heavy<br/>DuckDB, large RAM + NVMe spill]
  Q1 & Q2 & QH --> S3[(S3)]
  Q1 & Q2 & QH --> DBs[(MySQL / PostgreSQL)]
```

### Option D: Hybrid (recommended candidate)

DuckDB query-service replicas, the B1 + C pattern, serve file and S3 analytics and moderate RDBMS federation. Trino is **retained in a reduced role** only for the workloads where measurements show DuckDB cannot meet the SLA. Those are expected to be very large distributed joins and high-concurrency federated workloads that need pushdown or resource groups. Drill is retired.

```mermaid
flowchart LR
  APP[Spring Boot app<br/>QueryGateway abstraction] --> ROUTE{Router<br/>by query class}
  ROUTE -- files / S3 / small-medium federation --> DQ[duckdb-query-service × N<br/>K8s/ECS, HPA on CPU + queue]
  ROUTE -- very large / pushdown-heavy federation --> TR[Trino (smaller footprint)]
  DQ --> S3[(S3 / on-prem files)]
  DQ --> RDB[(MySQL / PostgreSQL<br/>read replicas)]
  TR --> RDB
  TR --> S3
```

## 3. Comparison of the options

Scale: ++ best, + good, 0 neutral, − weak, −− poor. The ratings are qualitative until the POC numbers are in (see §5).

| Criterion | A: Embedded in app | B1: Separate query service | B2: Quack server | C: Multi-instance | D: Hybrid |
|---|---|---|---|---|---|
| Single-query performance | ++ (no network hop) | + (one REST hop, JSON serialisation) | + | + | + |
| Scalability (vs today's single-node Drill/Presto) | −− (scales only with the app) | + (scale the service independently) | 0 (single server process) | ++ (horizontal) | ++ |
| Concurrent queries | − (competes with app threads for CPU) | + (dedicated CPU, admission control) | 0 (no WLM) | ++ (spread across replicas) | ++ |
| CPU/memory isolation | −− (native OOM kills the business app) | ++ | + | ++ | ++ |
| Storage | Temp spill on app node | Temp spill (ephemeral NVMe) | same | same per replica | same |
| Fault tolerance | −− (crash = app outage) | + (restart the service; app degrades) | − (single point of failure) | ++ (replicas) | ++ |
| Operational complexity | ++ (nothing new) | + (one more service) | − (new protocol, token, reverse proxy) | + | 0 (two engines during transition) |
| Deployment and maintenance | + | + | 0 | + | 0 |
| Cost | ++ | + | + | + | 0 → + as Trino shrinks |
| Maturity of pattern | High | High (used by Atlan) | Low (new in 2.0) | High | High |

### Assessment

- **Option A** is fastest per query. It is acceptable only for a low-concurrency, internal tool, because DuckDB's native memory and crash domain are shared with business logic. *Not recommended for production.*
- **Option B1** is the base building block. **Option C** is B1 replicated, which is the only way to scale DuckDB.
- **Option B2 (Quack)** adds no capability we need, since we do not write to a shared DuckDB file. It also adds a young protocol, and binding beyond localhost is "only meant for testing". *Revisit in 2027.*
- **Option D** de-risks Use Case 2 (federated RDBMS at scale), which is where the research found no verified Trino-replacement case.

## 4. DuckDB vs Drill vs Trino, by use case (pre-POC expectations)

| Dimension | DuckDB | Apache Drill | Trino |
|---|---|---|---|
| **UC1: Query S3/local CSV, Parquet, JSON without a metastore** | Yes (globs, hive partitions, `filename`) | Yes | No for raw files: needs HMS or Glue (or Iceberg/Delta catalogs) |
| UC1: Parquet pruning | Projection, row-group stats, Bloom filters, hive partitions | Projection, row-group filter pushdown | Same as DuckDB, via the metastore's partitions |
| UC1: Scale ceiling | One node per query | Multi-node with drillbits | Multi-node |
| **UC2: MySQL/PG federation** | ATTACH; whole-query pushdown for single-database queries (2.0 default), filter and projection pushdown for cross-source; parallel ctid scans on PG; pass-through `*_query()` | Filter and projection pushdown | Filter, projection, aggregate, join, TopN pushdown; cost-based |
| UC2: Cross-source joins (RDBMS × S3) | Yes, in-process | Yes | Yes (S3 needs a metastore) |
| Workload management | None (the application must provide it) | Basic queues | Resource groups, spill, fault-tolerant execution |
| Java integration | In-process JDBC (no server) | REST/JDBC to a server | JDBC to a server |
| Project health | Very active, LTS 2.0 | **Stagnant** (last release June 2025) | Very active |
| Ops footprint | A library | JVM server (+ ZooKeeper when distributed) | Coordinator + workers, plus a metastore for files |

## 5. Hypotheses that the POC must test

| # | Hypothesis | How it is tested |
|---|---|---|
| H1 | DuckDB with JDBC 2.0.1 runs on Java 25 / Boot 3.5.16 without code workarounds | Build and run; check JNI warnings |
| H2 | DuckDB is faster than Drill on S3 and local files at equal CPU and RAM | Scenario A/B benchmarks |
| H3 | DuckDB is at least comparable to Trino for analytical queries on MySQL/PG at equal CPU and RAM | Scenario C benchmarks |
| H4 | DuckDB degrades predictably under concurrency on one node, and admission control prevents failures | Concurrency 1→100 |
| H5 | Memory stays within limits with spill enabled | Peak RSS vs limit at SF10 |

## 6. Preliminary recommendation

The recommendation is **Option D: DuckDB query service, scaled horizontally, with a reduced Trino role**.

- The final ADR (`docs/adr/ADR-001-duckdb-query-engine.md`) records the decision, updated with POC evidence.

> **Update after the POC (2026-12-11):** with production Trino confirmed single-node, and DuckDB measured faster than it on 7 of 9 queries with 1.6–2.1× the throughput, ADR-001 keeps Trino only as a fallback during a shadow-traffic period, not as a permanent reduced role. See [05](05-benchmark-results.md) and [ADR-001](adr/ADR-001-duckdb-query-engine.md).
