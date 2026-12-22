# DuckDB as a replacement for Apache Drill and Presto/Trino: assessment and POC

This repository evaluates whether **DuckDB** can replace **Apache Drill** for S3 and file queries, and **Presto/Trino** for MySQL and PostgreSQL federation, in a **Java 25 + Spring Boot 3.5** application. The evaluation is backed by research, an architecture assessment, a working POC and measured benchmarks.

## Outcome (summary)

| Use case | Decision | Key evidence (equal 2 vCPU / 6 GB per engine, single node) |
|---|---|---|
| Replace Apache Drill (S3/local files) | **GO** | 3.3–146× faster, ~30× throughput, 0 failures at 100 users; Drill returns wrong DECIMAL results |
| Replace single-node Presto/Trino (MySQL/PostgreSQL) | **CONDITIONAL GO** (shadow-traffic gate) | Faster on 7/9 queries, equal on 2; 1.6–2.1× throughput with ~1/6 memory |

Details: [benchmark report](docs/BENCHMARK-REPORT.md), [07 decision](docs/07-production-readiness-and-decision.md). **To implement it, start with the [implementation guide](docs/08-implementation-guide.md).**

## Deliverables

| # | Deliverable | Location |
|---|---|---|
| 1 | Research and feasibility report | [docs/01-research-report.md](docs/01-research-report.md) |
| 2 | Official documentation and industry adoption references | [docs/01-research-report.md §6](docs/01-research-report.md#6-industry-adoption) |
| 3 | Architecture diagrams and option assessment | [docs/02-architecture-assessment.md](docs/02-architecture-assessment.md) |
| 4 | Architecture decision record | [docs/adr/ADR-001-duckdb-query-engine.md](docs/adr/ADR-001-duckdb-query-engine.md) |
| 5 | DuckDB vs Drill vs Trino comparison | [docs/03-engine-comparison.md](docs/03-engine-comparison.md) |
| 6 | Spring Boot POC source | [poc/duckdb-query-service](poc/duckdb-query-service) |
| 7 | Dockerfiles and Compose | [docker-compose.yml](docker-compose.yml), [Dockerfile](poc/duckdb-query-service/Dockerfile), [Dockerfile.prebuilt](poc/duckdb-query-service/Dockerfile.prebuilt), [docker/](docker) |
| 8 | Datasets and DB init scripts | [datasets/generate.py](datasets/generate.py), [docker/postgres](docker/postgres), [docker/mysql](docker/mysql), [docker/minio](docker/minio) |
| 9 | REST API documentation | [docs/04-rest-api.md](docs/04-rest-api.md) |
| 10 | Benchmark results and charts | [docs/05-benchmark-results.md](docs/05-benchmark-results.md), raw data in [benchmarks/results](benchmarks/results) |
| 11 | CPU/RAM sizing | [docs/06-sizing.md](docs/06-sizing.md) |
| 12–15 | Production readiness, limitations and risks, migration strategy, Go/No-Go | [docs/07-production-readiness-and-decision.md](docs/07-production-readiness-and-decision.md) |
| — | **Implementation guide** (step by step: service, config, deployment, app integration, SQL translation, rollout, operations) | [docs/08-implementation-guide.md](docs/08-implementation-guide.md) |
| — | **Benchmark report, readable version** (data, hardware, results, charts) | [docs/BENCHMARK-REPORT.md](docs/BENCHMARK-REPORT.md) |
| — | **Phase 2: DuckDB 2.0 capabilities, production adopters and their patterns, lessons, design adjustments** | [docs/09-duckdb-capabilities-and-adoption.md](docs/09-duckdb-capabilities-and-adoption.md) |

## Quick start (developer machine)

Prerequisites:

- Docker with Compose v2, plus about 25 GB free disk for SF0.1/SF1 (about 60 GB with SF10).
- Python 3.10 or later with `pip install duckdb==2.0.1 requests trino` for data generation and benchmarks.
- JDK 25 and Maven 3.9 only if you build outside Docker.

```bash
# 1. Generate TPC-H datasets (CSV, Parquet, NDJSON; partitioned and multi-file variants)
python3 datasets/generate.py --sf 0.1 1          # ~100 MB and ~1 GB classes (add 10 for ~10 GB)

# 2. Start the core stack: MinIO (+ bucket seeding), PostgreSQL, MySQL (TPC-H loaded), DuckDB service
docker compose up -d --build
#    No internet inside docker build (corporate proxy / air-gapped)? Build on the host instead:
#    (cd poc/duckdb-query-service && ./build.sh) && APP_DOCKERFILE=Dockerfile.prebuilt docker compose up -d

# 3. Try it
curl -s localhost:8080/api/v1/engine/status | jq
curl -s -X POST "localhost:8080/api/v1/scenarios/C5/run?sf=sf1" | jq   # S3 x PostgreSQL x MySQL join
open http://localhost:8080/swagger-ui.html

# 4. Comparison engines and benchmarks
docker compose --profile compare up -d            # + Apache Drill 1.22 and Trino 484
sh docker/drill/configure.sh                      # register Drill's s3 + local storage plugins
python3 benchmarks/setup_trino.py                 # register hive.sf1.lineitem (Trino needs a metastore for S3)
./benchmarks/run_all.sh                           # full matrix, about 1-2 h on 4 vCPU
python3 benchmarks/report.py                      # tables and charts -> docs/05-benchmark-results.md assets
```

Service configuration lives in [application.yml](poc/duckdb-query-service/src/main/resources/application.yml) and every relevant value can be set through an environment variable:

- `DUCKDB_THREADS`, `DUCKDB_MEMORY_LIMIT`, `DUCKDB_MAX_CONCURRENT`, `DUCKDB_QUEUE_CAPACITY`
- `MINIO_*`, `PG_*`, `MYSQL_*`
- `AWS_S3_ENABLED`, `AWS_S3_SCOPE`, `AWS_REGION`

### Real AWS S3

- Set `AWS_S3_ENABLED=true` and `AWS_S3_SCOPE=s3://<bucket>`.
- Provide credentials through the standard AWS chain: environment variables, `~/.aws`, an EC2/ECS instance role, or EKS IRSA. DuckDB's `aws` extension `credential_chain` provider picks them up, so there are no keys in config.
- Add `s3://<bucket>/` to `duckdb.allowed-directories`.
- Scenario `A9` reads a public AWS Open Data object (us-west-2) with no credentials.

## Repository layout

```
docs/                     reports, ADR, comparison, benchmark results, sizing, decision
poc/duckdb-query-service  Spring Boot 3.5.16 / Java 25 / duckdb_jdbc 2.0.1.0
docker/                   init scripts and engine configs (PostgreSQL, MySQL, MinIO, Trino, Drill)
datasets/generate.py      TPC-H dataset generator (DuckDB dbgen)
benchmarks/               harness (bench.py), query set, JDBC microbenchmark, results (JSONL), report generator
```

## Test environment used for the published numbers

- Linux VM (cloud sandbox) with **4 vCPU, 15 GB RAM** and a virtio disk. Docker 29, cgroup v1.
- Each engine container is limited to **2 vCPU and 6 GB**, and only the engine under test runs.
- PostgreSQL 17 and MySQL 8.4 run with 2 vCPU and 3 GB each. MinIO runs unrestricted on the same host.
- These are **single-node, small-host** results. Section 1 of `docs/05-benchmark-results.md` covers what they do and do not show.
