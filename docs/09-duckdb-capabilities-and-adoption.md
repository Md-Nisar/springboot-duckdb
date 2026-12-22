# 09 — DuckDB capabilities, ecosystem and how other organisations use it (Phase 2)

Phase 1 answered *"can DuckDB replace Drill and single-node Trino for us?"* with measurements. Phase 2 asks broader questions:

- What can DuckDB 2.0 do today, which parts are production-grade, and which are preview?
- Who runs it in production, in which architecture, and what went wrong for them?
- What does that change in our design and rollout?

**Evidence labels** (as in the earlier documents):

- **[DOC]** DuckDB's own documentation or blog.
- **[CASE]** an organisation describing its own system. This is self-reported; nobody independently verified it.
- **[VENDOR]** a party with a commercial interest, such as MotherDuck, AWS, or a competitor.
- **[PROBE]** measured or checked in this repository during Phase 2, in [`benchmarks/evidence/phase2`](../benchmarks/evidence/phase2).

Research date: 22 Dec 2026, against DuckDB 2.0.1.

---

## 1. Summary

1. **DuckDB 2.0 is no longer only an embedded library.** Two parts are stable in 2.0:
   - **Quack**, a client-server protocol: several processes can read and write one database through a server.
   - **Whole-query pushdown** to PostgreSQL and MySQL.

   **DuckDB Scales**, a distributed, multi-node execution layer, is in preview inside Amazon Athena, with an open-source release planned for H1 2027 [DOC]. "DuckDB is single-node only" still holds for open-source DuckDB today, but the gap is closing.
2. **Correction to Phase 1.** In 2.0, when every table in a query comes from one PostgreSQL or MySQL database, the whole query (joins, aggregates, TopN) is sent to that database by default [DOC][PROBE]. Phase 1 docs said only filters and projections were pushed down. They are now corrected and point here (§3.1). Mixed-source queries still pull filtered rows into DuckDB.
3. **Attaching databases through secrets works for both PostgreSQL and MySQL, and the password does not show up anywhere.** `duckdb_databases()`, `duckdb_secrets()` and `duckdb_settings()` were all checked [PROBE]. This closes the open caveat on readiness item R11 from 07/08.
4. **Production adopters fall into clear patterns** (§5). The closest to ours is a *stateless DuckDB query service over object storage plus read replicas*: Watershed, and Atlan's per-tenant service. These report about 10× faster queries after caching (Watershed) and about 40% lower cost (Atlan) [CASE].
5. **The strongest counter-example is PostHog**, which moved its warehouse *off* DuckDB at about 2 PB [CASE]. Their reasons were:
   - single-node sizing they could not predict per query;
   - DuckLake catalog write amplification;
   - operating the Postgres wire protocol at scale.

   None applies to our scale (we measured up to SF10, about 10 GB). Two of their lessons are directly relevant to our rollout, and are covered in §6: **size the node for the heaviest query class**, and **keep a fallback path**.
6. **Independent tests of Athena's DuckDB engine are mixed** (§4.1), and every one that checked found Trino SQL that silently returns different results on DuckDB. We verified those cases and added them to the translation guide. For Phase B they matter more than any speed claim.
7. **Net effect on our decision: unchanged.** Use case 1 (Drill) is still GO. Use case 2 (Trino) is still CONDITIONAL GO, and slightly stronger now that whole-query pushdown exists. Section 7 lists seven design adjustments.

---

## 2. Capability map of DuckDB 2.0

**Status key:**

- **GA**: documented as stable.
- **New**: shipped in 2.0, little production history.
- **Preview / WIP**: documented as experimental, preview, or not yet stable.

The "Relevance" column is for our two use cases.

### 2.1 Engine and SQL

