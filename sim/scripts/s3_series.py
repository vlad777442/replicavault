#!/usr/bin/env python3
"""Time series for figures S-A and S-B, from blksim output (same definitions as blkpost.py, imported).

Writes OUT/<trace>-<mode>-series.npz with, per minute:
  live                     fleet live bytes (one copy)
  rv_E<E>_T<T>_<sym|asym>  fleet ReplicaVault vault bytes (both copies), for E in EPOCHS, T in WINDOWS
  b1_I<I>_T<T>             fleet B1 clone bytes (x 3), H = T + I
  and the same three kinds for one representative volume (prefix vol_), named in 'rep_vol'.
The representative volume: the one at the 90th percentile of write bytes among volumes with writes
(busy, not extreme). Usage: s3_series.py SIMDIR TRACE MODE OUTDIR
"""
import os, sys
import numpy as np
sys.path.insert(0, os.path.dirname(__file__))
import blkpost as bp

simdir, trace, mode, outdir = sys.argv[1:5]
idx = np.atleast_1d(np.genfromtxt(os.path.join(simdir, "blksim.tsv"), delimiter="\t", names=True, dtype=None, encoding=None))
vols = [int(v) for v in idx["vol"]]
wb = {int(r["vol"]): int(r["write_blocks"]) for r in idx}
cap = {int(r["vol"]): int(r["capacity"]) for r in idx}
M = int(np.fromfile(os.path.join(simdir, f"v{vols[0]}.sim"), dtype="<u4", count=2)[1])
start = bp.WARM_MIN if mode == "warm" else 0
order = sorted([v for v in vols if wb[v] > 0], key=lambda v: wb[v])
rep = order[int(0.9 * (len(order) - 1))]
pidx = {P: bp.PER.index(P) for P in bp.PER}
out = {}
acc = {}
live = np.zeros(M, np.int64)
rep_live = None
for v in vols:
    phase, ret, uniq, newb, rec, chg, runs = bp.load_vol(os.path.join(simdir, f"v{v}.sim"), M)
    if mode == "upper":
        lv = np.full(M, cap[v] if cap[v] else int(newb.sum()) * bp.BLK, np.int64)
        r_all = uniq
    else:
        lv = np.cumsum(newb.astype(np.int64)) * bp.BLK
        r_all = ret
    live += lv
    if v == rep:
        rep_live = lv
    for E in bp.EPOCHS:
        p = pidx[E]; r = r_all[p].astype(np.int64)
        for T in bp.WINDOWS:
            for asym in (False, True):
                T2 = T // 4 if asym else T
                key = f"rv_E{E}_T{T}_{'asym' if asym else 'sym'}"
                s = (bp.hold_series(r, bp.rv_until(p, phase, T, M), M, start) +
                     bp.hold_series(r, bp.rv_until(p, phase, T2, M), M, start)) * bp.BLK
                acc[key] = acc.get(key, 0) + s
                if v == rep:
                    out["vol_" + key] = s
    for I in bp.INTERVALS:
        p = pidx[I]; r = r_all[p].astype(np.int64)
        for T in bp.WINDOWS:
            key = f"b1_I{I}_T{T}"
            s = bp.hold_series(r, bp.b1_until(p, phase, T + I, M), M, start) * bp.BLK * bp.R
            acc[key] = acc.get(key, 0) + s
            if v == rep:
                out["vol_" + key] = s
out.update(acc)
out["live"] = live; out["vol_live"] = rep_live
out["rep_vol"] = np.array([rep]); out["start"] = np.array([start]); out["M"] = np.array([M])
os.makedirs(outdir, exist_ok=True)
np.savez_compressed(os.path.join(outdir, f"{trace}-{mode}-series.npz"), **out)
print(f"wrote {trace}-{mode}-series.npz, representative volume {rep}", file=sys.stderr)
