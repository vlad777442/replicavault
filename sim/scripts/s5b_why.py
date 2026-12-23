#!/usr/bin/env python3
"""S5b, after the fact: false extensions by the size of the share an OSD judges. Usage: s5b_why.py SHAREDIR SIMDIR OUT.json"""
import json, os, sys
from multiprocessing import Pool
import numpy as np
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import s5b

EDGES = [0, 16, 64, 256, 1024, 4096, 1 << 40]           # MiB of the image's live data on the OSD


def one(v):
    x = s5b.load(v); out = []
    for mode in ("warm", "upper"):
        ob = x.objects(mode)
        for view in ("8", "100"):
            f, n = s5b.VIEWS[view]; S = x.S[10][int(mode == "upper")][f:f + n].astype(np.int64)
            live = x.live_hours(mode, ob, x.pairs(ob, view), view); thr, low, el = s5b.thresholds(S, live); t = s5b.first_trigger(S, thr)
            med = s5b.medians(S)
            for o in np.flatnonzero(live[:, -1] > 0):
                h = t[o] // 60 - 1 if t[o] < s5b.INF else -1
                out.append((mode, view, live[o, h] / 256, h >= 0, h >= 0 and med[o, h] <= s5b.FLOOR * low[o, h], S[o, h] / 256 if h >= 0 else 0.0))
    return out


if __name__ == "__main__":
    vols = s5b.setup(sys.argv[1], sys.argv[2])
    with Pool(8) as p: R = [r for x in p.imap_unordered(one, vols, chunksize=8) for r in x]
    res = {}
    for m in ("warm", "upper"):
        for w in ("8", "100"):
            q = np.array([r[2:] for r in R if r[0] == m and r[1] == w], float); b = np.digitize(q[:, 0], EDGES) - 1; e = q[:, 1] > 0
            res[f"{m}/{w}"] = {"median_share_MiB": float(np.median(q[:, 0])), "by_floor": float(q[e, 2].mean()), "median_burst_MiB": float(np.median(q[e, 3])),
                               "bins": [{"from_MiB": EDGES[i], "shares": int((b == i).sum()), "extended": float(e[b == i].mean()) if (b == i).any() else None} for i in range(len(EDGES) - 1)]}
            print(m, w, json.dumps(res[f"{m}/{w}"]))
    json.dump(res, open(sys.argv[3], "w"), indent=1)
