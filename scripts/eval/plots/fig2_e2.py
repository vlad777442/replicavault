#!/usr/bin/env python3
"""Fig. 2 (E2): throughput and p99 latency per workload, relative to vanilla.

  fig2_e2.py <results dir> <config A|B> [--out figures/eval]

Reads every bench.py JSON under <results dir> whose meta.config matches. Per workload
and system: the median over runs with a 95 % bootstrap CI, divided by vanilla's median
for that workload (an index to a common base, so every panel shares one y-axis).
Each run is drawn as a dot. Writes fig2-e2-<config>-{throughput,p99}.pdf and a CSV
with the absolute values (the table view).
"""
import argparse
import collections
import csv
import glob
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import style  # noqa: E402
from style import plt  # noqa: E402

ORDER = ["rbd-randwrite-4k", "rbd-randread-4k", "rbd-mix-4k", "rbd-seqwrite-64k", "rbd-seqread-64k",
         "rbd-seqwrite-1m", "rbd-seqread-1m", "rados-write", "rados-seq", "rados-rand", "rados-delete",
         "cephfs-create", "cephfs-stat", "cephfs-unlink", "rgw-put", "rgw-get", "rgw-delete"]
SHORT = {w: w.replace("rbd-", "RBD ").replace("rados-", "RADOS ").replace("cephfs-", "FS ")
         .replace("rgw-", "S3 ").replace("seqwrite", "seq wr").replace("seqread", "seq rd")
         .replace("randwrite", "rand wr").replace("randread", "rand rd") for w in ORDER}


def load(d, config):
    runs = collections.defaultdict(list)   # (workload, system) -> [result]
    for f in glob.glob(os.path.join(d, "**", "*.json"), recursive=True):
        try:
            j = json.load(open(f))
        except ValueError:
            continue
        if "meta" not in j or j.get("error") or j["meta"].get("config") != config:
            continue
        runs[(j["workload"], j["meta"]["system"])].append(j["result"])
    return runs


def metric(r, m):
    return r.get("ops_per_s") if m == "throughput" else (r.get("lat_ms") or {}).get("p99")


def plot(runs, m, out, config):
    wls = [w for w in ORDER if any(k[0] == w for k in runs)]
    systems = [k for k, *_ in style.SYSTEMS if any(s == k for _, s in runs)]
    if not wls or "vanilla" not in systems:
        print("no data with a vanilla baseline for config %s" % config)
        return
    fig, ax = plt.subplots(figsize=(style.COL2, 2.2))
    width = 0.8 / len(systems)
    rows = []
    for wi, w in enumerate(wls):
        base = style.median([metric(r, m) for r in runs.get((w, "vanilla"), []) if metric(r, m)])
        for si, s in enumerate(systems):
            xs = [metric(r, m) for r in runs.get((w, s), []) if metric(r, m) is not None]
            if not xs:
                continue
            med, (lo, hi) = style.median(xs), style.bootstrap_ci(xs)
            rows.append([w, s, len(xs), med, lo, hi, base])
            if not base:
                continue
            lab, col, hat = style.BY_KEY[s]
            x = wi + (si - (len(systems) - 1) / 2) * width
            ax.bar(x, med / base, width * 0.9, color=col, hatch=hat, edgecolor="white", linewidth=0.3,
                   label=lab if wi == 0 else None)
            ax.errorbar(x, med / base, yerr=[[med / base - lo / base], [hi / base - med / base]],
                        fmt="none", ecolor="#333333", elinewidth=0.6, capsize=1)
            ax.scatter([x] * len(xs), [v / base for v in xs], s=2, color="#333333", zorder=3, linewidths=0)
    ax.axhline(1.0, color="#555555", linewidth=0.6)
    ax.set_xticks(range(len(wls)))
    ax.set_xticklabels([SHORT[w] for w in wls], rotation=40, ha="right")
    ax.set_xlim(-0.6, len(wls) - 0.4)
    ax.set_ylabel("throughput relative to vanilla" if m == "throughput" else "p99 latency relative to vanilla")
    fig.legend(*ax.get_legend_handles_labels(), ncol=len(systems), frameon=False, loc="upper center",
               columnspacing=1.0, handlelength=1.6)
    fig.tight_layout(rect=(0, 0, 1, 0.9))
    os.makedirs(out, exist_ok=True)
    pdf = os.path.join(out, "fig2-e2-%s-%s.pdf" % (config, m))
    fig.savefig(pdf)
    unit = "ops/s" if m == "throughput" else "ms"
    with open(pdf[:-4] + ".csv", "w", newline="") as f:
        c = csv.writer(f)
        c.writerow(["workload", "system", "runs", "median_" + unit, "ci95_lo", "ci95_hi", "vanilla_median"])
        c.writerows(rows)
    print(pdf)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("results")
    ap.add_argument("config")
    ap.add_argument("--out", default="figures/eval")
    a = ap.parse_args()
    style.setup()
    runs = load(a.results, a.config)
    for m in ("throughput", "p99"):
        plot(runs, m, a.out, a.config)


if __name__ == "__main__":
    main()