| Capability | Status | What it gives | Relevance |
|---|---|---|---|
| Vectorised, parallel, columnar execution; out-of-core GROUP BY, JOIN, ORDER BY, window functions | GA [DOC] | Larger-than-memory queries spill to `temp_directory` | High. Already configured in the POC (`max_temp_directory_size`). Limits: several blocking operators in one query, `string_agg`, and sort-based aggregates can still OOM [DOC] |
| Async I/O for Parquet, seekable CSV and the native format | New in 2.0 [DOC] | More requests in flight to S3. Tuned by `async_threads` (default 4 × cores, max 256) and `read_ahead_depth` | High for S3. Native thread count per instance grows to roughly 80 on 16 cores [DOC]; count these threads in container sizing |
| PEG parser as the default, with precise error locations | New [DOC] | Better error messages; extensions can extend the grammar | Medium. A few deliberate dialect changes (see the migration guide). Our SQL guard uses `json_serialize_sql`; re-run guard tests on every upgrade |
| Data-modifying CTEs, triggers, `NEAREST` join, nested schemas, `FETCH FIRST`, JSON mutation functions | New [DOC] | Richer SQL | Low. We are read-only. `NEAREST` is useful for as-of / similarity lookups |
| `CREATE SECURE VIEW` | New [DOC] | Hides statistics and plan details behind a view | Medium. Useful if dataset views ever hide row-level-filtered data |
| `VARIANT` type, shredded in storage and Parquet | New [DOC] | Semi-structured data without a JSON-string penalty | Medium. Replaces Drill's schema-free JSON reading more efficiently than `read_json` + casts |
| Single-arrow lambdas (`x -> x+1`) disabled by default | Breaking [DOC] | Use `lambda x: x + 1` | Low. Check translated Trino SQL, which uses `->` lambdas |
| `MERGE` / `UPDATE … FROM` multi-match semantics | Changed in 2.0.0, reverted in 2.0.1 [DOC] | — | None for us (read-only) |

### 2.2 Data access

| Capability | Status | Relevance |
|---|---|---|
| Parquet: projection and row-group pruning, Bloom filters, hive partitions; writes with `PARTITION_BY`, `PARTITION_PATH` (2.0) and `ORDER_BY` (2.0) | GA / new options [DOC] | High. `ORDER_BY` on materialised Parquet improves zone-map pruning for the hot datasets we plan to materialise |
| CSV / JSON readers with type inference | GA [DOC] | High (the Drill replacement) |
| httpfs for S3, GCS, Azure and HTTP; secrets with `credential_chain`; external file cache | GA [DOC] | High. Watershed's main win came from byte caching of remote files [CASE] |
| PostgreSQL / MySQL attach; parallel `ctid` scans (PG); binary COPY; pass-through `*_query()` / `*_execute()` | GA [DOC] | High (the Trino replacement) |
| **Whole-query pushdown** to PG/MySQL (`pg_enable_remote_pushdown`, `mysql_enable_remote_pushdown`, default `true`) and `CONNECT` | New in 2.0 [DOC][PROBE] | High. See §3.1 |
| PG/MySQL connection pools (`pg_pool_*`, `mysql_pool_*`: size, acquire mode `force`/`wait`/`try`, idle and lifetime limits, health check) | GA [DOC] | High. Set `wait` with a timeout so DuckDB cannot open more replica connections than budgeted (§7) |
| PG statement timeout for scans (`pg_statement_timeout_millis`) | GA [DOC] | Medium. Protects the replica from runaway scans; MySQL has no equivalent |
| Iceberg: read; write through a REST catalog (merge-on-read positional deletes, no copy-on-write yet) | GA read / newer write [DOC] | Future. Relevant if the S3 lake moves to Iceberg |
| Delta: read, create and write, time travel; Unity Catalog | Experimental tag removed in 2026; docs still list write limits for Unity Catalog [DOC] | Future |
| DuckLake 1.0/1.1: SQL-database catalog plus Parquet data | v1.0 production-ready (Apr 2026) [DOC] | Optional. See §5, P8, and the PostHog lessons |
| Athena and Redshift extensions (AWS extension repository) | New (Dec 2026) [DOC] | Optional, if we are on AWS |

### 2.3 Deployment and operations

