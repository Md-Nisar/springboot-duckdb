# Phase 1 — Research Report: DuckDB as a replacement for Apache Drill and Presto/Trino

| | |
|---|---|
| Status | Complete (research gate passed before POC work started) |
| Date of research | 2026-12-11 |
| DuckDB version assessed | 2.0.1 LTS (released 2026-11-20); 1.5.6 noted where relevant |
| Target stack | Java 25, Spring Boot 3.5.x (3.5.16 = last OSS release) |

Conventions used in this report:

- **[DOC]**: stated in official vendor documentation (link given).
- **[VERIFIED]**: stated by the organisation itself, in its own engineering blog or in a case study it co-authored.
- **[UNVERIFIED]**: appears only in secondary sources (vendor roundups, third-party blogs). It is not treated as evidence.
- **[POC]**: measured in this repository's POC (see `docs/05-benchmark-results.md`).
- **[ASSUMPTION]**: our own reasoning, stated explicitly.

---

## 1. DuckDB in one page

### 1.1 What it is

DuckDB is an **in-process** analytical (OLAP) SQL database engine. It runs as a library inside the host process, which here is the JVM, loaded through JNI by the `duckdb_jdbc` jar. Its main characteristics:

- **Columnar, vectorised execution.** Vectors of up to 2,048 values flow through push-based pipelines.
- **Morsel-driven parallelism.** One query uses all `threads`, which defaults to the number of CPU cores [DOC](https://duckdb.org/docs/2.0/configuration/overview.html).
- **Out-of-core operators.** Hash join, hash aggregate, ORDER BY and window functions can spill to `temp_directory` once `memory_limit` (default 80% of RAM) is reached. Documented exceptions: several blocking operators in one plan can still OOM, `string_agg()` does not offload to disk, and sort-based aggregates can OOM [DOC](https://duckdb.org/docs/2.0/guides/performance/how_to_tune_workloads.html).
- **Readers.** Parquet, CSV, JSON, Avro, Excel, Iceberg, Delta and DuckLake, over local disk, HTTP(S), S3, GCS, R2 and Azure.
- **Scanners for other databases.** PostgreSQL, MySQL, SQLite and ODBC, through core extensions [DOC](https://duckdb.org/docs/2.0/core_extensions/overview.html).
- **MVCC with optimistic concurrency control** within one process [DOC](https://duckdb.org/docs/2.0/connect/concurrency.html).

It is **single-node**. There is no distributed query execution. One query cannot use more than one machine's CPU and RAM. This is the most important difference from Trino/Presto and from Drill in distributed mode.

> **Context (confirmed by the team):** the current production Drill and Presto deployments are **single-node**. They do not run in distributed mode. Lacking distribution is therefore not a regression against today's capability. It only removes a future scale-out option that is not used today.

### 1.2 Release status (important for planning)

| Version | Status | Source |
|---|---|---|
| 2.0.0 LTS "Cinnamon Teal" | Released 2026-10-21. LTS support "until at least October 2027" | [DOC](https://duckdb.org/2026/10/21/announcing-duckdb-200) |
| 2.0.1 | Bug-fix release, 2026-11-20 (current "Latest") | [GitHub releases](https://github.com/duckdb/duckdb/releases), [blog](https://duckdb.org/2026/11/20/announcing-duckdb-201.html) |
| 1.5.x | Support extended to March 2027 | [DOC](https://duckdb.org/2026/10/21/announcing-duckdb-200) |
| 1.4.x LTS | Support ended 2026-11-17 | same |

Breaking changes in 2.0 that matter to us [DOC](https://duckdb.org/docs/2.0/operations_manual/migration):

- New storage format (v69), which pre-2.0 versions cannot read. This does not matter for us, because we query external files and databases and do not persist `.duckdb` files.
- The PEG parser is now the default (`SET enable_legacy_parser=true` reverts).
- Any error inside an explicit transaction aborts the transaction.
- `1 // 0` now raises an error.
- **S3 URL query-string parameters are disabled by default.**
- HTTP logging settings were removed.

2.0 also introduces **asynchronous I/O** for Parquet, CSV and native storage reads [DOC](https://duckdb.org/2026/10/21/announcing-duckdb-200). It is directly relevant to S3 latency. One independent user reported 67–70% less time reading 1,000–10,000 S3 files with the 2.0 alpha [VERIFIED as the author's own claim, not reproduced](https://duckdb.org/2026/10/29/from-spreadsheets-to-ducklake.html).

**Recommendation:** pin `org.duckdb:duckdb_jdbc:2.0.1.0`, the current LTS line. The POC validates it on Java 25.

---

## 2. Java / JDBC integration

### 2.1 Facts from the documentation

Source: [Java client docs](https://duckdb.org/docs/2.0/clients/java/overview.html), [connecting](https://duckdb.org/docs/2.0/clients/java/connecting.html), [installation](https://duckdb.org/docs/2.0/installation.html?environment=java).

- **Maven:** `org.duckdb:duckdb_jdbc:2.0.1.0`. This is one fat jar with the bundled native library. The installation page lists linux amd64/arm64, macOS universal and Windows amd64/arm64 builds. **musl (Alpine) is not listed for JDBC**, so use glibc-based images (Debian/Ubuntu Temurin).
- **Instance model:** one *database instance* (with its thread pool, buffer manager, caches and attached databases) is shared by all connections opened on the same URL. `jdbc_instance_cache` is on by default.
  - The plain URL `jdbc:duckdb:` creates a **private** instance per connection.
  - `jdbc:duckdb:memory:<label>` shares an in-memory instance by label.
  - Connections to the same instance must use identical config options.
- **`DuckDBConnection.duplicate()`** opens another connection to the same instance without re-reading configuration.
- **Thread pools:**
  - `threads` defaults to the number of cores.
  - `async_threads` defaults to 4 × cores, max 256.
  - Both can be bounded per instance. ATTACHed databases share the instance's pools.
- **Query timeout:** `Statement.setQueryTimeout()` is supported. A JVM-wide daemon thread (`duckdb-query-cancel-scheduler-thread`) triggers cancellation.
- **Streaming results:** `jdbc_stream_results=true`. Arrow export is available through `DuckDBResultSet.arrowExportStream()`.
- **Bulk insert:** `DuckDBAppender`.
- **Pooling:** there is no dedicated pool. The tuning guide says a single connection is often best, though a pool may be used. Thread-safety of a single `DuckDBConnection` across threads is **not guaranteed in the docs** [ASSUMPTION → use one JDBC connection per request thread, created via `duplicate()` from a pinned root connection].

### 2.2 Java 25 compatibility (validated in POC, see §2.3)

- JDK 22+ (JEP 472, "Prepare to Restrict the Use of JNI") makes `System.load`/`loadLibrary` from code without native access permission print a **warning by default**. It is not an error yet [JEP 472](https://openjdk.org/jeps/472), [InfoQ summary](https://www.infoq.com/news/2024/07/jep-472-restrict-jni-jdk-24).
  - Mitigation: run with `--enable-native-access=ALL-UNNAMED`. This is already future-proof for when the default becomes `deny`.
- The DuckDB docs do not state a minimum or maximum Java version for the JDBC driver. **We therefore validated it empirically on Temurin 25** [POC].

### 2.3 Spring Boot 3.5 + Java 25

| Fact | Source |
|---|---|
| Spring Boot 3.5.16 "requires at least Java 17 and is compatible with versions up to and including Java 25" | [DOC](https://docs.spring.io/spring-boot/3.5/system-requirements.html) |
| Spring Framework 6.2 supports JDK 17–25 | [Spring Framework versions wiki](https://github.com/spring-projects/spring-framework/wiki/Spring-Framework-Versions) |
| **Spring Boot 3.5 OSS support ended 2026-06-30. 3.5.16 (2026-06-25) is the last OSS release.** Commercial (Tanzu) support continues. | [spring.io blog](https://spring.io/blog/2026/06/25/spring-boot-3-5-16-available-now/), [support policy](https://spring.io/blog/2025/02/13/support-policy-updates) |

> **Risk flagged:** the target platform (Boot 3.5) is already past OSS end of life as of this report. That does not block the DuckDB decision: the integration is plain JDBC and portable to Boot 4.x. Plan a Boot 4.0/4.1 upgrade in the same roadmap.

---

## 3. Extensions relevant to the two use cases

Source: [core extensions overview](https://duckdb.org/docs/2.0/core_extensions/overview.html). All of the following are maintained by the DuckDB team.

### 3.1 httpfs / S3 (Use Case 1)

Sources: [S3 API](https://duckdb.org/docs/2.0/core_extensions/httpfs/s3api.html), [Secrets manager](https://duckdb.org/docs/2.0/configuration/secrets_manager.html), [config](https://duckdb.org/docs/2.0/configuration/overview.html).

- **Credentials:**
  - `CREATE SECRET (TYPE s3, PROVIDER config, KEY_ID, SECRET, REGION, ENDPOINT, URL_STYLE, USE_SSL, SCOPE ...)`.
  - `PROVIDER credential_chain` (from the `aws` extension) uses the AWS SDK chain: env vars, instance profile, IRSA, SSO.
  - `SCOPE 's3://bucket'` lets one process hold different credentials per bucket, for example MinIO and AWS side by side.
  - Secrets are temporary by default. Persistent secrets are written **unencrypted** to `~/.duckdb/stored_secrets`, so we do not use them.
- **MinIO:** httpfs is tested against MinIO. Use `ENDPOINT 'minio:9000', URL_STYLE 'path', USE_SSL false`.
- **Multi-file:**
  - Globbing uses `ListObjectsV2` and supports `*`, `**`, `?` and `[0-9]`.
  - `hive_partitioning=true` exposes `key=value` directories as columns and **prunes partitions** when they are filtered.
  - `filename=true` adds the source path as a column.
- **Pushdown into Parquet:**
  - Projection pushdown reads only the column chunks needed, using ranged GETs.
  - Filter pushdown uses row-group min/max statistics (zone maps), plus Bloom filters where present.
  - 2.0 adds "better row-group pruning".
- **Caching:**
  - `enable_external_file_cache` defaults to **true**. It is an in-memory cache of remote file blocks, shared by all connections of the instance.
  - `parquet_metadata_cache` and `enable_http_metadata_cache` both default to false and are worth enabling for repeated reads.
  - `httpfs_connection_caching` defaults to true.
- **Other settings:**
  - Writes use `COPY ... TO 's3://...' (FORMAT parquet, PARTITION_BY ...)` with multipart upload.
  - HTTP behaviour: `http_timeout` defaults to 30 s, `http_retries` to 3, and `http_keep_alive` to true.

### 3.2 MySQL (Use Case 2)

Source: [mysql extension](https://duckdb.org/docs/2.0/core_extensions/mysql.html).

- **Attaching:**
  - `ATTACH 'host=... user=... database=...' AS m (TYPE mysql, READ_ONLY)`, or the equivalent through a `TYPE mysql` secret.
  - `mysql_query()` and `mysql_execute()` pass SQL through verbatim. The first is the escape hatch for pushing a full query down.
- **Pushdown:**
  - `mysql_enable_filter_pushdown` defaults to true.
  - Projection pushdown is inherent: only the referenced columns are selected.
  - ~~Aggregations, joins, LIMIT/TopN are not pushed down through ATTACH.~~ **Phase 2 correction:** in DuckDB 2.0 the whole query is sent to the source by default when every table in it comes from that one database (`pg_enable_remote_pushdown` / `mysql_enable_remote_pushdown`, default `true`). Joins, aggregates and TopN then run inside PostgreSQL/MySQL. Queries that mix sources, or that also read files, still use scans with filter and projection pushdown. Verified with `EXPLAIN` in [the phase 2 probe](../benchmarks/evidence/phase2/pushdown_probe.txt); see [09 §3](09-duckdb-capabilities-and-adoption.md#3-verified-in-this-repo-phase-2-probes).
- **Connection pool:** `mysql_pool_size` (automatic), plus acquire, wait, idle and lifetime settings.

### 3.3 PostgreSQL (Use Case 2)

Sources: [postgres extension](https://duckdb.org/docs/2.0/core_extensions/postgres/overview.html), [connection pool](https://duckdb.org/docs/2.0/core_extensions/postgres/connection_pool.html).

- **Attaching:**
  - `ATTACH 'host=... dbname=...' AS pg (TYPE postgres, READ_ONLY)`.
  - `postgres_query()` passes a query through.
- **Scanning:**
  - Binary `COPY` protocol (`pg_use_binary_copy=true`).
  - **Parallel scans split a table by `ctid` page ranges** (`pg_use_ctid_scan=true`, `pg_pages_per_task=1000`). A large table can be pulled with several connections in parallel. This is something neither Trino's nor Presto's PostgreSQL connector does by default [ASSUMPTION based on Trino docs that describe no such split].
- **Pushdown:** filter pushdown defaults to true (`pg_enable_filter_pushdown`) and projection pushdown is inherent. ~~Aggregation, join and TopN pushdown are not performed for ATTACHed scans.~~ Corrected: single-database queries are sent whole by default in 2.0 (see the MySQL note above).
- **Pool:**
  - `pg_pool_max_connections` defaults to `cpu*1.5`, clamped to 4–32.
  - Acquire modes are `force`, `wait` and `try`.
  - Use 0 behind PgBouncer.

### 3.4 Other relevant extensions

- **Formats:** `parquet`, `json` (core) and `avro`.
- **Table formats and catalogs:**
  - `iceberg`, with REST catalogs and Glue through `glue`.
  - `delta`.
  - `ducklake` (DuckLake 1.1, "intended for production use", released with 2.0).
- **Other sources:**
  - `sqlite`.
  - `odbc`, a generic route to other RDBMS (SQL Server, Oracle, DB2, ...) via ODBC drivers.
  - **There is no JDBC scanner extension**, so for "other RDBMS" the options are ODBC, `postgres` for PG-wire-compatible databases (Redshift, CockroachDB, Aurora PG), `mysql` for MySQL-wire databases (MariaDB, Aurora MySQL, TiDB), or Java-side federation.
- **Cloud and remote:**
  - `aws` (credential chain) and `azure`.
  - `quack`, the client/server protocol (§5).

---

## 4. Concurrency, memory and multi-user workloads

Sources: [concurrency](https://duckdb.org/docs/2.0/connect/concurrency.html), [tuning](https://duckdb.org/docs/2.0/guides/performance/how_to_tune_workloads.html).

| Topic | Behaviour | Implication for a multi-user service |
|---|---|---|
| Process model | One read-write process per database file. Many read-only processes. Multi-process writes only through Quack or DuckLake. | We are read-only over external data, so this is not a constraint. Each app replica owns its own in-memory instance. |
| Threads in a process | Many connections, each running queries concurrently. MVCC plus optimistic concurrency control. | Concurrent SELECTs are supported. |
| Intra-query parallelism | Each query tries to use **all** `threads`. | N concurrent heavy queries **share** the same cores, so latency degrades roughly linearly once CPU is saturated. There is no workload manager, query queue or resource groups (Trino has resource groups) [ASSUMPTION, measured in POC]. |
| Memory | One `memory_limit` per instance, shared by all queries. Optional `operator_memory_limit`. | Concurrent memory-hungry joins or aggregations compete and may spill or fail. **Admission control must be done by the application** (a semaphore, a queue, or per-tenant pools). |
| Caches | The external file cache, metadata caches and attached catalog caches are per instance and shared by connections. | Warm-cache benefits appear only within one JVM, and are lost on restart or scale-out. |
| Query cancel | `setQueryTimeout`, plus `max_execution_time` (new setting, default 0 = unlimited). | Timeouts are enforceable. |
| Isolation of failures | In-process native code. A native crash (segfault) or an OS OOM kill takes the **whole JVM** down. | Run DuckDB in a dedicated query-service process, not inside a business-critical monolith. Atlan reports early segfaults [VERIFIED](https://duckdb.org/2026/12/01/atlan-metadata-platform-duckdb.html). |

**Native memory is outside the JVM heap.** Container limits must therefore cover `Xmx + metaspace/threads + DuckDB memory_limit + glibc overhead`. Exceeding the container limit gets the process **OOM-killed**, with no Java OutOfMemoryError. This is the main sizing rule (see `docs/06-sizing.md`).

---

## 5. Deployment models

| Model | Description | Maturity |
|---|---|---|
| **Embedded (in-process)** | `duckdb_jdbc` inside the Spring Boot JVM. | DuckDB's primary, mature model. |
| **App-managed query service** | A dedicated Spring Boot "query service" that embeds DuckDB and exposes REST/gRPC. Scaled horizontally as N stateless replicas behind a load balancer. | Standard pattern. Used by Atlan ("in-house service based on DuckDB on ephemeral compute") [VERIFIED](https://duckdb.org/2026/12/01/atlan-metadata-platform-duckdb.html). |
| **Quack server (DuckDB ≥ 1.5.3, polished in 2.0)** | `CALL quack_serve('quack:localhost', token=...)` or `duckdb -serve`. Clients connect with `ATTACH 'quack:host' (TOKEN ...)`. HTTP-based, default port 9494, token auth. TLS is recommended via a reverse proxy, and binding outside localhost is "only meant for testing". | **New.** The docs give no explicit production-readiness label. There is no JDBC-native client: a Java app would still embed DuckDB and ATTACH the Quack server. [DOC](https://duckdb.org/docs/2.0/quack/overview.html). Not recommended as the backbone yet. |
| **Distributed** | DuckDB itself has none. Commercial and adjacent options: MotherDuck (hybrid "dual execution", SaaS), DuckDB inside Amazon Athena (announced 2026-12-01, not evaluated), and engines that embed DuckDB per worker. | Out of scope. Workload distribution must be application-level. |

---

## 6. Industry adoption

**Method:** a claim counts as evidence only if the organisation stated it itself (its own blog, docs, or a case study it co-authored on duckdb.org). Vendor roundups (for example MotherDuck's "15+ companies" list) were used only to find candidates.

### 6.1 Verified

| Organisation | Use case | Architecture / deployment | Volume / workload (as stated) | Benefits (as stated) | Limitations / lessons (as stated) | Source |
|---|---|---|---|---|---|---|
| **Atlan** | Metadata platform: lineage from query history, usage data | DuckDB **in-process inside Python workers on Kubernetes** (Temporal workflows). Reads Parquet and Iceberg on **S3**. Replaced Spark/Delta and StarRocks (the latter "with an in-house service based on DuckDB on ephemeral compute"). | "hundreds of millions of rows on a typical day and billions on the busiest days" | StarRocks replacement: "Costs fell by about 40%". Pipelines faster than Spark (no number given). | Early builds "crashed with segmentation faults". Lesson: start small inside existing processes and add infrastructure only when needed. | [duckdb.org case study, 2026-12-01](https://duckdb.org/2026/12/01/atlan-metadata-platform-duckdb.html) |
| **Fivetran** | Execution engine of the data lake destination | Embedded in their writer service | Not stated for production. Separate TPC-DS benchmarks from 63 GB to 1 TB on GCP t2d machines. | Faster than "Database X" at small scale | **"does not scale linearly across cores"**. A 10-core M1 laptop beat a 16-core server. | [Fivetran blog](https://www.fivetran.com/blog/how-fast-is-duckdb-really) |
| **Mode Analytics** | Replaced VoltDB (Java) as the in-memory engine ("Helix") behind visual exploration | Embedded engine. Phased rollout behind feature flags (shadow ingest, shadow query, compare, cut-over with fallback) | Target: complex pivots over "millions of records" in "under a few hundred milliseconds" | Ingestion and query times improved "quite substantially" (no figures) | Result comparison needs ORDER BY, and NULL ordering differs between engines. **The shadow-traffic migration method is directly reusable for us.** | [Mode engineering blog, 2023](https://mode.com/blog/how-we-switched-in-memory-data-engine-to-duck-db-to-boost-visual-data-exploration-speed) |
| **JetBrains (DataGrip)** | **Cross-database queries** (PostgreSQL, MySQL, MongoDB...) in the IDE | DuckDB embedded in the JVM IDE. Alternatives considered: Apache Calcite and H2. | Not stated | n/a | "still a first version" | [duckdb.org case study, 2026-11-05](https://duckdb.org/2026/11/05/jetbrains-datagrip.html) |
| **TimeStored (QStudio)** | Desktop analytics for quant teams in banks | Embedded in a **Java Swing** app. DuckDB also used for snapshot and history storage. | Teams of 10–15 users | Performance "close to kdb+'s" (no figures) | Early Java Appender needed workarounds. Bank users often cannot install extensions, so **bundle extensions offline**. | [duckdb.org case study, 2026-11-03](https://duckdb.org/2026/11/03/bringing-local-analytics-to-the-quants-desktop.html) |
| **Rill Data** | Embedded engine of its BI product | In-process | Targets data under 100 GB per node and "dozens of users" | 3–30× faster than SQLite (their benchmark) | Had "yet to benchmark performance at the upper bounds of scale and query concurrency" | [Rill blog, 2023](https://www.rilldata.com/blog/why-we-built-rill-with-duckdb) |
| **Evidence.dev** | BI-as-code. Browser-side query engine. | DuckDB-WASM over Parquet caches | 1M+ rows in the browser | Qualitative only | n/a | [Evidence blog, 2024](https://evidence.dev/blog/why-we-built-usql) |
| **Hugging Face** | **User-facing** integration: `hf://` paths for 150k+ datasets | httpfs | n/a | n/a | HF's docs do **not** state that DuckDB is used internally | [DuckDB blog](https://duckdb.org/2024/05/29/access-150k-plus-datasets-from-hugging-face-with-duckdb.html), [HF docs](https://huggingface.co/docs/hub/datasets-duckdb) |
| SproutMe (startup) | **Testing only**: dbt and CI integration tests. Production stays on BigQuery. | Local and CI | "millions of rows" | CI step 639 s → 45.6 s | "results ... do not show that one engine is faster in general" | [duckdb.org case study](https://duckdb.org/2026/11/24/sproutme-faster-pipeline-testing.html) |

### 6.2 Unverified (do not cite as evidence)

These claims appear only in secondary sources or in conference talks whose content we could not retrieve:

- **Okta:** security-log normalisation with DuckDB in AWS Lambda. Reported as "7.5 trillion records", "1.5–50 TB/day" and a "$2,000/day Snowflake" baseline. One write-up says no exact savings were given. [teardown](https://securitydataworks.com/reference-architectures/teardowns/okta-duckdb-lambda/), [MotherDuck](https://motherduck.com/blog/15-companies-duckdb-in-prod/)
- **Hex:** DuckDB-based cell backends over Arrow on S3, "5–10×". The primary page returned HTTP 429 during research: <https://hex.tech/blog/lazy-dataframes/>
- **Watershed, Count, GoodData, Spare Cores** and others: listed in the MotherDuck roundup only.

### 6.3 What the evidence says, and what it does not

- Every verified adopter uses DuckDB **embedded, as a single-node engine per process or worker**, and scales by **adding processes**, not by distributing one query.
- The closest analogues to our Use Case 1 (S3 files) are Atlan and Okta (unverified).
- For Use Case 2, the closest analogue is JetBrains DataGrip (cross-database federation), but as a desktop tool, not a multi-user server.
- **We found no verified public case of DuckDB replacing Trino/Presto as a shared, multi-user federated query service over operational RDBMSs.** This is a gap the POC has to address with our own measurements.

---

## 7. Incumbents: facts that shape the comparison

| | Apache Drill | Trino | PrestoDB |
|---|---|---|---|
| Latest release | **1.22.0, 2025-06-28**. No release since (≈18 months). | **484, 2026-10-15**. Roughly weekly to monthly cadence. | 0.300 (Nov 2026) |
| Activity | Low ([blog](https://drill.apache.org/blog/) shows nothing after June 2025) | Very active | Active |
| Java | 11/17 images. Java 8 dropped in 1.22. | **Requires Java 25 (≥ 25.0.1)** | n/a |
| Model | Embedded, or distributed drillbits with ZooKeeper | Coordinator plus workers (distributed MPP) | Same as Trino |
| Raw files on S3 | Yes, schema-on-read with no metastore (`dfs`/`s3` plugin) | **Needs a metastore** (Hive HMS or Glue) for the Hive connector. "A supported metastore is required to use any object storage connector." [DOC](https://trino.io/docs/current/object-storage/metastores.html) | Same |
| MySQL/PG pushdown | Filter and projection pushdown | Filter, projection, **aggregate, join (cost-based), LIMIT and TopN** pushdown. Some string-predicate restrictions. [MySQL](https://trino.io/docs/current/connector/mysql.html), [PostgreSQL](https://trino.io/docs/current/connector/postgresql.html) | Similar |
| Concurrency control | Basic queues | Resource groups, spill, fault-tolerant execution | Resource groups |

Sources: [Drill download](https://drill.apache.org/download/), [Trino deployment](https://trino.io/docs/current/installation/deployment.html), [Trino releases](https://trino.io/docs/current/release.html), [Presto releases](https://github.com/prestodb/presto/releases).

**Early conclusions (hypotheses to test in the POC):**

1. **Use Case 1 (S3 and local files vs Drill).**
   - DuckDB needs no metastore, as with Drill.
   - DuckDB is actively maintained, unlike Drill, which has had no release since June 2025.
   - DuckDB's Parquet reader has statistics-based pruning, hive partition pruning and async I/O.
   - *Hypothesis:* DuckDB beats Drill per query on a single node and is a viable replacement. The scaling ceiling is one node's RAM and CPU per query.
2. **Use Case 2 (RDBMS vs Trino).** DuckDB scans pull filtered rows into DuckDB and aggregate locally, while Trino can push aggregates, joins and TopN into the source.
   - *Hypothesis:* DuckDB is competitive or better for **analytical scans and cross-source joins** of moderate size, thanks to fast local execution and parallel ctid scans on PG.
   - *Hypothesis:* DuckDB is worse for queries where pushdown avoids moving data, unless the SQL is written with `postgres_query()` or `mysql_query()`.
   - *Hypothesis:* DuckDB lacks Trino's multi-node scale-out and resource groups for large concurrent workloads.

---

## 8. Known limitations relevant to production

1. **No distributed execution.** One query is bounded by one node's CPU and RAM, and by spill-to-disk speed.
2. **No built-in workload management.** There are no resource groups, per-user quotas or queueing. The application must provide admission control.
3. **Shared failure domain.** A native crash or an OOM kill takes down the host JVM. Isolate DuckDB in its own service and its own container memory budget.
4. **Native memory is outside the JVM heap.** Container sizing must budget for both.
5. **Extension delivery.** Extensions are downloaded from `extensions.duckdb.org` at first use by default. In restricted networks, pre-bundle them in the image (POC does this) or mirror them.
6. **Security of ad-hoc SQL.** DuckDB SQL can read local files, call HTTP and install extensions. A multi-user endpoint must:
   - restrict statement types,
   - set `allowed_directories` / `enable_external_access` appropriately,
   - disable extension autoinstall at runtime,
   - set `lock_configuration=true` after bootstrap.
7. **Cross-source RDBMS queries push down only filters and projections.** Single-database queries are sent whole to the source by default in 2.0 (phase 2 correction); queries that join two databases, or a database and files, move the filtered rows into DuckDB.
8. **Quack server mode is new**, and binding to non-localhost is "only meant for testing".
9. **Version churn:**
   - DuckDB 2.0 is brand new (Oct 2026). 1.4 LTS reached end of support in Nov 2026.
   - Spring Boot 3.5 is past OSS end of life.
