"""Shared figure settings for sim/figures (two-column paper; colorblind-safe; no titles; units on axes).

Categorical colors: the dataviz skill's reference palette, light mode, slots in fixed order
(blue, orange, aqua, yellow, magenta, green, violet, red). Every series also gets a distinct line style
or marker, so identity never rests on color alone (print, CVD).
"""
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

SLOTS = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"]
STYLES = ["-", "--", "-.", ":", (0, (5, 1, 1, 1)), (0, (3, 1)), (0, (1, 1)), (0, (8, 2))]
MARKERS = ["o", "s", "^", "D", "v", "P", "X", "*"]
INK, INK2, GRID = "#222222", "#666666", "#dddddd"
COL_W, FULL_W = 3.33, 7.0  # inches: one column, full width

# System colors, fixed across every figure (color follows the entity).
SYSTEM = {"RV": SLOTS[0], "RV-asym": SLOTS[6], "B1": SLOTS[1], "B3": SLOTS[2], "B3-ideal": SLOTS[3], "B0": "#999999"}


def setup():
    plt.rcParams.update({
        "font.size": 7, "axes.labelsize": 7, "xtick.labelsize": 6.5, "ytick.labelsize": 6.5, "legend.fontsize": 6.5,
        "axes.edgecolor": INK2, "axes.labelcolor": INK, "xtick.color": INK2, "ytick.color": INK2,
        "axes.spines.top": False, "axes.spines.right": False, "axes.grid": True, "grid.color": GRID,
        "grid.linewidth": 0.5, "lines.linewidth": 1.4, "pdf.fonttype": 42, "ps.fonttype": 42,
        "legend.frameon": False, "figure.dpi": 150, "savefig.bbox": "tight", "savefig.pad_inches": 0.02,
    })


TIME_TICKS_MIN = [1 / 60, 1, 60, 1440, 7 * 1440]
TIME_LABELS = ["1 s", "1 min", "1 h", "1 d", "7 d"]
