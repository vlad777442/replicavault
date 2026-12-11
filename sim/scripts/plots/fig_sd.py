#!/usr/bin/env python3
"""Figure S-D: CDFs over deletes in the IBM study traces (S4, decision 8).
(a) predicted time to first miss (labelled as a model: a periodic reader with the key's mean inter-GET gap);
(b) age at deletion, since the key's last PUT/COPY.
Traces with fewer than 50 values in a panel are left out of it (counts in the legend).
Usage: fig_sd.py SIMDIR OUTPDF"""
import os, sys
import numpy as np
sys.path.insert(0, os.path.dirname(__file__))
from common import *

TRACES = ["058", "045", "052", "083", "094", "002"]  # 075 has no sized delete
simdir, out = sys.argv[1], sys.argv[2]
setup()
fig, axs = plt.subplots(1, 2, figsize=(FULL_W, 2.5), sharey=True)
for ai, (ax, col, xlabel) in enumerate(zip(axs, (6, 2), ("Predicted time from delete to first miss (model)", "Age at deletion, since the last PUT"))):
    for i, t in enumerate(TRACES):
        d = np.fromfile(os.path.join(simdir, f"{t}.deletes.f64")).reshape(-1, 7)
        x = d[:, col]; x = np.sort(x[x >= 0])
        if x.size < 50:
            continue
        x = np.maximum(x, 1 / 600)  # floor at 0.1 s for the log axis
        y = np.arange(1, x.size + 1) / x.size
        if x.size > 4000:  # thin for the PDF, keeping the shape
            k = np.unique(np.linspace(0, x.size - 1, 4000).astype(int)); x, y = x[k], y[k]
        ax.plot(x, y, color=SLOTS[i], ls=STYLES[i], label=f"{t} (n = {int(np.sum(d[:, col] >= 0)):,})")
    for v in (60, 1440, 7 * 1440):
        ax.axvline(v, color=INK2, lw=0.5, ls=(0, (1, 2)))
    ax.set_xscale("log"); ax.set_xlim(1 / 600, 30 * 1440)
    ax.set_xticks(TIME_TICKS_MIN); ax.set_xticklabels(TIME_LABELS)
    ax.set_xlabel(xlabel); ax.set_ylim(0, 1)
    ax.legend(loc="upper center", bbox_to_anchor=(0.5, -0.28), ncol=2, handlelength=2.6, columnspacing=1.0)
    ax.text(0.02, 0.96, "(a)" if ai == 0 else "(b)", transform=ax.transAxes, va="top", fontsize=7, color=INK)
axs[0].set_ylabel("Share of deletes")
fig.savefig(out)
print("wrote", out)