| Capability | Status | Relevance |
|---|---|---|
| Java JDBC 4.1 driver (`org.duckdb:duckdb_jdbc` 2.0.1): `duplicate()`, Appender, Arrow export/import, `jdbc_stream_results`, `session_init_sql_file` (with SHA-256 pin), JFR memory monitor, GraalVM native-image support | GA [DOC] | High. `session_init_sql_file` + `session_init_sql_file_sha256` is a tamper-evident alternative to our bootstrap-SQL list. `jdbc_jfr_memory_monitor` exposes native memory in JFR |
| **Quack** client-server (`quack_serve`, `ATTACH 'quack:host'`, `CONNECT`, `duckdb -serve`); token auth; localhost by default; TLS through a reverse proxy | Stable protocol in 2.0 [DOC][PROBE] | Medium. Not needed for our read-only service. It becomes relevant if we ever need a shared, writable DuckDB database (§5, P9) |
| DuckDB Scales: distributed execution; coordinator plus workers exchanging intermediates on object storage | Preview in Athena; OSS planned H1 2027 [DOC] | Watch. A future scale-out path that keeps the DuckDB dialect |
| Security controls: `enable_external_access`, `allowed_directories`/`allowed_paths` (can include `s3://` prefixes), `disabled_filesystems`, `lock_configuration`, `allowed_configs`, `allow_community_extensions`, `autoinstall/autoload_known_extensions`, redacted secrets | GA [DOC] | High. Already used in the POC; §7 adds two settings |
| Extension repositories with pinned RSA keys (`CREATE EXTENSION REPOSITORY`) | WIP in 2.0 [DOC] | Future. The clean way to serve vetted extensions from an internal mirror |
| LTS policy | 2.0 LTS until at least Oct 2027; 1.5 until Mar 2027; 1.4 ended 17 Nov 2026 [DOC] | High. Plan one upgrade window per LTS |

---

## 3. Verified in this repo (Phase 2 probes)

Setup:

- Python `duckdb` 2.0.1 against disposable `postgres:17` and `mysql:8.4` containers, loaded with TPC-H SF1. PostgreSQL holds orders and lineitem; MySQL holds customer and orders.
- Everything ran on the same 4-vCPU host with no container limits.
- Timings are best-of-5 with warm caches. Absolute numbers moved by up to about 2× between runs, so read the *direction*, not the decimals.
- Scripts and raw output: [`benchmarks/evidence/phase2`](../benchmarks/evidence/phase2).

### 3.1 How DuckDB 2.0 executes queries over attached PostgreSQL/MySQL

| Query shape | Path with default settings | ms | Path with remote pushdown off | ms |
|---|---|---|---|---|
| PG filtered aggregation | whole query sent to PostgreSQL | 57 | scan + filters, then DuckDB | 78 |
| PG full scan + aggregation, 6 M rows | whole query sent to PostgreSQL | 757 | scan, then DuckDB | 1,017 |
| PG join of two tables in the same database | whole query sent to PostgreSQL | 338 | scans, then DuckDB | 577 |
| PG TopN | whole query sent to PostgreSQL | 128 | scan, then DuckDB | 142 |
| PG point lookup by primary key | scan with the filter pushed | 4 | same | 4 |
| **MySQL join of two tables in the same database** | whole query sent to MySQL | **1,662** | scans, then DuckDB | **1,100** |
| Cross-source PG × MySQL join | scans with filters and projections; join in DuckDB | 182 | same | 170 |

What this means:

- **Single-database queries are pushed whole by default.** `EXPLAIN` shows one `Postgres Query` or `MYSQL_QUERY` node carrying the generated SQL. This is the Trino-like behaviour that Phase 1 thought was missing.
- **Pushdown is not always faster.** It moves the work onto the source. PostgreSQL usually won. MySQL's executor lost to DuckDB on a hash join (1.66 s vs 1.10 s). On a busy replica, pushdown also competes with the source's own workload.
- **Decide per source and per query class**, from shadow-traffic measurements, not globally:
  - `SET mysql_enable_remote_pushdown=false` and/or `SET pg_enable_remote_pushdown=false` must run **before** `ATTACH`, because it applies to databases attached afterwards.
  - Use `postgres_query()` / `mysql_query()` to force source-side execution for a specific query.
