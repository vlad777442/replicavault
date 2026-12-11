#!/usr/bin/env python3
"""Figure S-C: the epoch length's two costs, Alibaba fleet, symmetric windows, steady state.
(a) live vault records (millions; each is one object-epoch record carrying its run list), (b) vault bytes (TB, both copies),
against epoch length E, one line per window T. Usage: fig_sc.py RESULT_JSON OUTPDF"""
import json, os, sys
sys.path.insert(0, os.path.dirname(__file__))
from common import *

r = json.load(open(sys.argv[1])); out = sys.argv[2]
Es = r["params"]["epochs"]; Ts = [(60, "1 h"), (1440, "1 d"), (10080, "7 d"), (20160, "14 d")]
setup()
fig, axs = plt.subplots(1, 2, figsize=(FULL_W, 2.2))
for i, (T, lab) in enumerate(Ts):
    xs = [[y for y in r["rv"] if y["E"] == E and y["T1"] == T and y["T2"] == T][0] for E in Es]
    rec = [(x["records_live"]["steady_mean"] or x["records_live"]["mean"]) / 1e6 for x in xs]
    byt = [(x["history_bytes"].get("steady_mean") or x["history_bytes"]["mean"]) / 1e12 for x in xs]
    for ax, y in zip(axs, (rec, byt)):
        ax.plot(Es, y, color=SLOTS[i], ls=STYLES[i], marker=MARKERS[i], ms=3.5, lw=1.2, label=f"T = {lab}")
for ai, (ax, yl) in enumerate(zip(axs, ("Live vault records (millions)", "Vault bytes, both copies (TB)"))):
    ax.set_xscale("log"); ax.set_xticks([1, 5, 10, 30, 60, 360, 1440]); ax.set_xticklabels(["1", "5", "10", "30", "60", "360", "1440"])
    ax.set_xlabel("Epoch length E (min)"); ax.set_ylabel(yl); ax.set_ylim(bottom=0)
    ax.text(0.0, 1.03, "(a)" if ai == 0 else "(b)", transform=ax.transAxes, va="bottom", fontsize=7, color=INK)
axs[1].legend(loc="upper right", handlelength=2.6)
fig.savefig(out); print("wrote", out)
