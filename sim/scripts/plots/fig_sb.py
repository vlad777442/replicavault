#!/usr/bin/env python3
"""Figure S-B: ReplicaVault vault bytes (both copies) over the trace, symmetric (T1 = T2) against asymmetric
(T2 = T1/4) windows, epoch E = 60 min, T1 = 1 d and 7 d. (a) the Alibaba fleet, in TB; (b) one representative
volume (90th percentile of write bytes), in GB. Live bytes (one copy) are drawn for scale.
Usage: fig_sb.py SERIES_NPZ OUTPDF"""
import os, sys
import numpy as np
sys.path.insert(0, os.path.dirname(__file__))
from common import *

z = np.load(sys.argv[1]); out = sys.argv[2]
st = int(z["start"][0]); M = int(z["M"][0]); rep = int(z["rep_vol"][0])
d = np.arange(M) / 1440.0
sl = slice(st, M, 10)  # every 10 minutes
setup()
fig, axs = plt.subplots(1, 2, figsize=(FULL_W, 2.3))
series = [("1 d", 1440, "sym", 0), ("1 d, T2 = T1/4", 1440, "asym", 6), ("7 d", 10080, "sym", 1), ("7 d, T2 = T1/4", 10080, "asym", 5)]
for ai, (ax, pre, scale, unit) in enumerate(zip(axs, ("", "vol_"), (1e12, 1e9), ("TB", "GB"))):
    for i, (lab, T, kind, slot) in enumerate(series):
        ax.plot(d[sl], z[f"{pre}rv_E60_T{T}_{kind}"][sl] / scale, color=SLOTS[slot], ls=STYLES[i], lw=1.2, label=f"Vault, T1 = {lab}")
    ax.plot(d[sl], z[pre + "live"][sl] / scale, color=INK2, lw=0.9, ls=(0, (1, 1)), label="Live data, one copy")
    ax.set_xlabel("Day of trace"); ax.set_ylabel(f"Bytes ({unit})"); ax.set_ylim(bottom=0); ax.set_xlim(st / 1440, M / 1440)
    ax.text(0.0, 1.03, "(a) fleet, 1,000 volumes" if ai == 0 else f"(b) volume {rep}", transform=ax.transAxes, va="bottom", fontsize=7, color=INK)
h, l = axs[0].get_legend_handles_labels()
fig.legend(h, l, loc="upper center", bbox_to_anchor=(0.5, 0.0), ncol=5, handlelength=2.6, columnspacing=1.0)
fig.savefig(out); print("wrote", out)