- **Phase 1 benchmark note:** the R-series ran with these defaults, but plans were not recorded. The numbers stand. The explanation that DuckDB beat the source's executor *by scanning in parallel* is withdrawn ([05 §5.1 correction](05-benchmark-results.md#51-single-query-sf1)).

### 3.2 Attaching PostgreSQL and MySQL through secrets (readiness item R11)

`CREATE SECRET (TYPE postgres|mysql, …)` followed by `ATTACH '' AS pg (TYPE postgres, SECRET pgs, READ_ONLY)` works for both engines.

- `duckdb_databases().path` is empty for both attachments.
- `duckdb_secrets()` shows `password=redacted`.
- The password string appears in none of `duckdb_databases()`, `duckdb_secrets()` and `duckdb_settings()` [PROBE].

This is the configuration [08](08-implementation-guide.md) recommends. The remaining work item is the health-indicator change described there.

### 3.3 Quack client-server

The probe started a server process holding a 1 M-row table, then ran 8 concurrent client processes, each issuing 25 `INSERT` statements and then `sum()` over the table.

- **Writes:** all 200 inserts landed (1,000,200 rows), in 0.87 s total.
- **Reads:** each client's aggregate took 10–17 ms.
- **Auth:** a wrong token was rejected with `Authentication failed` [PROBE].

**Conclusion:** the multi-writer story works functionally on one host. We did not test TLS (it needs a reverse proxy), failover, or load.

---

## 4. Who uses DuckDB, and how

This is not an exhaustive list. It covers the cases with enough technical detail to learn from. Most accounts are self-reported, and several come through MotherDuck's or DuckDB's own blogs.

| Organisation | Workload | Pattern (§5) | Reported scale and outcome | Source type |
|---|---|---|---|---|
| **Okta** (defensive cyber operations) | Pre-processing and normalising security logs (CloudTrail, VPC flow) upstream of the warehouse | P3 serverless fan-out | 7.5 trillion records, 130 M files in 6 months; thousands of concurrent DuckDB instances; daily volume spikes from 1.5 TB to 50 TB absorbed without infrastructure changes | [CASE] talk, Data Council |
| **Watershed** (carbon accounting SaaS) | Customer-facing analytics over Parquet on GCS; pipelines | P2 query service over object storage | 75 k queries/day; largest dataset 17 M rows (about 750 MB Parquet); **about 10× faster after adding byte caching**, which fixed slow cold queries; replaced PostgreSQL for analytics | [CASE] talk, via MotherDuck |
| **Atlan** (data catalog) | Metadata and lineage pipelines; later serving | P4 batch workers on k8s, then P5 per-tenant service | Replaced Spark (OOMs, cost) and StarRocks; **about 40% lower cost**; hundreds of millions of rows per day, billions on peak days; contributed spill fixes to DuckDB 2.0 | [CASE] on duckdb.org |
| **Hex** (notebooks) | Cell execution over Arrow data in S3 instead of pandas | P1 embedded | 5–10× faster for some project types | [CASE] |
| **Mode**, **Rill**, **Evidence**, **Count**, **Observable** (BI and app tools) | Interactive exploration engines | P1 embedded / P6 WASM | Rill: 3–30× faster than SQLite on analytics | [CASE] |
| **FinQore** (financial data) | Reconciliation pipelines; replaced Postgres datasets | P4 | Pipeline time from 8 h to 8 min | [CASE] via MotherDuck |
| **GoodData** (BI vendor) | Evaluated MotherDuck as a backend | P7 managed | 700+ test cases; called it production-ready. Issues: no query cancellation; extensions re-downloaded on every start (MotherDuck says some issues are resolved) | [CASE] |
| **Hugging Face** | `hf://` access to 150 k+ datasets | Integration | — | [DOC] |
| **Definite** (analytics SaaS) | Moved its whole stack from Snowflake to DuckDB/DuckLake on k8s | P5 / P8 | Says the single-writer model was the biggest engineering challenge | [VENDOR] own blog |
| **Amazon Athena** | "Athena powered by DuckDB", preview; DuckDB Scales | P7 managed, distributed | AWS: up to 2× faster than engine v3 and up to 50% cheaper for queries over 100 GB (methodology not published). Independent small-scale tests are mixed; see §4.1 | [VENDOR] AWS; mixed independent tests |
| **PostHog** | Warehouse product: per-customer DuckDB plus DuckLake, about 2 PB | P5 + P8 | **Moved off** to a Trino-based engine (§6) | [CASE] |
| Arcesium (fintech; Portfolio Accounting / PnL engine) | Migrated thousands of SQL queries Athena → Trino → DuckDB over about 18 months, over event data persisted as Parquet in S3 | P2 | "Cut query costs in half"; an engineer's post says queries became 2× faster at 50% of the cost. A second Arcesium post (DuckDB + Iceberg) reports ingestion jobs going from 30 min to under 4 min | [CASE], **partly checked**: the figures match across Arcesium's own post titles, search snippets and an engineer's LinkedIn post, but the articles themselves could not be read from here (Medium returned HTTP 403), so deployment details and method are unknown |

