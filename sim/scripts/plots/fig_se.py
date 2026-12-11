#!/usr/bin/env python3
"""Figure S-E: three dynamic-window rules against fixed windows, Alibaba, pools of N volumes, detection delay d.
Top row: catch rate against fleet vault (capacity). Bottom row: catch rate against the share of pools extended
without an attack (false extensions). Columns: full encryption, intermittent encryption, drip 2 %/day, image deletion.
Rule (a) thresholds (H_d = 7 d only), (b) relative to the pool's history, (b') by kind. Colors: base window.
Usage: fig_se.py S5_JSON OUTPDF [N] [d: 4|14]"""
import json, os, sys
sys.path.insert(0, os.path.dirname(__file__))
from common import *
from matplotlib.lines import Line2D

s = json.load(open(sys.argv[1])); out = sys.argv[2]
N = sys.argv[3] if len(sys.argv) > 3 else "10"; d = "d" + (sys.argv[4] if len(sys.argv) > 4 else "14")
ATT = [("full", "full encryption"), ("intermittent", "intermittent, 10 %"), ("drip2", "drip, 2 % per day"), ("imagedelete", "image deletion")]
RULE = {"abs": ("^", "(a) thresholds"), "rel": ("o", "(b) relative to history"), "kind": ("D", "(b′) by kind")}
setup()
fig, axs = plt.subplots(2, 4, figsize=(FULL_W, 3.5), sharey=True)
res = [x for x in s["results"] if not (x["params"].get("rule") == "abs" and x["params"]["H"] != 7 * 1440)]
fx = [x for x in res if "fixed" in x["params"]]
for ci, (att, lab) in enumerate(ATT):
    top, bot = axs[0, ci], axs[1, ci]
    cy = [x["by_N"][N]["attacks"][att][d]["mean"] for x in fx]
    top.plot([x["by_N"][N]["vault_bytes_mean"] / 1e12 for x in fx], cy, color=SYSTEM["B0"], marker="o", ms=3.5, lw=1.0, zorder=1)
    for x in fx:
        top.annotate(x["config"].replace("fixed ", ""), (x["by_N"][N]["vault_bytes_mean"] / 1e12, x["by_N"][N]["attacks"][att][d]["mean"]),
                     textcoords="offset points", xytext=(3, -8), fontsize=5, color=INK2)
    bot.plot([0] * len(fx), cy, ls="none", color=SYSTEM["B0"], marker="o", ms=3.5)
    for x in res:
        r = x["params"].get("rule")
        if r is None: continue
        b = x["by_N"][N]; y = b["attacks"][att][d]["mean"]; c = SLOTS[0] if x["params"]["base"] == 60 else SLOTS[1]
        kw = dict(ls="none", marker=RULE[r][0], ms=3.8, color=c, markeredgecolor="white", markeredgewidth=0.4, alpha=0.9)
        top.plot(b["vault_bytes_mean"] / 1e12, y, **kw); bot.plot(b["share_pools_extended"], y, **kw)
    top.set_xscale("log"); top.set_ylim(-0.03, 1.05); bot.set_xlim(-0.04, 1.04)
    top.text(0.0, 1.03, f"({'abcd'[ci]}) {lab}", transform=top.transAxes, va="bottom", fontsize=6.5, color=INK)
    top.set_xlabel("Fleet vault (TB)"); bot.set_xlabel("Pools extended, no attack")
axs[0, 0].set_ylabel("Share held at detection"); axs[1, 0].set_ylabel("Share held at detection")
h = [Line2D([], [], color=SYSTEM["B0"], marker="o", ms=3.5, label="fixed window")]
h += [Line2D([], [], color=INK2, marker=m, ls="none", ms=4, label=l) for m, l in RULE.values()]
h += [Line2D([], [], color=SLOTS[i], marker="s", ls="none", ms=4, label=f"base {b}") for i, b in enumerate(("1 h", "1 d"))]
fig.tight_layout(h_pad=1.2)
fig.legend(handles=h, loc="upper center", bbox_to_anchor=(0.5, 0.0), ncol=6, handlelength=1.8)
fig.savefig(out); print("wrote", out)
