#!/usr/bin/env python3
"""Per-volume S3 table: for each volume, mean live bytes and ReplicaVault vault bytes (both copies, symmetric,
E = 60) at T = 1 d and 7 d, over the measured period (warm: from day 8), plus the volume's cost ratio and its share
of the fleet vault. Same definitions as blkpost.py (imported). Usage: s3_pervol.py SIMDIR TRACE MODE OUT.tsv"""
import os, sys
import numpy as np
sys.path.insert(0, os.path.dirname(__file__))
import blkpost as bp

simdir, trace, mode, out = sys.argv[1:5]
idx = np.atleast_1d(np.genfromtxt(os.path.join(simdir, "blksim.tsv"), delimiter="\t", names=True, dtype=None, encoding=None))
cap = {int(r["vol"]): int(r["capacity"]) for r in idx}
wb = {int(r["vol"]): int(r["write_blocks"]) for r in idx}
vols = [int(v) for v in idx["vol"]]
M = int(np.fromfile(os.path.join(simdir, f"v{vols[0]}.sim"), dtype="<u4", count=2)[1])
st = bp.WARM_MIN if mode == "warm" else 0
p = bp.PER.index(60); rows = []
for v in vols:
    phase, ret, uniq, newb, rec, chg, runs = bp.load_vol(os.path.join(simdir, f"v{v}.sim"), M)
    lv = np.full(M, cap[v] or int(newb.sum()) * bp.BLK, np.int64) if mode == "upper" else np.cumsum(newb.astype(np.int64)) * bp.BLK
    r = (uniq if mode == "upper" else ret)[p].astype(np.int64)
    vt = {T: 2 * bp.hold_series(r, bp.rv_until(p, phase, T, M), M, st)[st:].mean() * bp.BLK for T in (1440, 10080)}
    rows.append((v, lv[st:].mean(), wb[v] * bp.BLK / (M / 1440), vt[1440], vt[10080]))
rows.sort(key=lambda x: -x[4])
tot = {T: sum(x[3 + i] for x in rows) for i, T in enumerate((1440, 10080))}
with open(out, "w") as f:
    f.write("rank\tvol\tlive_GB\twritten_GB_per_day\tvault_GB_T1d\tvault_GB_T7d\tcost_T1d\tcost_T7d\tshare_T1d\tshare_T7d\tcum_share_T7d\n")
    c = 0
    for i, (v, lv, w, a, b) in enumerate(rows):
        c += b / tot[10080]
        cr = lambda x: (3 * lv + x) / lv if lv > 0 else float("nan")
        f.write(f"{i+1}\t{v}\t{lv/1e9:.1f}\t{w/1e9:.1f}\t{a/1e9:.1f}\t{b/1e9:.1f}\t{cr(a):.2f}\t{cr(b):.2f}\t{a/tot[1440]:.4f}\t{b/tot[10080]:.4f}\t{c:.4f}\n")
print("wrote", out, file=sys.stderr)