### 4.1 Amazon Athena on DuckDB: what independent tests show

AWS's headline claims (up to 2× faster than Athena engine v3, up to 50% cheaper for queries over 100 GB) come without a published scale factor, per-query breakdown or DPU allocation. The tests we could find:

| Test | Who | Data | Result |
|---|---|---|---|
| TPC-DS, 103 queries | Onehouse, **a competitor** (sells Lakegres) | 100 GB and 1 TB, Iceberg | DuckDB engine 2.8× (100 GB) and 2.5× (1 TB) faster than Athena-on-Trino; 3.3× cheaper at 1 TB. DuckDB often used fewer DPUs than requested (85 of 103 queries peaked at 1 DPU instead of 4) |
| 13 timed queries + 45-statement compatibility test, median of 3 | Independent blogger (dataa.dev) | 3.25 GB Parquet + Iceberg | **Engine v3 won 11 of 13**, by 0.13–0.65 s. 20-way concurrent point lookups: 3.5 s (v3) vs 9.0 s (DuckDB). Of 45 v3 statements, 17 matched, **5 gave a different answer**, 23 failed on DuckDB (all had rewrites) |
| 9 analytic queries, 3 runs each | Independent GitHub repo (matheushrd) | about 351 MB synthetic star schema | DuckDB faster on 5 of 9; about **80% cheaper** overall (all queries ran on about 1 DPU); v3 cheaper for the point lookup |
| Aggregation and self-join | Classmethod (Japanese AWS partner), relayed by two blogs | about 930 MiB Parquet | Aggregation about 2.5× faster and about 8× cheaper on DuckDB; self-join through a Glue table on 12 DPU more than 2× slower and about 2.7× the cost |
| TPC-DS on 316 GB Parquet | Towards Data Science author | 316 GB | Reported in search summaries as about 24% faster, with DuckDB Scales well ahead on the large set. **Not read** (HTTP 403), so not relied on |

**What this means for us:**

