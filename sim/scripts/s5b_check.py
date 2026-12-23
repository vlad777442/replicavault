#!/usr/bin/env python3
"""S5b's checks 1 and 3 (results/s5b/EXPECTATIONS.md) on the real data. Usage: s5b_check.py SHAREDIR SIMDIR"""
import os, sys
from multiprocessing import Pool
import numpy as np
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import blkpost as bp, s5b


def one(v):
    x = s5b.load(v); phase, ret, uniq, newb, *_ = bp.load_vol(f"{SIM}/v{v}.sim", x.M); p = bp.PER.index(60); bad = []
    for q, r in enumerate((ret, uniq)):
        h = np.add.reduceat(r[p].astype(np.int64), np.arange(0, x.M, 60))
        bad.append(phase[p] == s5b.G["ph60"] and not (h == x.S[60][q][0]).all())
        w = x.S[10][q][0].astype(np.int64)
        for f, n in ((1, 8), (9, 100)):
            bad.append(not (x.S[10][q][f:f + n].sum(0, dtype=np.int64) == 2 * w).all())
    bad.append(int(newb.sum()) != int(x.fin[0]) or 2 * x.fin[0] != x.fin[1:9].sum() or 2 * x.fin[0] != x.fin[9:].sum())
    return v, any(bad), int(ret[p].sum())


if __name__ == "__main__":
    SIM = sys.argv[2]; vols = s5b.setup(sys.argv[1], SIM)
    with Pool(30) as p: r = p.map(one, vols, chunksize=8)
    b = [v for v, x, _ in r if x]
    print(f"{len(vols)} volumes, {len(b)} differ {b[:10]}; 60-min retained blocks {sum(x for *_, x in r)}"); sys.exit(bool(b) or vols != sorted(s5b.G["cap"]))
