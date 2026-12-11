# 06: Sizing (CPU, RAM, heap, memory_limit, temp storage, EC2)

Sizing is derived from the measurements in [05-benchmark-results.md](05-benchmark-results.md) and DuckDB's 2.0 performance guide. **Throughput numbers come from a 2 vCPU container on a small cloud VM with TPC-H SF1 data: re-measure with production queries before committing to instance counts** (see §5).

## 1. How a DuckDB query-service process uses memory

```
container memory limit  ≥  JVM heap (-Xmx)
                         + JVM non-heap (metaspace, threads, code cache, NIO)   ~0.3–0.5 GB
                         + DuckDB memory_limit                                 (native, outside the heap)
                         + headroom for allocator fragmentation and extensions   ~10–15 %
```

- DuckDB's memory is **native**, so a Java OutOfMemoryError never protects it. If the container limit is exceeded, the kernel **OOM-kills the whole process** [DOC, research §4].
- `memory_limit` covers DuckDB's buffer pool, which includes the **external file cache** of remote S3 data. The cache is why DuckDB's peak RSS reached 4.8 GB on SF10 CSV from S3 but only 1.25 GB from local disk [POC].
- When `memory_limit` is reached, DuckDB spills joins, aggregations, sorts and windows to `temp_directory` [DOC]. The SF10 full sort (F9) completed with `memory_limit=4GB` and spill [POC].

**Measured (POC container: `-Xmx1g`, `memory_limit=4GB`, 2 threads, 6 GB container):**

| State | Peak RSS (JVM + DuckDB) |
|---|---|
| Idle after startup | 342 MB |
| SF1 single queries | 0.4–1.6 GB |
| SF10 single queries | 0.8–4.8 GB |
| 100 concurrent users, SF1 file mix | 0.75 GB |
| 100 concurrent users, RDBMS mix | 0.63 GB |

The heap stays small because results are capped (`maxRows`) and streamed. **1 GB of heap was enough at 100 concurrent users.**

## 2. Rules

| Parameter | Rule | Source |
|---|---|---|
| `threads` | = vCPUs of the container (the default is all host cores, which is wrong in a container if the CPU quota is lower) | [DOC] + [POC] |
| `memory_limit` | **1–2 GB per thread** for aggregation-heavy work, **3–4 GB per thread** for join-heavy work; never below 125 MB per thread. Add the S3 working set you want cached. | [DOC](https://duckdb.org/docs/2.0/guides/performance/environment.html) |
| JVM heap | 1 GB up to 100 concurrent users with result caps of 1,000–10,000 rows; raise it only if `maxRows` is raised or results are buffered | [POC] |
| Container memory | `Xmx + 0.5 GB + memory_limit`, plus 10–15 % | §1 |
| Concurrent query slots (`max-concurrent-queries`) | 2–4 × vCPUs. Each running query competes for all threads; more slots raise latency, not throughput, once CPU is saturated | [POC] (§4 of the results) |
| Queue (`queue-capacity`) | Peak concurrent users minus slots; return 429 beyond this, and let the caller retry with backoff | [POC] |
| `temp_directory` | Local NVMe/SSD, not network storage or tmpfs (tmpfs counts against container memory). Size it at ≥ 2× the largest expected intermediate result (rule of thumb: 2× `memory_limit` per slot running large sorts or joins) | [DOC] + [ASSUMPTION] |
| `max_temp_directory_size` | Set it, so a runaway query fails instead of filling the disk | [DOC] |

## 3. Throughput per vCPU (for capacity planning)

| Workload (SF1, this POC) | Sustained QPS per vCPU | What limits it |
|---|---|---|
| S3 Parquet mix (full scan, selective filter, partition-pruned, 3-way join) | ~9.4 (18.8 QPS on 2 vCPU) | DuckDB CPU |
| MySQL/PG mix (filtered aggregations, point lookup, cross-database join) | ≥ 25 on the DuckDB side (20 QPS using 0.8 vCPU) | The source databases |

Production queries will differ. The method for estimating instance count:

```
replicas = ceil( peak_QPS × 1.3 headroom / (QPS_per_vCPU_for_our_query_mix × vCPUs_per_replica) ), minimum 2 for availability
```

The PostgreSQL and MySQL **read replicas** must be sized for the load as well. For UC2, the source databases became the bottleneck before DuckDB did.

## 4. Recommended starting shapes (AWS EC2 / EKS / ECS)

Instance prices are **approximate on-demand list prices for us-east-1 (Linux), given for comparison only. They are an [ASSUMPTION] that must be checked in the AWS Pricing Calculator before budgeting.**

| Profile | Instance (vCPU / RAM) | DuckDB settings | Container / JVM | Temp storage | ~USD/month (730 h) |
|---|---|---|---|---|---|
| **Small:** dev, test, low-volume internal analytics | m7i.xlarge (4 / 16 GB) | `threads=4`, `memory_limit=10GB`, 8 slots | 14 GB / `-Xmx1g` | 50 GB gp3 | ~150 |
| **Standard:** file + federation service replica (recommended starting point) | r7i.2xlarge (8 / 64 GB) | `threads=8`, `memory_limit=48GB`, 16 slots | 56 GB / `-Xmx2g` | 200 GB gp3, or use the "d" variant with NVMe | ~390 |
| **Join-heavy / SF100-class files** | r7gd.4xlarge (16 / 128 GB, local NVMe; Graviton ARM64 is supported by DuckDB) | `threads=16`, `memory_limit=100GB`, 24 slots | 112 GB / `-Xmx4g` | 950 GB local NVMe | ~800 |

Notes:

- **Run at least 2 replicas** behind a load balancer for availability. Replicas share nothing (each has its own in-memory instance and cache), so add replicas for throughput and use a bigger instance for bigger single queries.
- Memory-optimised (r-family) instances fit DuckDB better than compute-optimised ones, because the guidance is 1–4 GB per thread and the file cache benefits from extra RAM.
- **Graviton (ARM64)** is officially supported by DuckDB [DOC] and is usually cheaper per vCPU. The POC was validated on x86_64 only, so run the test suite on ARM64 before choosing it.
- Use glibc-based images (the POC uses Eclipse Temurin on Ubuntu). DuckDB documents musl builds as up to 5× slower [DOC].

### Comparison with the current engines (same 2 vCPU / 6 GB budget, measured)

| | DuckDB service | Drill 1.22 | Trino 484 |
|---|---|---|---|
| Idle RSS | 0.34 GB | 1.3 GB | 0.74 GB |
| Peak RSS under 100 users | 0.75 GB | 3.4 GB | 4.2 GB |
| Throughput at the same CPU | 18.8 QPS (files), 20 QPS (RDBMS) | 0.6 QPS (files) | 9.5–12.2 QPS (RDBMS) |

**Inference [ASSUMPTION]:** at our measured ratios, one DuckDB replica on the same hardware as today's Drill node replaces it with large headroom. For the Trino node, the federation load is limited by the source databases, so DuckDB needs roughly half the CPU Trino uses today. Validate with shadow traffic (see [07](07-production-readiness-and-decision.md)).

## 5. What to measure before final sizing

1. Replay a day of real Drill and Trino query logs against a shadow DuckDB replica, and record the p95 latency, CPU and peak RSS per query class.
2. The largest production file scans and joins (SF50/SF100-class), to set `memory_limit` and temp storage. These were not measurable on the test host.
3. Real AWS S3 from the target VPC (through an S3 gateway endpoint): request latency and throughput, and the cache hit ratio over a day.
4. The read-replica capacity of MySQL and PostgreSQL under the federated load.
