#!/usr/bin/env python3
"""Per-pool fixed windows sized from the per-volume costs (S7; Vlad's decision 2, option (a)).

Each Alibaba volume is one pool (E = 60, symmetric windows, both copies). MODE is S5's: warm (live = blocks
written since the trace start, retained = ret) or upper (live = device capacity, retained = uniq). Every volume's vault is
averaged over one common steady period, [start + E + 14 d, end) = days 22-31, so that T = 1 d, 7 d and 14 d are
compared on the same days (the same period S5 uses for capacity). Sums equal S5's fixed-window fleet vaults.
Policy: every pool gets T = 14 d, except pools whose own cost at 14 d, (3 live + vault) / live, exceeds X; those
get T_short (1 d or 7 d). Usage: s7_perpool.py SIMDIR OUT.json [warm|upper]"""
import json, os, sys
import numpy as np
sys.path.insert(0, os.path.dirname(__file__))
import blkpost as bp

simdir, out = sys.argv[1:3]
mode = sys.argv[3] if len(sys.argv) > 3 else "warm"
assert mode in ("warm", "upper")
idx = np.atleast_1d(np.genfromtxt(os.path.join(simdir, "blksim.tsv"), delimiter="\t", names=True, dtype=None, encoding=None))
vols = [int(v) for v in idx["vol"]]
cap = {int(r["vol"]): int(r["capacity"]) for r in idx}
M = int(np.fromfile(os.path.join(simdir, f"v{vols[0]}.sim"), dtype="<u4", count=2)[1])
st, p, Ts = bp.WARM_MIN, bp.PER.index(60), (1440, 10080, 20160)
lo = st + 60 + max(Ts)
L, V = [], {T: [] for T in Ts}
for v in vols:
    phase, ret, uniq, newb, rec, chg, runs = bp.load_vol(os.path.join(simdir, f"v{v}.sim"), M)
    if mode == "upper":
        L.append(float(cap[v] if cap[v] else int(newb.sum()) * bp.BLK)); r = uniq[p].astype(np.int64)
    else:
        L.append((np.cumsum(newb.astype(np.int64)) * bp.BLK)[lo:].mean()); r = ret[p].astype(np.int64)
    for T in Ts:
        V[T].append((2 * bp.hold_series(r, bp.rv_until(p, phase, T, M), M, st) * bp.BLK)[lo:].mean())
L = np.array(L); V = {T: np.array(x) for T, x in V.items()}; Lt = L.sum()
cost14 = np.where(L > 0, (3 * L + V[20160]) / np.maximum(L, 1), np.inf)
res = {"mode": mode, "period_min": [int(lo), int(M)], "live_TB": Lt / 1e12,
       "fixed": {f"{T // 1440}d": {"vault_TB": V[T].sum() / 1e12, "cost": 3 + V[T].sum() / Lt} for T in Ts},
       "perpool": []}
for X in (5, 7, 10, 15):
    s = cost14 > X
    for Ts_ in (1440, 10080):
        vt = np.where(s, V[Ts_], V[20160]).sum()
        res["perpool"].append({"X": X, "T_short_d": Ts_ // 1440, "pools_short": int(s.sum()), "share_live_short": L[s].sum() / Lt,
                               "share_fixed14_vault_in_short": V[20160][s].sum() / V[20160].sum(),
                               "vault_TB": vt / 1e12, "cost": 3 + vt / Lt})
json.dump(res, open(out, "w"), indent=1)
print(json.dumps(res, indent=1))
