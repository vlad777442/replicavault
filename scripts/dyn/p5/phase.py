#!/usr/bin/env python3
"""Does the slowest operation of a second depend on where in the 600 s epoch the second lies?
  phase.py DIR...   the write runs without a release, by the time since the epoch began"""
import collections, json, lzma, os, statistics as st, sys


def legs(d):
    f = d + "/run.json"
    r = json.load(open(f) if os.path.exists(f) else lzma.open(f + ".xz"))
    for i, x in enumerate(r["legs"]):
        n = "%s/%s-%d-%s_lat.1.log" % (d, x["state"], i, x["workload"])
        sec = {}
        for l in open(n) if os.path.exists(n) else lzma.open(n + ".xz", "rt"):
            f = l.split(",")
            k = int(f[0]) // 1000
            sec[k] = max(sec.get(k, 0), int(f[1]) / 1e6)
        m = min(sec)
        yield i, x, {(x["begin"] + k - m) : v for k, v in sec.items()}


for d in sys.argv[1:]:
    print(d)
    B = collections.defaultdict(lambda: collections.defaultdict(list))
    for i, x, sec in legs(d):
        if x["state"] == "release":
            continue
        for t, v in sec.items():
            B[x["workload"], x["state"]][int(t % 600) // 100].append(v)
    for k in sorted(B):
        print("  %-28s" % " ".join(k), "median per 100 s of the epoch:", [round(st.median(B[k][j]), 1) if len(B[k][j]) > 20 else None for j in range(6)], "seconds", [len(B[k][j]) for j in range(6)])
