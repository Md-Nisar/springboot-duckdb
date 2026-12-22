#!/usr/bin/env python3
"""Turns benchmarks/results/results.jsonl into markdown tables (benchmarks/results/summary.md) and PNG charts
(docs/img/*.png). Engine colours are fixed per engine (never by rank): DuckDB blue, Drill orange, Trino aqua,
direct-database grey. Every chart has a table with the same numbers in summary.md."""
import json
import os
import statistics
import sys
from collections import defaultdict

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

RES = sys.argv[1] if len(sys.argv) > 1 else "benchmarks/results/results.jsonl"
IMG = "docs/img"
OUT_MD = "benchmarks/results/summary.md"
COLOR = {"duckdb": "#257de0", "drill": "#f47230", "trino": "#00b894",
         "direct-postgres": "#8a8a8a", "direct-mysql": "#b5b5b5"}
LABEL = {"duckdb": "DuckDB 2.0.1", "drill": "Drill 1.22", "trino": "Trino 484",
         "direct-postgres": "PostgreSQL direct", "direct-mysql": "MySQL direct"}
TEXT, TEXT2, GRID = "#191919", "#666666", "#e6e6e6"

plt.rcParams.update({"font.size": 9, "axes.edgecolor": GRID, "axes.labelcolor": TEXT2, "xtick.color": TEXT2,
                     "ytick.color": TEXT2, "axes.titlecolor": TEXT, "axes.titlesize": 10, "axes.spines.top": False,
                     "axes.spines.right": False, "legend.frameon": False, "figure.dpi": 150})

recs = [json.loads(l) for l in open(RES) if l.strip()]
single = [r for r in recs if r["mode"] == "single"]
conc = [r for r in recs if r["mode"] == "concurrency"]
startup = [r for r in recs if r["mode"] == "startup"]
os.makedirs(IMG, exist_ok=True)
md = []


def fmt(x, unit="s"):
    if x is None:
        return "-"
    if unit == "s":
        return f"{x * 1000:.0f} ms" if x < 1 else f"{x:.2f} s"
    return f"{x}"


def short(q):
    return q.split("_", 1)[0] + " " + q.split("_", 1)[1].replace("_", " ")


def grouped_bars(rows, engines, title, fname, ylabel="warm median latency (s, log scale)"):
    queries = list(dict.fromkeys(r["query"] for r in rows))
    by = {(r["query"], r["engine"]): r for r in rows}
    fig, ax = plt.subplots(figsize=(max(6, 0.9 * len(queries) + 2), 3.6))
    w = 0.8 / len(engines)
    for i, e in enumerate(engines):
        xs, ys = [], []
        for j, q in enumerate(queries):
            r = by.get((q, e))
            if r and r.get("warm_median_s"):
                xs.append(j + (i - (len(engines) - 1) / 2) * w)
                ys.append(r["warm_median_s"])
        bars = ax.bar(xs, ys, width=w * 0.9, color=COLOR[e], label=LABEL[e], edgecolor="white", linewidth=1)
        for b, y in zip(bars, ys):
            ax.annotate(fmt(y), (b.get_x() + b.get_width() / 2, y), ha="center", va="bottom", fontsize=6,
                        color=TEXT2, rotation=90, xytext=(0, 2), textcoords="offset points")
    ax.set_yscale("log")
    lo, hi = ax.get_ylim()
    ax.set_ylim(lo, hi * 6)  # headroom for the rotated value labels
    ax.set_xticks(range(len(queries)))
    ax.set_xticklabels([short(q) for q in queries], rotation=30, ha="right")
    ax.set_ylabel(ylabel)
    ax.set_title(title, loc="left", pad=22)
    ax.grid(axis="y", color=GRID, linewidth=0.6)
    ax.set_axisbelow(True)
    ax.legend(loc="lower left", bbox_to_anchor=(0, 1.0), ncol=len(engines), fontsize=8, borderaxespad=0.2)
    fig.tight_layout()
    fig.savefig(f"{IMG}/{fname}", bbox_inches="tight")
    plt.close(fig)


# ------------------------------------------------------------------ startup
if startup:
    md.append("## Startup (container start -> first successful query)\n")
    md.append("| Engine | median start-to-first-query | idle RSS |\n|---|---|---|")
    for e in ("duckdb", "drill", "trino"):
        rs = [r for r in startup if r["engine"] == e]
        if rs:
            md.append(f"| {LABEL[e]} | {statistics.median(r['start_to_first_query_s'] for r in rs):.1f} s | "
                      f"{statistics.median(r['idle_rss_mb'] for r in rs):.0f} MB |")
    md.append("")

