#!/usr/bin/env python3
"""Figure S-E: catch rate of injected attacks against the fleet vault (capacity), fixed and dynamic windows,
Alibaba, pools of N volumes, horizon H_d = 7 d. Columns: full encryption, slow drip 2 %/day; rows: detection 4 d, 14 d.
Usage: fig_se.py S5_JSON OUTPDF [N]"""
import json, os, sys
sys.path.insert(0, os.path.dirname(__file__))
from common import *
from matplotlib.lines import Line2D

s = json.load(open(sys.argv[1])); out = sys.argv[2]; N = sys.argv[3] if len(sys.argv) > 3 else "10"
TH = ["5-20-50", "5-20-50-100", "20-50-100-200", "100-200-400-800"]
setup()
fig, axs = plt.subplots(2, 2, figsize=(FULL_W, 3.6), sharex=True, sharey=True)
for ci, att in enumerate(("full", "drip2")):
    for ri, d in enumerate(("d4", "d14")):
        ax = axs[ri, ci]
        fx = [x for x in s["results"] if "fixed" in x["params"]]
        ax.plot([x["by_N"][N]["vault_bytes_mean"] / 1e12 for x in fx], [x["by_N"][N]["attacks"][att][d]["mean"] for x in fx],
                color=SYSTEM["B0"], ls="-", marker="o", ms=4, lw=1.0)
        for x in fx:
            ax.annotate(x["config"].replace("fixed ", ""), (x["by_N"][N]["vault_bytes_mean"] / 1e12, x["by_N"][N]["attacks"][att][d]["mean"]),
                        textcoords="offset points", xytext=(4, -9), fontsize=5.5, color=INK2)
        for bi, base in enumerate((60, 1440)):
            for ti, tn in enumerate(TH):
                x = [y for y in s["results"] if y["params"].get("base") == base and y["params"].get("H") == 7 * 1440 and y["params"].get("thr_name") == tn][0]
                b = x["by_N"][N]
                ax.plot(b["vault_bytes_mean"] / 1e12, b["attacks"][att][d]["mean"], ls="none", marker=MARKERS[ti + 1], ms=5,
                        color=SLOTS[bi], markeredgecolor="white", markeredgewidth=0.6)
        ax.set_xscale("log"); ax.set_ylim(-0.03, 1.05)
        ax.text(0.0, 1.03, f"({'abcd'[ri * 2 + ci]}) {'full encryption' if att == 'full' else 'drip, 2 % per day'}, detected after {d[1:]} d",
                transform=ax.transAxes, va="bottom", fontsize=7, color=INK)
        if ri == 1: ax.set_xlabel("Fleet vault, both copies (TB)")
        if ci == 0: ax.set_ylabel("Share of attacked bytes held")
h = [Line2D([], [], color=SYSTEM["B0"], marker="o", ms=4, label="Fixed window")]
h += [Line2D([], [], color=SLOTS[i], marker="s", ls="none", ms=5, label=f"Dynamic, base {b}") for i, b in enumerate(("1 h", "1 d"))]
h += [Line2D([], [], color=INK2, marker=MARKERS[i + 1], ls="none", ms=5, label=f"thresholds {t} %") for i, t in enumerate(TH)]
fig.legend(handles=h, loc="upper center", bbox_to_anchor=(0.5, 0.0), ncol=4, handlelength=2.0)
fig.tight_layout()
fig.savefig(out); print("wrote", out)
