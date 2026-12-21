#!/usr/bin/env python3
"""pick_slice.py SLICESCAN.tsv: the S6 slice, by a rule fixed before any candidate was seen.

A seeded draw among the 3 h windows (slicescan.cc) that meet every line of RULE."""
import random, sys
import numpy as np

d = np.genfromtxt(sys.argv[1], names=True, dtype=float)
G = 4096 / 2**30
RULE = [
    ("overwrite share >= 0.95", d["existed"] / d["blocks"] >= .95),
    ("peak second <= 500 writes", d["max1"] <= 500),
    ("peak 10 s <= 300 writes/s", d["max10"] <= 3000),
    ("peak second <= 64 MiB", d["mb1"] <= 64),
    ("pre-fill <= 8 GiB", d["uniq"] * G <= 8),
    ("retained >= 2 GiB per copy", d["ret"] * G >= 2),
    (">= 100 records per epoch", d["rec"] >= 1800),
    ("20-70 % rewritten within the epoch", abs(1 - d["ret"] / d["blocks"] - .45) <= .25),
    ("each block retained >= 2 times", d["ret"] / d["uniq"] >= 2),
]
ok = np.ones(len(d), bool)
print("%-38s %8d windows" % ("all", len(d)))
for n, m in RULE:
    ok &= m
    print("%-38s %8d left" % (n, ok.sum()))
c = d[ok]
c = c[np.lexsort((c["win_start_s"], c["vol"]))]
print("volumes:", len(set(c["vol"])))
vol = random.Random("s6").choice(sorted(set(c["vol"])))       # a volume first: busy ones have more windows
w = random.Random("s6-window").choice(list(c[c["vol"] == vol]))
print("picked: volume %d, start %d s (day %d, %02d:00)" % (vol, w["win_start_s"], w["win_start_s"] // 86400 + 1, w["win_start_s"] % 86400 // 3600))
print("  writes %d (%.1f/s; peak second %d, peak 10 s %.0f/s, %.0f MiB/s), written %.2f GiB, distinct %.2f GiB in %d objects" % (
    w["writes"], w["writes"] / 10800, w["max1"], w["max10"] / 10, w["mb1"], w["blocks"] * G, w["uniq"] * G, w["objects"]))
print("  overwrite share %.3f, rewritten within the epoch %.3f, retained %.2f GiB and %d records per copy" % (
    w["existed"] / w["blocks"], 1 - w["ret"] / w["blocks"], w["ret"] * G, w["rec"]))
