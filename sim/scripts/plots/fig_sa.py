#!/usr/bin/env python3
"""Figure S-A: storage cost (physical bytes / live bytes) against the overwrite recovery point, every system,
window T = 7 d (B1 and B3 history H = T + I), Alibaba fleet. (a) median, (b) 95th percentile.

Cost is the steady state: every quantity averaged over [measured start + one full window, end of trace).
  RV:  3 live + vault (both copies);   RV-asym: T2 = T1/4.
  B1:  3 live + clones (x 3).
  B3:  3 live + primary mirror snapshots + secondary baseline (as built: 2 images x r2; ideal: 1 x r2) + history.
       Its history and primary means come from blkpost's steady means (over [start + H, end) and [start + I, end)).
Deletes are not on the plot: their recovery point is 0 for RV, and the same as overwrites for B1 and B3.
Usage: fig_sa.py SERIES_NPZ RESULT_JSON OUTPDF [T_minutes]
"""
import json, os, sys
import numpy as np
sys.path.insert(0, os.path.dirname(__file__))
from common import *

z = np.load(sys.argv[1]); r = json.load(open(sys.argv[2])); out = sys.argv[3]
T = int(sys.argv[4]) if len(sys.argv) > 4 else 7 * 1440
st = int(z["start"][0]); M = int(z["M"][0]); live = z["live"].astype(float)
inc = r["incidents"]
R, R2 = r["params"]["R"], r["params"]["R2"]


def steady_cost(extra, frm):
    sl = slice(min(frm, M - 1), M)
    return float((R * live[sl] + extra[sl]).mean() / live[sl].mean())


pts = {"RV": [], "RV-asym": [], "B1": [], "B3": [], "B3-ideal": []}
for E in r["params"]["epochs"]:
    for name, suf in (("RV", "sym"), ("RV-asym", "asym")):
        c = steady_cost(z[f"rv_E{E}_T{T}_{suf}"].astype(float), st + E + T)
        rp = inc[f"P{E}"]["rp_overwrite_min"]
        pts[name].append((rp["median"], rp["p95"], c, f"E={E}"))
for I in r["params"]["intervals"]:
    rp = inc[f"P{I}"]["rp_overwrite_min"]
    pts["B1"].append((rp["median"], rp["p95"], steady_cost(z[f"b1_I{I}_T{T}"].astype(float), st + T + I), f"I={I}"))
    rp3 = inc[f"B3_I{I}"]["rp_min"]
    for name, var, base in (("B3", "built", 2), ("B3-ideal", "ideal", 1)):
        x = [y for y in r["b3"] if y["I"] == I and y["T"] == T and y["variant"] == var][0]
        sl = slice(min(st + T + I, M - 1), M)
        lv = live[sl].mean()
        hist = x["secondary_history_bytes"]["steady_mean"] or x["secondary_history_bytes"]["mean"]
        prim = x["primary_mirror_snap_bytes"]["steady_mean"] or x["primary_mirror_snap_bytes"]["mean"]
        c = (R * lv + base * R2 * lv + hist + prim) / lv
        pts[name].append((rp3["median"], rp3["p95"], c, f"I={I}"))

setup()
fig, axs = plt.subplots(1, 2, figsize=(FULL_W, 2.4), sharey=True)
labels = {"RV": "ReplicaVault", "RV-asym": "ReplicaVault, T2 = T1/4", "B1": "B1 in-cluster snapshots",
          "B3": "B3 second cluster (as built)", "B3-ideal": "B3 second cluster (ideal)"}
for ai, ax in enumerate(axs):
    for i, (name, P) in enumerate(pts.items()):
        P = sorted(P, key=lambda q: q[ai])
        x = [q[ai] for q in P]; y = [q[2] for q in P]
        ax.plot(x, y, color=SYSTEM[name], ls=STYLES[i], marker=MARKERS[i], ms=3.5, lw=1.2, label=labels[name])
        if name in ("RV", "B3"):
            for q in P:
                ax.annotate(q[3].replace("E=", "").replace("I=", ""), (q[ai], q[2]), textcoords="offset points",
                            xytext=(4, 3 if name == "RV" else 2), fontsize=5.5, color=INK2)
    ax.axhline(R, color=SYSTEM["B0"], lw=0.8, ls=(0, (2, 2)))
    ax.text(0.98, R, "B0: 3 replicas, no history", transform=ax.get_yaxis_transform(), ha="right", va="bottom", fontsize=6, color=INK2)
    ax.set_xscale("log"); ax.set_xticks([1, 10, 60, 360, 1440]); ax.set_xticklabels(["1 min", "10 min", "1 h", "6 h", "1 d"])
    ax.set_xlabel(("Median" if ai == 0 else "95th-percentile") + " overwrite recovery point")
    ax.text(0.0, 1.03, "(a)" if ai == 0 else "(b)", transform=ax.transAxes, va="bottom", fontsize=7, color=INK)
axs[0].set_ylabel("Physical bytes ÷ live bytes")
axs[0].set_ylim(bottom=0)
h, l = axs[0].get_legend_handles_labels()
fig.legend(h, l, loc="upper center", bbox_to_anchor=(0.5, 0.0), ncol=3, handlelength=2.6)
fig.savefig(out)
json.dump({k: v for k, v in pts.items()}, open(os.path.splitext(out)[0] + ".points.json", "w"), indent=1)
print("wrote", out)
