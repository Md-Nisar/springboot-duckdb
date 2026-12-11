# REST API: duckdb-query-service

Base URL: `http://localhost:8080`. The live OpenAPI 3 spec is at `/v3/api-docs` and Swagger UI at `/swagger-ui.html`; both should be disabled in production (`springdoc.api-docs.enabled=false`). Errors are returned as RFC 9457 `application/problem+json`.

## Query

### `POST /api/v1/query`

Runs one read-only SQL query in DuckDB's dialect. It can read S3/MinIO, local files and the attached databases (`pg.<schema>.<table>`, `my.<database>.<table>`).

Request:

```json
{ "sql": "SELECT l_returnflag, count(*) FROM read_parquet('s3://tpch/sf1/parquet/lineitem.parquet') GROUP BY 1",
  "maxRows": 1000, "timeoutSeconds": 60 }
```

| Field | Default | Bound |
|---|---|---|
| `maxRows` | `duckdb.default-max-rows` (10 000) | `duckdb.hard-max-rows` (100 000) |
| `timeoutSeconds` | `duckdb.default-timeout` (300 s) | `duckdb.max-timeout` (900 s). It covers queue wait plus execution. |

Response `200`:

```json
{ "queryId": "4f5c...", "engine": "duckdb",
  "columns": [{"name": "l_returnflag", "type": "VARCHAR"}, {"name": "count_star()", "type": "BIGINT"}],
  "rows": [["A", 1478493], ["N", 3043852], ["R", 1478870]],
  "rowCount": 3, "truncated": false,
  "timings": {"queuedMs": 0, "executionMs": 71, "fetchMs": 0, "totalMs": 72} }
```

`truncated: true` means more rows existed than `maxRows`. Results are streamed from DuckDB and reading stops at the limit.

| Status | When |
|---|---|
| 400 `SQL rejected` | Not exactly one `SELECT`/`WITH`/`FROM`/`DESCRIBE`/`SUMMARIZE` statement, or a denied function (`postgres_execute`, `mysql_execute`, `query`, `getenv`, `duckdb_secrets`, ...) |
| 422 `Query failed` | SQL or binder error, missing file, or access outside `allowed-directories` ("disabled by configuration") |
| 429 `Engine busy` (+ `Retry-After: 2`) | `max-concurrent-queries` are running and `queue-capacity` are queued |
| 503 `Engine out of memory` | DuckDB could not get memory within `memory_limit` and could not spill |
| 504 `Query timeout` | Timeout reached. The DuckDB statement is cancelled. |

### `POST /api/v1/query/explain`

Same body as above. Returns `EXPLAIN ANALYZE` output: an operator tree with timings, rows, files and row groups scanned, pushed-down filters, and the projection list.

### `GET /api/v1/queries` and `DELETE /api/v1/queries/{queryId}`

The first lists the queries running now. The second cancels one: `202` if it was running, `404` otherwise.

## Scenarios (POC catalogue, `src/main/resources/scenarios.yml`)

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/v1/scenarios` | List scenarios A1–A9 (S3/AWS), B1–B6 (local files) and C1–C8 (MySQL/PostgreSQL/cross-source) |
| POST | `/api/v1/scenarios/{id}/run?sf=sf1[&maxRows=&timeoutSeconds=&explain=true]` | Run a scenario on DuckDB. Query parameters fill the `${placeholders}`. |
| POST | `/api/v1/scenarios/{id}/direct?sf=sf1` | Run the scenario's native SQL directly on MySQL/PostgreSQL, without DuckDB, as a baseline |

Placeholder values are restricted to `[A-Za-z0-9_./:\-=*]`.

## Direct database baseline

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/v1/direct` | Configured targets (`postgres`, `mysql`) |
| POST | `/api/v1/direct/{target}` | Body `{ "sql": "...", "maxRows": 100 }`. Native SQL over a read-only Hikari pool. |

## Engine and operations

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/v1/engine/status` | DuckDB and Java versions, engine startup ms, threads, memory_limit, sandbox flag, loaded extensions, ATTACH status, admission-control counters (active, queued, rejected, timeouts), DuckDB native memory by tag (`duckdb_memory()`), JVM heap |
| GET | `/actuator/health` (`/liveness`, `/readiness`) | `UP` when DuckDB answers and every ATTACH succeeded. `DEGRADED` when a source database is unreachable. |
| GET | `/actuator/prometheus` | Metrics, including `duckdb_query_seconds{outcome=success\|error\|timeout}` (histogram), `duckdb_queries_active`, `duckdb_queries_queued`, `duckdb_queries_rejected_total` and `duckdb_queries_timeouts_total` |

## Examples

```bash
# S3 (MinIO) Parquet with hive partition pruning
curl -s -X POST localhost:8080/api/v1/scenarios/A3/run?sf=sf1 | jq .timings

# Cross-source join: MySQL customer x PostgreSQL orders x S3 Parquet lineitem
curl -s -X POST localhost:8080/api/v1/scenarios/C5/run?sf=sf1 | jq '.rows[0]'

# Check what was pushed down into PostgreSQL
curl -s -X POST localhost:8080/api/v1/query/explain -H 'Content-Type: application/json' \
  -d '{"sql":"SELECT count(*) FROM pg.sf1.orders WHERE o_orderdate >= DATE '\''1998-01-01'\''"}' | jq -r '.rows[0][1]'

# Rejected by the guard (400)
curl -s -X POST localhost:8080/api/v1/query -H 'Content-Type: application/json' -d '{"sql":"DROP TABLE x"}'
```