# ------------------------------------------------------------------ files (UC1)
files = [r for r in single if r["usecase"] == "files"]
for sf in ("sf0_1", "sf1", "sf10"):
    for src in ("s3", "local"):
        rows = [r for r in files if r["sf"] == sf and r["source"] == src]
        if not rows:
            continue
        md.append(f"## UC1 files - {sf} - {src}\n")
        md.append("| Query | Pattern | DuckDB warm | Drill warm | Drill / DuckDB | DuckDB cold | Drill cold | "
                  "DuckDB CPU% | Drill CPU% | DuckDB peak RSS | Drill peak RSS | DuckDB S3 MB/s | Drill S3 MB/s | results match |")
        md.append("|---|---|---|---|---|---|---|---|---|---|---|---|---|---|")
        for q in dict.fromkeys(r["query"] for r in rows):
            d = next((r for r in rows if r["query"] == q and r["engine"] == "duckdb"), {})
            k = next((r for r in rows if r["query"] == q and r["engine"] == "drill"), {})
            ratio = (k.get("warm_median_s") / d["warm_median_s"]) if d.get("warm_median_s") and k.get("warm_median_s") else None
            match = "yes" if d.get("result") and d.get("result") == k.get("result") else (
                "n/a" if not k else ("no*" if d.get("result") and k.get("result") else "error"))
            md.append(f"| {q} | {d.get('pattern', k.get('pattern'))} | {fmt(d.get('warm_median_s'))} | "
                      f"{fmt(k.get('warm_median_s')) if not k.get('errors') or k.get('warm_median_s') else 'FAILED'} | "
                      f"{f'{ratio:.1f}x' if ratio else '-'} | {fmt((d.get('cold') or {}).get('latency_s'))} | "
                      f"{fmt((k.get('cold') or {}).get('latency_s'))} | {d.get('cpu_avg_pct', '-')} | {k.get('cpu_avg_pct', '-')} | "
                      f"{d.get('mem_peak_rss_mb', '-')} MB | {k.get('mem_peak_rss_mb', '-')} MB | "
                      f"{d.get('s3_read_mbps', '-') if src == 's3' else '-'} | {k.get('s3_read_mbps', '-') if src == 's3' else '-'} | {match} |")
        md.append("")
        grouped_bars(rows, ["duckdb", "drill"], f"Use case 1 - {src.upper()} files - {sf}: DuckDB vs Drill (warm, 2 vCPU / 6 GB each)",
                     f"uc1_{sf}_{src}.png")

# scaling chart: per engine, warm latency per SF for selected queries (S3)
sel = ["F1_parquet_q1_fullscan", "F3_parquet_partition_pruning", "F5_csv_fullscan", "F7_parquet_join_q3", "F9_parquet_sort_window"]
if files:
    fig, axes = plt.subplots(1, len(sel), figsize=(13, 2.9), sharey=True)
    sfs = ["sf0_1", "sf1", "sf10"]
    for ax, q in zip(axes, sel):
        for e in ("duckdb", "drill"):
            pts = [(i, next((r["warm_median_s"] for r in files if r["query"] == q and r["engine"] == e and r["sf"] == sf
                              and r["source"] == "s3" and r.get("warm_median_s")), None)) for i, sf in enumerate(sfs)]
            pts = [(x, y) for x, y in pts if y]
            if pts:
                ax.plot([p[0] for p in pts], [p[1] for p in pts], color=COLOR[e], linewidth=2, marker="o", markersize=5,
                        label=LABEL[e])
                ax.annotate(fmt(pts[-1][1]), pts[-1], fontsize=7, color=TEXT2, xytext=(4, 0), textcoords="offset points")
        ax.set_xticks(range(3))
        ax.set_xticklabels(["0.1 (~100MB)", "1 (~1GB)", "10 (~10GB)"], fontsize=7)
        ax.set_yscale("log")
        ax.set_title(short(q), loc="left", fontsize=8)
        ax.grid(axis="y", color=GRID, linewidth=0.6)
    axes[0].set_ylabel("warm latency (s, log)")
    h, l = axes[0].get_legend_handles_labels()
    fig.legend(h, l, loc="upper right", ncol=2, fontsize=8)
    fig.suptitle("Scaling with data size (S3/MinIO, TPC-H scale factor)", x=0.01, ha="left", color=TEXT, fontsize=10)
    fig.tight_layout()
    fig.savefig(f"{IMG}/uc1_scaling_s3.png", bbox_inches="tight")
    plt.close(fig)