- **No independent test confirms AWS's 2× claim at its stated scale.** The independent tests are small (under 4 GB) and disagree: DuckDB tends to win scans and aggregations and lose point lookups and high concurrency. That matches our own Phase 1 pattern, where engine overhead dominates small queries.
- **The dialect differences matter more than the speed.** Every test that checked found Trino SQL that runs on DuckDB and silently returns a different answer (integer division, `concat` with NULL, `regexp_replace`, `date_trunc` return type, division by zero). We verified each one on DuckDB 2.0.1 and added them to the translation guide ([08 §5.2](08-implementation-guide.md#52-trino--duckdb)). This is the main Phase B risk; the shadow comparator must compare types as well as values.
- Athena-on-DuckDB itself remains out of scope (preview; no Lake Formation, federated connectors or views; GA planned for 2027).

---

## 5. Deployment patterns, and which fit us

| # | Pattern | Who | Fits when | Watch out for | For us |
|---|---|---|---|---|---|
| P1 | **Embedded in the application** | Hex, Mode, Rill | One user/session per process, interactive exploration | Native crash or OOM kills the host process; JNI pins virtual threads | **Rejected** in ADR-001 for the business app. Correct for a multi-user enterprise service |
| P2 | **Stateless query service** over object storage plus read replicas | Watershed, (Arcesium) | Many users, read-only, data in S3/GCS and RDBMS | Cold reads (use the file cache); admission control; per-node sizing | **Our chosen architecture (B1 + C)** |
| P3 | **Serverless fan-out**: one DuckDB per file or batch in Lambda/Functions | Okta | Embarrassingly parallel ETL, bursty volume | No cross-file joins at scale; cold start; Lambda memory caps | Possible later for heavy pre-aggregation jobs that Drill CTAS used to do |
| P4 | **Batch workers on k8s** orchestrated by Temporal/Argo/Dagster | Atlan, FinQore, NSW Education | Replacing Spark for jobs that fit on one node | Early versions segfaulted on some Parquet (Atlan, 2024); keep data files validated | Good fit for materialising hot Parquet datasets (`COPY … PARTITION_BY … ORDER_BY`) |
| P5 | **Per-tenant isolated instances** | Atlan service, PostHog, Definite | Multi-tenant SaaS needing isolation | You must size each instance before the query arrives (PostHog) | Not needed now. A per-tenant replica pool is a future option |
| P6 | **In-browser WASM** | Evidence, Mosaic, Count | Client-side exploration of small/medium data | Data leaves the server; browser memory | Out of scope |
| P7 | **Managed service** (MotherDuck, Athena-DuckDB) | GoodData, AWS customers | Want no ops | Vendor pricing; Athena-DuckDB is preview and does not support Lake Formation governance yet | Alternative if self-hosting is rejected; not evaluated |
| P8 | **Lakehouse format** (DuckLake / Iceberg / Delta) | PostHog, Definite | Need ACID tables on object storage, multi-writer | DuckLake catalog statistics growth (PostHog: >99% stale rows, commits >3 min); Iceberg write has no copy-on-write | Not needed. We read existing files. Revisit if Drill CTAS outputs become managed tables |
| P9 | **Quack client-server** | (new; few public users) | Several processes must write one DuckDB database | Young; TLS only through a proxy; non-localhost binding "for testing" | Not needed for read-only |

---

## 6. Lessons from production (and what we do about each)

| Lesson | From | Our mitigation |
|---|---|---|
| **A single node must be sized for the heaviest query before it arrives.** Customers wrote heavier queries than expected; spill was too slow at their scale | PostHog [CASE] | Admission control plus per-query-class routing are already in the design. Add a **query-class memory budget**: run the heaviest Drill/Trino query of each class at production scale in Phase A0/B0 and size from that ([06](06-sizing.md)). Keep the Trino fallback until Phase B is signed off |
| **Cold remote reads dominate latency** | Watershed [CASE] | External file cache is on (the default); warm-up job after deploy; keep replicas long-lived. Our cold vs warm data shows the same effect |
| **Early builds crashed on some Parquet files** (segfaults); they contributed spill fixes | Atlan [CASE] | Run DuckDB out-of-process (our service), PDB + 2 or more replicas, fallback routing. Validate new data sources in shadow mode first |
| **The lakehouse catalog grows and slows writes** | PostHog (DuckLake) [CASE] | We don't use DuckLake. If adopted later, schedule catalog maintenance and test commit latency at scale |
| **The Postgres wire protocol is hard to operate at scale** (reconnects, idle connections, load balancing, client quirks) | PostHog [CASE] | We expose HTTP/JSON behind a normal L7 load balancer, which avoids this class of problem. Keep it that way; don't add a pgwire front end |
| **No query cancellation / extension download on every start** | GoodData [CASE] | We pre-bundle extensions in the image; the service cancels the DuckDB statement on timeout and offers `DELETE /api/v1/queries/{queryId}`. Already in the POC |
| **Single-writer model** | Definite [VENDOR] | Not applicable (read-only). If writes appear: Quack or DuckLake |
| **Vendor benchmarks overstate** (Athena-DuckDB often used fewer DPUs than requested) | Onehouse [VENDOR] | We rely on our own measurements; keep the benchmark harness in CI for upgrades |

---

## 7. What changes in our design (actionable)

1. **Per-source remote-pushdown policy.**
   - Put `SET pg_enable_remote_pushdown=…` / `SET mysql_enable_remote_pushdown=…` in bootstrap SQL **before** the `ATTACH`.
   - Start with the defaults (`true`). In Phase B shadow traffic, record the plan type of each query class (`Postgres Query` vs `Postgres Scan`) next to the latency comparison.
   - Turn pushdown off for a source if it loses there (as our MySQL join did), or if it overloads the replica.
2. **Bound replica connections.** Set `pg_pool_acquire_mode='wait'` / `mysql_pool_acquire_mode='wait'` with explicit pool sizes and wait timeouts. The default `force` mode can exceed the pool limit and surprise the DBA. Also set `pg_statement_timeout_millis` below the service's query timeout.
3. **Count DuckDB's native threads in sizing.** 2.0 adds `async_threads` (default 4 × cores, max 256). Cap it (e.g. `async_threads = 2 × cores`) unless S3 throughput measurements say otherwise. Watch the container's thread and PID limits.
4. **Harden further with two settings the POC lacks:**
   - `SET allowed_configs = ['threads','memory_limit']` before `lock_configuration`, only if runtime tuning is wanted (otherwise leave everything locked).
   - `SET disabled_filesystems = 'LocalFileSystem'` for S3-only replicas. It must come after loading httpfs, and needs `ca_cert_file` or the CA bundle in `allowed_paths` [DOC].
5. **Consider `session_init_sql_file` with `session_init_sql_file_sha256`** (JDBC) for the bootstrap script. It makes tampering with the startup SQL detectable.
6. **Materialise hot datasets with `COPY … (FORMAT parquet, PARTITION_BY …, ORDER_BY …)`.** Sorted files make row-group pruning effective, which replaces Drill CTAS jobs in a P4-style worker.
7. **Treat silent dialect differences as the main Phase B risk.** Trino SQL that runs on DuckDB but returns a different answer (integer division, `concat` with NULL, `regexp_replace` replacing only the first match, `date_trunc` returning TIMESTAMP, division by zero giving `inf`) must be rewritten in translation and caught in shadow mode by comparing column types as well as values. The list, verified on 2.0.1, is in [08 §5.2](08-implementation-guide.md#52-trino--duckdb).

Not adopted, and why:

- **Quack:** no writes and no multi-process need; the HTTP service already gives isolation.
- **DuckLake / Iceberg writes:** we read existing files.
- **Managed Athena-DuckDB:** preview, different SQL dialect from engine v3, Lake Formation not yet supported.
- **DuckDB Scales:** not open source yet. Revisit in H2 2027 if a query class outgrows one node.

---

## 8. Upgrade and support policy

- **Stay on the 2.0 LTS line** (supported until at least Oct 2027). Take patch releases after the benchmark harness and the 7 POC tests pass, plus the SQL-guard tests, because the parser changes between versions.
- The 2.0 storage format is not readable by older versions. That does not matter for us: we run in-memory and persist nothing. It would matter if we introduced a persistent `.duckdb` file.
- **Next LTS:** expect about one per year. Plan a Q3 2027 evaluation for the post-2.0 LTS (single-arrow lambdas removed in 2.1; osx_amd64 dropped).

---

## 9. Open questions / next experiments

1. **Remote pushdown at production scale.** Compare whole-query pushdown vs scan for the top 20 Trino queries against the real replicas, including the replica's CPU impact. (Phase B0.)
2. **Iceberg on S3.** If the lake moves to Iceberg, measure manifest-fetch overhead. Atlan names manifest caching and Iceberg filter pushdown as their open needs [CASE].
3. **Quack under load and behind TLS**, only if a writable shared database becomes a requirement.
4. **DuckDB Scales** when open-sourced: run the SF10+ concurrency suite against two or more workers.
5. **`jdbc_jfr_memory_monitor`**: validate that it reports native memory accurately, as an alternative to the container RSS alert.

---

## 10. Sources

DuckDB documentation and blog [DOC]:
- [Announcing DuckDB 2.0.0 LTS](https://duckdb.org/2026/10/21/announcing-duckdb-200)
- [Gems of DuckDB 2.0.0](https://duckdb.org/2026/10/26/gems-of-duckdb-200)
- [Concurrency](https://duckdb.org/docs/2.0/connect/concurrency)
- [Java (JDBC) client](https://duckdb.org/docs/2.0/clients/java/overview.html)
- [How to tune workloads](https://duckdb.org/docs/2.0/guides/performance/how_to_tune_workloads)
- [Securing DuckDB](https://duckdb.org/docs/2.0/operations_manual/securing_duckdb/overview)
- [PostgreSQL extension](https://duckdb.org/docs/2.0/core_extensions/postgres/overview.html) and its [settings](https://duckdb.org/docs/2.0/core_extensions/postgres/settings.html)
- [MySQL extension](https://duckdb.org/docs/2.0/core_extensions/mysql)
- [Quack overview](https://duckdb.org/docs/2.0/quack/overview) and [Quack: the client-server protocol](https://duckdb.org/2026/05/12/quack-remote-protocol)
- [DuckDB Scales and DuckDB in Amazon Athena](https://duckdb.org/2026/12/01/duckdb-scales)
- [DuckLake 1.0](https://ducklake.select/2026/04/13/ducklake-10/)
- [Writes in DuckDB-Iceberg](https://duckdb.org/2025/11/28/iceberg-writes-in-duckdb)
- [Delta grows up: writes, Unity Catalog and time travel](https://duckdb.org/2026/05/07/delta-uc-updates)

Organisations [CASE] / [VENDOR]:
- [How Atlan moved from Spark and StarRocks to DuckDB on S3](https://duckdb.org/2026/12/01/atlan-metadata-platform-duckdb)
- [PostHog: why we're moving our warehouse off DuckDB](https://posthog.com/blog/moving-off-duckdb)
- [Okta: processing trillions of records with mini serverless databases](https://duckdb.org/library/processing-trillions-of-records-at-okta-with-mini-serverless-databases/)
- [MotherDuck: 15+ companies using DuckDB in production](https://motherduck.com/blog/15-companies-duckdb-in-prod/) (source for Watershed, Hex, Mode, Rill, Evidence, FinQore, GoodData and Okta details)
- [Onehouse: AWS Athena on DuckDB vs Trino (TPC-DS)](https://www.onehouse.ai/blog/aws-athena-on-duckdb-teardown)
- [Definite: why we bet the company on the duck stack](https://www.definite.app/blog/duckdb-ducklake-business-case)
- Arcesium engineering blog (could not be read from here; figures from search snippets): [Query faster, query smarter: our move to DuckDB](https://medium.com/arcesium-engineering-blog/query-faster-query-smarter-our-move-to-duckdb-and-what-we-learned-c935128e80bc), [Modern data warehousing at scale: Arcesium's migration to DuckDB and Iceberg](https://medium.com/arcesium-engineering-blog/modern-data-warehousing-at-scale-arcesiums-migration-to-duckdb-and-iceberg-d316af0def46)
- Independent Athena tests: [dataa.dev: same queries, two engines](https://www.dataa.dev/2026/12/01/athena-duckdb-vs-engine-version-3-same-queries-two-engines/), [matheushrd/athenav3-duckdb-tests](https://github.com/matheushrd/athenav3-duckdb-tests), [fact-check of the AWS claims](https://iotdigitaltwinplm.com/fact-check-did-aws-make-duckdb-sql-its-universal-analytics-dialect-athena-2026/), [Beri: Classmethod test and preview limits](https://www.beri.net/article/amazon-athena-duckdb-engine-preview-dpu-hour-pricing-0-35-default-new-workgroups-lake-formation-federated-queries-unsupported-engine-v3-pinning-ga-2027), [Towards Data Science: 316 GB test (not read)](https://towardsdatascience.com/duckdb-scales-vs-athena-v3-on-316-gb-of-tpc-ds-parquet-tested/)
