#!/usr/bin/env python3
"""Young-object rule on Alibaba (v2 candidate). The trace has no deletes or discards (TRACES.md 2.2), and an
overwrite of a block that was a hole at the epoch start already retains nothing (MODEL 1.1), so the fleet's cost
and overwrite recovery point are unchanged by construction. The rule matters only for S5's injected image deletion:
objects created within the attack's epoch are not retained. Upper bound on the lost share, per volume: the bytes of
blocks first written since the epoch start, at the attack minute, over live bytes (an object created in the epoch
holds only such blocks). Averaged over attack minutes in S5's range [day 8, M - 14 d), warm mode.
Usage: young_alibaba.py SIMDIR OUT.json"""
import json, os, sys
import numpy as np
sys.path.insert(0, os.path.dirname(__file__))
import blkpost as bp
simdir, out = sys.argv[1:3]
idx = np.atleast_1d(np.genfromtxt(os.path.join(simdir, "blksim.tsv"), delimiter="\t", names=True, dtype=None, encoding=None))
vols = [int(v) for v in idx["vol"]]
M = int(np.fromfile(os.path.join(simdir, f"v{vols[0]}.sim"), dtype="<u4", count=2)[1])
st = bp.WARM_MIN; hi = M - 14 * 1440; res = {}
for E in (60, 360, 1440):
    p = bp.PER.index(E); per_vol = []
    for v in vols:
        phase, ret, uniq, newb, *_ = bp.load_vol(os.path.join(simdir, f"v{v}.sim"), M)
        nb = newb.astype(np.int64); live = np.cumsum(nb) * bp.BLK
        ph = int(phase[p])
        m = np.arange(M); kb = (m + ph) // E
        c = np.cumsum(nb); first = np.searchsorted(kb, kb)  # first minute of each minute's epoch
        since = (c - np.where(first > 0, c[first - 1], 0)) * bp.BLK
        sl = slice(st, hi); ok = live[sl] > 0
        if ok.any():
            per_vol.append(float(np.mean(since[sl][ok] / live[sl][ok])))
    a = np.array(per_vol)
    res[f"E{E}"] = {"volumes": int(a.size), "mean": float(a.mean()), "median": float(np.median(a)), "p95": float(np.percentile(a, 95)), "max": float(a.max())}
json.dump(res, open(out, "w"), indent=1); print(json.dumps(res, indent=1))