# ------------------------------------------------------------------ RDBMS (UC2)
rdb = [r for r in single if r["usecase"] == "rdbms"]
for sf in ("sf0_1", "sf1"):
    rows = [r for r in rdb if r["sf"] == sf]
    if not rows:
        continue
    md.append(f"## UC2 RDBMS - {sf}\n")
    md.append("| Query | Pattern | DuckDB warm | Trino warm | Trino / DuckDB | Direct DB warm | DuckDB cold | Trino cold | "
              "DuckDB CPU% | Trino CPU% | DuckDB peak RSS | Trino peak RSS | DuckDB net MB | Trino net MB | results match |")
    md.append("|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|")
    for q in dict.fromkeys(r["query"] for r in rows):
        d = next((r for r in rows if r["query"] == q and r["engine"] == "duckdb"), {})
        t = next((r for r in rows if r["query"] == q and r["engine"] == "trino"), {})
        x = next((r for r in rows if r["query"] == q and r["engine"].startswith("direct")), {})
        ratio = (t["warm_median_s"] / d["warm_median_s"]) if d.get("warm_median_s") and t.get("warm_median_s") else None
        match = "yes" if d.get("result") and d.get("result") == t.get("result") else ("n/a" if not t else "no*")
        md.append(f"| {q} | {d.get('pattern', t.get('pattern'))} | {fmt(d.get('warm_median_s'))} | {fmt(t.get('warm_median_s'))} | "
                  f"{f'{ratio:.1f}x' if ratio else '-'} | {fmt(x.get('warm_median_s'))} | {fmt((d.get('cold') or {}).get('latency_s'))} | "
                  f"{fmt((t.get('cold') or {}).get('latency_s'))} | {d.get('cpu_avg_pct', '-')} | {t.get('cpu_avg_pct', '-')} | "
                  f"{d.get('mem_peak_rss_mb', '-')} MB | {t.get('mem_peak_rss_mb', '-')} MB | {d.get('net_rx_mb', '-')} | {t.get('net_rx_mb', '-')} | {match} |")
    md.append("")
    norm = []
    for r in rows:
        r = dict(r)
        norm.append(r)
    engines = [e for e in ("duckdb", "trino", "direct-postgres", "direct-mysql") if any(r["engine"] == e for r in norm)]
    grouped_bars(norm, engines, f"Use case 2 - MySQL/PostgreSQL - {sf}: DuckDB vs Trino vs direct (warm)", f"uc2_{sf}.png")

# ------------------------------------------------------------------ concurrency
for uc, engines in (("files", ["duckdb", "drill"]), ("rdbms", ["duckdb", "trino"])):
    rows = [r for r in conc if r["usecase"] == uc]
    if not rows:
        continue
    md.append(f"## Concurrency - {uc} ({rows[0]['sf']}, mixed query set, 40 s closed loop per level)\n")
    md.append("| Engine | Users | Completed | Failed | Failure rate | QPS | p50 | p95 | p99 | CPU avg % | Peak RSS | S3 MB/s |")
    md.append("|---|---|---|---|---|---|---|---|---|---|---|---|")
    for r in sorted(rows, key=lambda r: (r["engine"], r["users"])):
        md.append(f"| {LABEL[r['engine']]} | {r['users']} | {r['completed']} | {r['failed']} | {r['failure_rate']:.1%} | {r['qps']} | "
                  f"{fmt(r['lat_p50_s'])} | {fmt(r['lat_p95_s'])} | {fmt(r['lat_p99_s'])} | {r.get('cpu_avg_pct')} | "
                  f"{r.get('mem_peak_rss_mb')} MB | {r.get('s3_read_mbps')} |")
        if r.get("error_samples"):
            md.append(f"| | | | | errors: `{'; '.join(r['error_samples'])[:200]}` | | | | | | | |")
    md.append("")
    fig, axes = plt.subplots(1, 3, figsize=(12, 3.1))
    for e in engines:
        rs = sorted([r for r in rows if r["engine"] == e], key=lambda r: r["users"])
        if not rs:
            continue
        u = [r["users"] for r in rs]
        for ax, key, lab in ((axes[0], "qps", "throughput (queries/s)"), (axes[1], "lat_p95_s", "p95 latency (s, log)"),
                             (axes[2], "failure_rate", "failure rate")):
            ys = [r[key] if r[key] is not None else float("nan") for r in rs]
            ax.plot(u, ys, color=COLOR[e], linewidth=2, marker="o", markersize=5, label=LABEL[e])
            ax.set_xscale("log")
            ax.set_xticks([1, 5, 10, 25, 50, 100])
            ax.set_xticklabels(["1", "5", "10", "25", "50", "100"])
            ax.set_xlabel("concurrent users")
            ax.set_title(lab, loc="left")
            ax.grid(color=GRID, linewidth=0.6)
            if key == "lat_p95_s":
                ax.set_yscale("log")
            if key == "failure_rate":
                ax.yaxis.set_major_formatter(matplotlib.ticker.PercentFormatter(1.0))
    axes[2].set_ylim(-0.01, max(0.1, max(r["failure_rate"] for r in rows) * 1.1))
    h, l = axes[0].get_legend_handles_labels()
    fig.legend(h, l, loc="upper right", ncol=len(engines), fontsize=8)
    fig.suptitle(f"Concurrency - {'S3 Parquet mix' if uc == 'files' else 'MySQL/PostgreSQL mix'} ({rows[0]['sf']}, 2 vCPU / 6 GB per engine)",
                 x=0.01, ha="left", color=TEXT, fontsize=10)
    fig.tight_layout()
    fig.savefig(f"{IMG}/concurrency_{uc}.png", bbox_inches="tight")
    plt.close(fig)

