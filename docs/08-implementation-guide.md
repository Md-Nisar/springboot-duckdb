# 08: Implementation guide: DuckDB in the enterprise application (Drill first, then Trino)

This is the hands-on guide for the engineering team. It turns the decision ([ADR-001](adr/ADR-001-duckdb-query-engine.md)) and the strategy ([07 §4](07-production-readiness-and-decision.md#4-migration-strategy)) into concrete steps, configuration and code.

| Step | What | Section |
|---|---|---|
| 1 | Take the POC service into your codebase and harden it | §1 |
| 2 | Configure data sources: S3, local files, MySQL, PostgreSQL | §2 |
| 3 | Deploy it (Kubernetes/ECS example) | §3 |
| 4 | Integrate the application through a `QueryGateway` | §4 |
| 5 | Translate Drill and Trino SQL | §5 |
| 6 | Run shadow mode, cut over, retire Drill, then Trino | §6 |
| 7 | Operate it: dashboards, alerts, upgrades | §7 |

Target architecture:

```mermaid
flowchart LR
  APP[Enterprise app] --> GW[QueryGateway<br/>routing per query class + feature flags]
  GW -- primary --> DQ[duckdb-query-service × N]
  GW -. shadow / fallback during migration .-> LEG[Drill → Trino<br/>until retired]
  DQ --> S3[(AWS S3)]
  DQ --> FS[(Local / NFS files)]
  DQ --> PG[(PostgreSQL read replica)]
  DQ --> MY[(MySQL read replica)]
```

---

## 1. Take the POC service into your codebase

The POC in [`poc/duckdb-query-service`](../poc/duckdb-query-service) is the starting point. It already has:

- the engine bootstrap and sandbox
- the SQL guard
- admission control with timeouts and cancel
- metrics and health checks
- REST endpoints

The steps:

1. **Copy it into its own repository** (or a module of your platform repo). Rename the package `com.example.duckdbpoc` to your namespace.
2. **Remove POC-only parts:**
   - `ScenarioCatalog`, `scenarios.yml` and `/api/v1/scenarios/*`
   - the direct-database baseline: `DirectDatabaseService`, `/api/v1/direct/*` and the `direct:` config block
   - the `minio` S3 secret, if you use AWS S3 only
3. **Pin the versions:** `org.duckdb:duckdb_jdbc:2.0.1.0` (the 2.0 LTS line), and the same extension versions baked into the image (`docker/InstallExtensions.java` does this at build time).
4. **Add the production-required items** from [07 §2.2](07-production-readiness-and-decision.md#22-required-before-production). The minimum before any production traffic:
   - **R1, authentication:** add `spring-boot-starter-oauth2-resource-server` and require a JWT on `/api/**`. Leave `/actuator/health/**` open only to the cluster.
   - **R2, authorisation:** map caller roles to allowed S3 prefixes and database schemas. The simplest robust pattern is **one DuckDB view per dataset**, created in `bootstrap-sql` (§2.4), plus a per-role allow-list of view names checked in the guard. Callers then never see raw paths.
   - **R3, audit log:** one structured log line per query: caller, query class, SQL hash, duration, rows and outcome.
   - **R11, credentials:** attach the databases through DuckDB secrets, so passwords never appear in `duckdb_databases()` (§2.3).
5. **Turn off Swagger in production:** `springdoc.api-docs.enabled=false`, `springdoc.swagger-ui.enabled=false`.
6. **Keep the JVM flag** `--enable-native-access=ALL-UNNAMED`, which the Dockerfile `ENTRYPOINT` already sets. Without it, Java 25 prints a warning, and future JDKs will refuse to load DuckDB.
7. **Build and test on JDK 25:** `JAVA_HOME=<jdk25> mvn verify`. Maven fails with "class file version 69" if it picks up an older JDK.

## 2. Configure data sources

Every property below lives under `duckdb:` in `application.yml` and can be overridden by environment variables.

### 2.1 Engine settings (per replica; see [06-sizing.md](06-sizing.md))

| Property | Env var | Production value |
|---|---|---|
| `threads` | `DUCKDB_THREADS` | = the container's vCPUs |
| `memory-limit` | `DUCKDB_MEMORY_LIMIT` | 1–4 GB per thread. Container limit = `-Xmx` + 0.5 GB + this + 10–15 % |
| `temp-directory` | `DUCKDB_TEMP_DIR` | A local SSD/NVMe path (not tmpfs, not NFS) |
| `max-temp-directory-size` | `DUCKDB_MAX_TEMP` | ~80 % of that volume |
| `max-concurrent-queries` | `DUCKDB_MAX_CONCURRENT` | 2–4 × vCPUs |
| `queue-capacity` | `DUCKDB_QUEUE_CAPACITY` | Peak concurrent callers minus slots |
| `default-timeout` / `max-timeout` | `DUCKDB_DEFAULT_TIMEOUT` | Your SLA, e.g. 60 s / 300 s |
| `allow-extension-install` | `DUCKDB_ALLOW_EXTENSION_INSTALL` | `false` (extensions are baked into the image) |
| `sandbox` | `DUCKDB_SANDBOX` | `true`, always |

### 2.2 AWS S3 (replaces Drill's `s3` storage plugin)

```yaml
duckdb:
  s3:
    - name: aws
      enabled: true
      provider: credential_chain     # IRSA on EKS, task role on ECS, instance profile on EC2: no keys in config
      region: eu-west-1
      scope: s3://your-analytics-bucket
  allowed-directories:
    - s3://your-analytics-bucket/    # every bucket/prefix the service may read, with a trailing slash
    - /etc/ssl/certs/                # httpfs needs the CA bundle when the sandbox is on
```

- Give the service's IAM role **read-only** access (`s3:GetObject`, `s3:ListBucket`) to exactly those prefixes.
- Use an **S3 gateway VPC endpoint**. Throughput is better and there is no NAT cost.
- Several buckets: add one secret per bucket (each with its own `scope`) and list each bucket in `allowed-directories`.

### 2.3 MySQL and PostgreSQL (replaces Trino's catalogs), using secrets (R11)

Point both at **read replicas**. Use a dedicated **read-only database user**, with a connection limit of at least `max-concurrent-queries × 4`, because DuckDB scans PostgreSQL in parallel over several connections.

Do **not** put passwords in the `attach:` connection strings. Disable those entries and attach through secrets in `bootstrap-sql`. That SQL runs before the sandbox locks the configuration:

```yaml
duckdb:
  attach: []                          # replaces the POC's pg/my entries
  bootstrap-sql:
    - >-
      CREATE SECRET pg_secret (TYPE postgres, HOST '${PG_HOST}', PORT ${PG_PORT:5432},
      DATABASE '${PG_DATABASE}', USER '${PG_USER}', PASSWORD '${PG_PASSWORD}')
    - ATTACH '' AS pg (TYPE postgres, SECRET pg_secret, READ_ONLY)
    - >-
      CREATE SECRET my_secret (TYPE mysql, HOST '${MYSQL_HOST}', PORT ${MYSQL_PORT:3306},
      DATABASE '${MYSQL_DATABASE}', USER '${MYSQL_USER}', PASSWORD '${MYSQL_PASSWORD}')
    - ATTACH '' AS my (TYPE mysql, SECRET my_secret, READ_ONLY)
```

- Inject `PG_PASSWORD` and `MYSQL_PASSWORD` from your secret store (Kubernetes Secret from AWS Secrets Manager, Vault, …). Never commit them.
- **Verify in staging:** `SELECT path FROM duckdb_databases()` must not show a password. (Phase 2 checked this setup against PostgreSQL 17 and MySQL 8.4: the path is empty and the password appears in no introspection function; see [09 §3.2](09-duckdb-capabilities-and-adoption.md#32-attaching-postgresql-and-mysql-through-secrets-readiness-item-r11).) Run it as an operator from a local DuckDB connected the same way; the service's guard denies that function to callers anyway.
- **Readiness:** the POC's health check (`DuckDbHealthIndicator`) reports `DEGRADED` when an `attach:` entry fails. Databases attached in `bootstrap-sql` are outside that check, so extend it to run `SELECT 1 FROM pg.information_schema.schemata LIMIT 1` and the same for `my`.
- Table names become `pg.<schema>.<table>` and `my.<database>.<table>`.

### 2.4 Stable dataset names (views)

Drill queries reference paths (``dfs.`/data/sales` ``) and Trino queries reference catalogs. Give each dataset a **stable view name** in `bootstrap-sql`. Application SQL then uses names, and storage can change without code changes:

```yaml
  bootstrap-sql:
    - CREATE VIEW sales AS SELECT * FROM read_parquet('s3://your-analytics-bucket/sales/*/*/*.parquet', hive_partitioning = true)
    - CREATE VIEW events AS SELECT * FROM read_json_auto('s3://your-analytics-bucket/events/*.json.gz')
    - CREATE VIEW customers AS SELECT * FROM pg.crm.customers
```

Hive partition columns such as `year=2026/month=12` become ordinary columns, and filters on them prune files.

## 3. Deploy

The image comes from the POC's `Dockerfile` or `Dockerfile.prebuilt`:

- Temurin 25 JRE base (glibc; DuckDB does not publish musl builds)
- extensions baked in
- non-root user

Kubernetes example: the "Standard" profile from [06 §4](06-sizing.md#4-recommended-starting-shapes-aws-ec2--eks--ecs), 8 vCPU and 64 GB nodes.

```yaml
apiVersion: apps/v1
kind: Deployment
metadata: { name: duckdb-query-service }
spec:
  replicas: 2                                   # minimum for availability; scale on CPU and queue depth
  selector: { matchLabels: { app: duckdb-query-service } }
  template:
    metadata: { labels: { app: duckdb-query-service } }
    spec:
      serviceAccountName: duckdb-query-service  # bound to the read-only S3 IAM role (IRSA)
      containers:
        - name: app
          image: <registry>/duckdb-query-service:<version>
          resources:
            requests: { cpu: "7", memory: 56Gi }
            limits:   { cpu: "7", memory: 56Gi }   # requests = limits: predictable CPU, no surprise OOM kills
          env:
            - { name: DUCKDB_THREADS, value: "7" }
            - { name: DUCKDB_MEMORY_LIMIT, value: 48GB }
            - { name: DUCKDB_MAX_CONCURRENT, value: "16" }
            - { name: DUCKDB_QUEUE_CAPACITY, value: "200" }
            - { name: DUCKDB_TEMP_DIR, value: /spill }
            - { name: DUCKDB_MAX_TEMP, value: 150GB }
            - { name: JAVA_OPTS, value: "-Xms2g -Xmx2g -XX:+UseG1GC -XX:+ExitOnOutOfMemoryError" }
            - { name: SPRING_PROFILES_ACTIVE, value: prod }
          envFrom:
            - secretRef: { name: duckdb-query-service-db }   # PG_*/MYSQL_* incl. passwords
          ports: [{ containerPort: 8080 }]
          readinessProbe: { httpGet: { path: /actuator/health/readiness, port: 8080 }, periodSeconds: 5 }
          livenessProbe:  { httpGet: { path: /actuator/health/liveness,  port: 8080 }, periodSeconds: 10, failureThreshold: 6 }
          volumeMounts: [{ name: spill, mountPath: /spill }]
      volumes:
        - name: spill
          ephemeral:            # node-local SSD/NVMe storage class; NOT emptyDir{medium: Memory}
            volumeClaimTemplate:
              spec: { accessModes: [ReadWriteOnce], storageClassName: local-nvme, resources: { requests: { storage: 200Gi } } }
---
apiVersion: policy/v1
kind: PodDisruptionBudget
metadata: { name: duckdb-query-service }
spec: { minAvailable: 1, selector: { matchLabels: { app: duckdb-query-service } } }
```

On ECS the same settings apply: a task role for S3, `cpu`/`memory` equal to the limits above, and a bind-mounted instance-store volume for `/spill`.

## 4. Integrate the application

The application must not call Drill, Trino or DuckDB directly. Put one interface in front of them, so that routing, shadowing and rollback are configuration, not code changes.

### 4.1 The gateway interface

```java
public interface QueryGateway {
    QueryResult run(String queryClass, String sql, int maxRows, Duration timeout);
}

public record QueryResult(List<Column> columns, List<List<Object>> rows, boolean truncated, String engine) {
    public record Column(String name, String type) {}
}
```

`queryClass` is a stable name for each kind of query the app issues, e.g. `sales-daily-summary` or `customer-orders-by-region`. All routing, flags and metrics are per class.

### 4.2 DuckDB client (Spring Boot 3.5 `RestClient`)

```java
@Component
public class DuckDbQueryClient {

    private final RestClient http;

    public DuckDbQueryClient(RestClient.Builder builder, @Value("${duckdb-service.url}") String baseUrl) {
        var factory = new JdkClientHttpRequestFactory();
        factory.setReadTimeout(Duration.ofSeconds(330));       // > the service's max-timeout
        this.http = builder.baseUrl(baseUrl).requestFactory(factory).build();
    }

    public QueryResult run(String sql, int maxRows, Duration timeout) {
        var body = Map.of("sql", sql, "maxRows", maxRows, "timeoutSeconds", timeout.toSeconds());
        for (int attempt = 1; ; attempt++) {
            try {
                var r = http.post().uri("/api/v1/query").body(body).retrieve().body(DuckDbResponse.class);
                return new QueryResult(r.columns(), r.rows(), r.truncated(), "duckdb");
            } catch (HttpClientErrorException.TooManyRequests busy) {      // 429: engine saturated
                if (attempt >= 3) throw busy;
                sleep(Duration.ofSeconds(2L * attempt));                   // honour Retry-After (2 s) with backoff
            }
            // 400 = SQL rejected by the guard, 422 = SQL error: do not retry.
            // 504 = timeout, 503 = out of memory: surface to the caller; do not retry automatically.
        }
    }

    record DuckDbResponse(String queryId, List<QueryResult.Column> columns, List<List<Object>> rows,
                          int rowCount, boolean truncated) {}

    private static void sleep(Duration d) {
        try { Thread.sleep(d); } catch (InterruptedException e) { Thread.currentThread().interrupt(); throw new IllegalStateException(e); }
    }
}
```

Add the JWT to these requests (R1), for example with an `OAuth2ClientHttpRequestInterceptor` or a client-credentials token.

### 4.3 Routing, shadow mode and fallback

```java
@Component
public class RoutingQueryGateway implements QueryGateway {

    enum Mode { LEGACY, SHADOW, DUCKDB, DUCKDB_WITH_FALLBACK }

    private final LegacyQueryClient legacy;          // your existing Drill/Trino JDBC code, unchanged
    private final DuckDbQueryClient duck;
    private final QueryRoutingProperties routing;    // mode per query class, from config / feature-flag service
    private final ResultComparator comparator;       // logs and counts mismatches + latency per class
    private final Executor shadowPool = Executors.newFixedThreadPool(8);   // bounded: shadowing must never hurt prod

    // constructor omitted

    @Override
    public QueryResult run(String queryClass, String sql, int maxRows, Duration timeout) {
        var duckSql = routing.duckSql(queryClass, sql);            // translated SQL for this class (§5)
        return switch (routing.mode(queryClass)) {
            case LEGACY -> legacy.run(sql, maxRows, timeout);
            case SHADOW -> {
                long t0 = System.nanoTime();
                var primary = legacy.run(sql, maxRows, timeout);
                long legacyNanos = System.nanoTime() - t0;
                CompletableFuture.runAsync(() -> {
                    long t1 = System.nanoTime();
                    try {
                        var shadow = duck.run(duckSql, maxRows, timeout);
                        comparator.compare(queryClass, primary, legacyNanos, shadow, System.nanoTime() - t1);
                    } catch (Exception e) {
                        comparator.shadowFailed(queryClass, e);
                    }
                }, shadowPool);
                yield primary;                                     // users always get the legacy answer
            }
            case DUCKDB -> duck.run(duckSql, maxRows, timeout);
            case DUCKDB_WITH_FALLBACK -> {
                try { yield duck.run(duckSql, maxRows, timeout); }
                catch (HttpServerErrorException | ResourceAccessException e) {   // 5xx or unreachable
                    yield legacy.run(sql, maxRows, timeout);
                }
            }
        };
    }
}
```

```yaml
query-routing:
  default-mode: LEGACY
  classes:
    sales-daily-summary:   { mode: SHADOW }
    customer-orders:       { mode: DUCKDB_WITH_FALLBACK }
```

**The comparator** must normalise before comparing:

- sort rows when the query has no `ORDER BY`
- compare numbers with a tolerance, e.g. 1e-9 relative, because DOUBLE sums differ in the last digits between engines
- convert dates and timestamps to ISO strings (Drill's REST API returns epoch milliseconds)
- treat NULL and empty strings explicitly

It must also emit metrics per class: match/mismatch counts and the latency of both engines. These are the inputs to the gates in §6.

## 5. Translate the SQL

Put translated SQL beside the original for each query class, e.g. in a `queries/<class>.duckdb.sql` file or a column in your query registry. Test each translation in shadow mode, never by inspection alone.

### 5.1 Drill → DuckDB

| Drill | DuckDB |
|---|---|
| ``SELECT * FROM dfs.`/data/sales/2026` `` | `SELECT * FROM read_parquet('/data/sales/2026/*.parquet')`, or a view (§2.4) |
| ``FROM s3.`bucket/path/*.parquet` `` | `FROM read_parquet('s3://bucket/path/*.parquet')` |
| ``FROM dfs.`/x.csv` `` with `columns[0]` | `FROM read_csv('/x.csv', header = false)` → `column0`, `column1`, … (or `header = true` for named columns) |
| `dir0`, `dir1` (directory columns) | `hive_partitioning = true` for `key=value` folders, or `filename = true` + `split_part(filename, '/', n)` |
| `` `identifier` `` (backticks) | `"identifier"` (double quotes) |
| `FLATTEN(array_col)` | `unnest(array_col)` |
| `KVGEN(map_col)` | `map_entries(map_col)` for MAP; for JSON objects use `json_keys` / `json_extract` |
| `CONVERT_FROM(col, 'JSON')` | `col::JSON`, then `col->>'$.field'` |
| `TO_DATE(s, 'yyyy-MM-dd')` (Joda patterns) | `strptime(s, '%Y-%m-%d')::DATE` (strftime patterns) |
| `TO_CHAR(d, 'yyyy-MM')` | `strftime(d, '%Y-%m')` |
| Implicit VARCHAR→number casts on CSV | DuckDB detects CSV types automatically; add explicit `CAST` where Drill relied on implicit casts |
| DECIMAL arithmetic | DuckDB is exact. **Expect differences where Drill was wrong** (Parquet v1 decimals, scale loss; see [05 §6.1](05-benchmark-results.md#61-correctness-drill-decimal-defects-reproduced)). Document them as fixes, not regressions |

### 5.2 Trino → DuckDB

| Trino | DuckDB |
|---|---|
| `postgresql.schema.table` | `pg.schema.table` |
| `mysql.database.table` | `my.database.table` |
| `hive.schema.table` (S3 via metastore) | `read_parquet('s3://…', hive_partitioning = true)`, or a view; no metastore needed |
| `approx_distinct(x)` | `approx_count_distinct(x)` |
| `approx_percentile(x, 0.95)` | `approx_quantile(x, 0.95)` |
| `cardinality(arr)` | `len(arr)` |
| `regexp_like(s, p)` | `regexp_matches(s, p)` |
| `json_extract_scalar(j, '$.a')` | `json_extract_string(j, '$.a')` or `j->>'$.a'` |
| `from_unixtime(x)` | `to_timestamp(x)` |
| `date_add('day', 7, d)` | `d + INTERVAL 7 DAY` |
| `date_diff('day', a, b)` | `date_diff('day', a, b)` (same) |
| `date_format(ts, '%Y-%m-%d %H:%i')` (MySQL patterns) | `strftime(ts, '%Y-%m-%d %H:%M')`. **Careful: minutes are `%i` in Trino and `%M` in DuckDB** |
| `CROSS JOIN UNNEST(arr) AS t(x)` | Same syntax works, or `SELECT unnest(arr)` |
| Large aggregation that Trino pushed down into PostgreSQL/MySQL | Usually nothing: DuckDB 2.0 sends a query whose tables all come from one database to that database whole (`pg_enable_remote_pushdown` / `mysql_enable_remote_pushdown`, default `true`). For a cross-source query, or to pin the behaviour, wrap the part that must run in the source: `SELECT * FROM postgres_query('pg', 'SELECT region, sum(amount) FROM sales GROUP BY 1')` (or `mysql_query('my', …)`) |

**Silent differences: same SQL, different answer, no error.** These are the dangerous ones, because they pass a syntax check and the shadow comparator only catches them when the affected column is compared. Values below were checked on DuckDB 2.0.1; the Trino behaviour is Trino's documented semantics, also reported by independent Athena engine v3 vs DuckDB comparisons ([09 §4.1](09-duckdb-capabilities-and-adoption.md#41-amazon-athena-on-duckdb-what-independent-tests-show)).

| Expression | Trino | DuckDB 2.0.1 | Write this in DuckDB to keep Trino's result |
|---|---|---|---|
| `7 / 2` (integers) | `3` (integer division) | `3.5` | `7 // 2` |
| `1 / 0`, `try(1 / 0)` | error / `NULL` | `inf` (no error, not NULL) | `CASE WHEN b = 0 THEN NULL ELSE a / b END` |
| `concat('a', NULL, 'b')` | `NULL` | `'ab'` (NULLs skipped) | `'a' \|\| NULL \|\| 'b'` (returns `NULL`) |
| `regexp_replace('a1b2', '[0-9]', 'X')` | `'aXbX'` (all matches) | `'aXb2'` (first match only) | `regexp_replace(s, p, r, 'g')` |
| `date_trunc('month', <date>)` | `DATE` | `TIMESTAMP` | `CAST(date_trunc('month', d) AS DATE)` |
| `<date> + INTERVAL '1' MONTH` | `DATE` | `TIMESTAMP` | `CAST(d + INTERVAL 1 MONTH AS DATE)` |
| `x -> x + 1` lambdas | supported | disabled by default in 2.0 (error, not silent) | `lambda x: x + 1` |

Add each of these as a rule in your SQL translation step and as a test case in the shadow comparator (compare types as well as values).

**Check what reaches the database:** `POST /api/v1/query/explain` shows either a `Postgres Query` / `MYSQL_QUERY` node (the whole query runs in the source) or `Postgres Scan` / `Mysql Scan` nodes with the pushed filters. Whole-query pushdown is not always faster: MySQL's executor was slower than DuckDB on a join in the phase 2 probe, so measure, and turn `mysql_enable_remote_pushdown` off for that source if needed (it applies to databases attached after the change, so put it in bootstrap SQL before `ATTACH`). If a filter on a large table is not pushed down, rewrite the predicate (e.g. avoid functions on the column) or use pass-through.

## 6. Roll out: Drill first, then Trino

Each phase has an exit gate. Rollback is always "set the class back to `LEGACY`", which is a configuration change.

### Phase A: replace Drill (UC1)

| Step | Action | Exit gate |
|---|---|---|
| A0 | Export Drill's query log (`sys.profiles` or the profile JSON files). Group queries into classes; record owner, frequency and p95 per class. **Check whether your Parquet files are v1 with decimal columns**, because Drill reads those wrongly today | Every class has a translation and an owner |
| A1 | Deploy 2 service replicas (§3) next to Drill. Load-test with replayed queries at 2× peak | p95 per class within SLA; no OOM kill; 429s only above the planned peak |
| A2 | Set all UC1 classes to `SHADOW` | ≥ 2 weeks; ≥ 99 % of results match after normalisation, with every mismatch explained (Drill defects count as explained) |
| A3 | Switch classes one at a time, lowest risk first, to `DUCKDB_WITH_FALLBACK`, then to `DUCKDB` | Each class 1 week without rollback or fallback calls |
| A4 | All UC1 classes on `DUCKDB` for 2 weeks; Drill idle but running | No rollback |
| A5 | **Retire Drill:** remove the container or hosts, its storage plugins and log volumes; remove `LegacyQueryClient` paths for UC1 | — |

### Phase B: replace Trino (UC2)

| Step | Action | Exit gate |
|---|---|---|
| B0 | Export Trino's query history (`system.runtime.queries`, or the event listener / query logs). Classify the queries; flag those that rely on aggregate or join pushdown into large tables | Translation, plus a pass-through plan for each flagged class |
| B1 | Point the service at the **read replicas** (§2.3); confirm their capacity with a replay at 2× peak | Replica CPU < 70 %, no connection-limit errors |
| B2 | All UC2 classes in `SHADOW` | [ADR-001 §5 gate](adr/ADR-001-duckdb-query-engine.md#5-gate-for-decommissioning-trino-use-case-2): ≥ 2 weeks, ≥ 99 % identical, DuckDB p95 ≤ Trino p95 × 1.2, no OOM |
| B3 | Switch class by class, as in A3 | As in A3 |
| B4 | All passing classes on `DUCKDB` for 2 weeks | — |
| B5 | **Retire Trino**, or shrink it to the classes that failed the gate, and review those for pass-through or pre-aggregation | — |

## 7. Operate

**Dashboards.** Prometheus metrics from `/actuator/prometheus`:

- p50/p95/p99 of `duckdb_query_seconds` by outcome
- `duckdb_queries_active` and `duckdb_queries_queued`
- the rate of `duckdb_queries_rejected_total` (429s) and `duckdb_queries_timeouts_total`
- container RSS against its limit
- spill directory usage
- read-replica CPU and connections

| Alert | Threshold (starting point) | Likely action |
|---|---|---|
| p95 latency per class | > SLA for 10 min | Check the queue depth; add replicas |
| 429 rate | > 1 % of requests for 5 min | Add replicas, or raise slots if CPU < 70 % |
| RSS | > 90 % of the container limit | Lower `memory-limit` or raise the container memory |
| Container restarts (OOM kill) | Any | Memory budget is wrong ([06 §1](06-sizing.md#1-how-a-duckdb-query-service-process-uses-memory)); find the query in the audit log |
| Spill usage | > 70 % of `max-temp-directory-size` | Find the heavy query; give it more memory or a bigger node |
| Health `DEGRADED` | Any | A source database is unreachable |

**Upgrades:**

- Stay on the DuckDB 2.0.x LTS line, supported to at least October 2027. Upgrade patch versions after `mvn verify` and a short shadow comparison on the new version.
- Bump the JDBC jar and the baked extensions **together**, because extensions are version-specific.
- Plan the move to the next LTS before October 2027.
- Plan the Spring Boot 4.x upgrade, or buy commercial support for 3.5, independently of DuckDB.

**Runbook:**

| Symptom | Check |
|---|---|
| A query is slow | `POST /api/v1/query/explain` with the same SQL: files and row groups scanned, pushdown, spill |
| A runaway query | `GET /api/v1/queries` to find it, `DELETE /api/v1/queries/{id}` to cancel it |
| Wrong results | Compare with the legacy engine through the `SHADOW` mode of that class |

---

## Checklist

- [ ] Service copied, POC-only code removed, package renamed (§1)
- [ ] R1 authentication, R2 per-role datasets, R3 audit log, R11 secrets-based ATTACH (§1, §2.3)
- [ ] S3 IAM role read-only and scoped; `allowed-directories` match it (§2.2)
- [ ] Read replicas, read-only DB users, connection limits (§2.3)
- [ ] Dataset views defined (§2.4)
- [ ] Image built with pinned DuckDB and extensions; deployed with 2+ replicas, local spill disk, PDB (§3)
- [ ] `QueryGateway` in the app; every query has a class; feature flags per class (§4)
- [ ] Comparator with normalisation and per-class metrics (§4.3)
- [ ] Translations for all Drill classes (§5.1); Phase A gates passed; **Drill retired** (§6)
- [ ] Translations for all Trino classes (§5.2); Phase B gates passed; **Trino retired or reduced** (§6)
- [ ] Dashboards and alerts live (§7)
