"""Shared figure style for figures/eval (CLAUDE.md Phase 2 step 6).

Two-column paper sizes, no titles (captions go in the paper), units on every axis.
Colors: the 8-slot categorical palette validated with the dataviz validator (light,
white surface): lightness, chroma, CVD (worst adjacent dE 11.8) and normal-vision checks
pass; four slots are below 3:1 contrast, so every system also has a hatch, figures carry
a legend, and each figure writes a CSV table next to the PDF.
Each system keeps its slot in every figure (color follows the entity, never its rank).
"""
import random

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

COL1, COL2 = 3.33, 7.0          # inches: one column, full width
PALETTE = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"]
SYSTEMS = [   # (key used in result files, label, slot, hatch); fixed order
    ("vanilla", "vanilla", 0, ""),
    ("vanilla-nodefer", "vanilla, no deferred", 1, "//"),
    ("rv-noow", "RV, no overwrite ret.", 2, "\\\\"),
    ("rv-full", "RV", 3, "xx"),
    ("b1-15m", "B1 15 min", 4, ".."),
    ("b1-1h", "B1 1 h", 5, "oo"),
    ("b3-15m", "B3 15 min", 6, "--"),
    ("b3-1h", "B3 1 h", 7, "++"),
]
BY_KEY = {k: (lab, PALETTE[s], h) for k, lab, s, h in SYSTEMS}


def setup():
    plt.rcParams.update({
        "font.size": 7, "axes.labelsize": 7, "xtick.labelsize": 6, "ytick.labelsize": 6,
        "legend.fontsize": 6, "pdf.fonttype": 42, "ps.fonttype": 42,
        "axes.spines.top": False, "axes.spines.right": False,
        "axes.edgecolor": "#888888", "axes.linewidth": 0.6, "grid.color": "#dddddd",
        "grid.linewidth": 0.5, "axes.grid": True, "axes.grid.axis": "y", "axes.axisbelow": True,
        "hatch.linewidth": 0.5, "hatch.color": "#ffffff", "lines.linewidth": 1.0,
    })


def median(xs):
    s = sorted(xs)
    n = len(s)
    return (s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2) if n else float("nan")


def bootstrap_ci(xs, n=10000, alpha=0.05, seed=1):
    """95 % percentile bootstrap CI of the median (EVAL_CRITERIA: 10,000 resamples)."""
    if len(xs) < 2:
        return (xs[0], xs[0]) if xs else (float("nan"), float("nan"))
    rng = random.Random(seed)
    meds = sorted(median([rng.choice(xs) for _ in xs]) for _ in range(n))
    return meds[int(n * alpha / 2)], meds[int(n * (1 - alpha / 2)) - 1]