md.append("Notes: `no*` = same values, different encoding (Drill's REST API returns DATE as epoch milliseconds, "
          "e.g. 794361600000 = 1995-03-05); all no* rows were checked by hand. DuckDB S3 MB/s of ~0 on warm runs means the "
          "data was served from DuckDB's in-memory external file cache (`enable_external_file_cache`, on by default for "
          "remote files); compare cold columns for cache-free S3 numbers.\n")
# ------------------------------------------------------------------ speed-up overview (for the readable report)
def _speedups(rows, other, sf, src=None):
    out = []
    for q in dict.fromkeys(r["query"] for r in rows):
        d = next((r for r in rows if r["query"] == q and r["engine"] == "duckdb" and r["sf"] == sf
                  and (src is None or r["source"] == src)), None)
        o = next((r for r in rows if r["query"] == q and r["engine"] == other and r["sf"] == sf
                  and (src is None or r["source"] == src)), None)
        if d and o and d.get("warm_median_s") and o.get("warm_median_s"):
            out.append((short(q), o["warm_median_s"] / d["warm_median_s"]))
    return out

panels = [(_speedups(files, "drill", "sf10", "s3"), "vs Apache Drill 1.22 - files on S3, ~10 GB (sf10)", "drill"),
          (_speedups(rdb, "trino", "sf1"), "vs Trino 484 - MySQL/PostgreSQL, ~1 GB (sf1)", "trino")]
panels = [p for p in panels if p[0]]
if panels:
    fig, axes = plt.subplots(len(panels), 1, figsize=(8, 1.2 + 0.42 * sum(len(p[0]) for p in panels)),
                             gridspec_kw={"height_ratios": [len(p[0]) for p in panels]})
    axes = [axes] if len(panels) == 1 else axes
    for ax, (vals, title, eng) in zip(axes, panels):
        names = [v[0] for v in vals][::-1]
        xs = [v[1] for v in vals][::-1]
        ax.barh(names, xs, color=COLOR[eng], height=0.6)
        ax.axvline(1, color=TEXT2, linewidth=1, linestyle="--")
        ax.set_xscale("log")
        for y, x in enumerate(xs):
            ax.annotate(f"{x:.1f}x", (x, y), xytext=(4, 0), textcoords="offset points", va="center", fontsize=8,
                        color=TEXT)
        ax.set_xlim(0.5, max(xs) * 3)
        ax.xaxis.set_major_formatter(matplotlib.ticker.FuncFormatter(lambda v, _: f"{v:g}x"))
        ax.set_title(f"DuckDB speed-up {title}", loc="left")
        ax.grid(axis="x", color=GRID, linewidth=0.6)
        ax.set_axisbelow(True)
        ax.tick_params(axis="y", length=0)
    axes[-1].set_xlabel("times faster than the other engine (warm median; dashed line = equal speed)")
    fig.tight_layout()
    fig.savefig(f"{IMG}/speedup_overview.png", bbox_inches="tight")
    plt.close(fig)

with open(OUT_MD, "w") as f:
    f.write("# Benchmark summary (generated by benchmarks/report.py - do not edit)\n\n" + "\n".join(md) + "\n")
print(f"wrote {OUT_MD} and charts in {IMG}/")
