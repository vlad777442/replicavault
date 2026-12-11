#!/usr/bin/env python3
"""S5: deletion-driven dynamic windows (MODEL.md section 10) on a block trace (blksim output, warm mode).

For each configuration (fixed window, or dynamic: base, horizon H_d, thresholds, cap) and pool size N:
  - capacity: fleet vault (both copies) averaged over [start + 14 d, M), no attack;
  - false extensions: in pools with no attack, the share of pools ever extended and level increases per pool per 30 d;
  - catch rate of injected attacks at detection delay d (4 d, 14 d), from `trials` random attacks per attack kind.
Usage: s5_dynamic.py SIMDIR OUT.json [--trials N] [--seed S] [--jobs J]
"""
import argparse, json, os, sys, time
from multiprocessing import Pool
import numpy as np
sys.path.insert(0, os.path.dirname(__file__))
import blkpost as bp

DAY = 1440
E = 60
POOLS = [1, 10, 50]
DETECT = [4 * DAY, 14 * DAY]
THRESH = {"5-20-50": [0.05, 0.20, 0.50], "5-20-50-100": [0.05, 0.20, 0.50, 1.0],
          "20-50-100-200": [0.20, 0.50, 1.0, 2.0], "100-200-400-800": [1.0, 2.0, 4.0, 8.0]}
CAP_MAX = 14 * DAY
ATTACKS = [("full", 1.0, None), ("intermittent", 0.10, None), ("drip0.5", None, 0.005), ("drip2", None, 0.02), ("drip10", None, 0.10)]


def configs():
    c = [{"name": f"fixed {T // 60} h" if T < DAY else f"fixed {T // DAY} d", "fixed": T} for T in (60, DAY, 8 * DAY, 14 * DAY)]
    for base in (60, DAY):
        for H in (7 * DAY, 30 * DAY):
            for tn, th in THRESH.items():
                cap = min(base * 2 ** len(th), CAP_MAX)
                c.append({"name": f"dyn base {'1 h' if base == 60 else '1 d'}, H {H // DAY} d, thr {tn} %", "base": base, "H": H,
                          "thr": th, "thr_name": tn, "cap": cap})
    return c


def window_series(destroyed, live, cfg, start, M):
    """W(t) per minute (int64), from the pool's destroyed bytes per minute and live bytes per minute."""
    if "fixed" in cfg:
        return np.full(M, cfg["fixed"], np.int64), 0
    d = destroyed.copy(); d[:start] = 0
    cs = np.cumsum(d)
    H = cfg["H"]
    win = cs - np.concatenate([np.zeros(H), cs[:-H]]) if H < M else cs
    S = np.divide(win, live, out=np.zeros(M), where=live > 0)
    k = np.zeros(M, np.int64)
    for th in cfg["thr"]:
        k += (S >= th)
    k = np.maximum.accumulate(k)
    W = np.minimum(cfg["base"] * (2 ** k), cfg["cap"])
    return W, int(np.count_nonzero(np.diff(k)) + (k[0] > 0))


def expiry(e, W):
    """x(e) = min{u >= e : u >= e + W(u)}, W non-decreasing step series over [0, M), constant after M."""
    M = W.size
    ch = np.flatnonzero(np.diff(W)) + 1
    starts = np.concatenate([[0], ch]); ends = np.concatenate([ch, [np.iinfo(np.int64).max // 4]])
    x = np.full(e.shape, -1, np.int64)
    for lo, hi in zip(starts, ends):
        cand = np.maximum(lo, e + W[lo])
        ok = (x < 0) & (cand < hi)
        x[ok] = cand[ok]
    return x


G = {}


def init(ret_bytes, live, epoch_end, pools_by_N, start, M, trials, seed):
    G.update(ret=ret_bytes, live=live, ee=epoch_end, pools=pools_by_N, start=start, M=M, trials=trials, seed=seed)


def run_config(ci):
    cfg = configs()[ci]
    ret, live, ee, start, M = G["ret"], G["live"], G["ee"], G["start"], G["M"]
    meas = slice(min(start + 14 * DAY, M - 1), M)
    out = {"config": cfg["name"], "params": {k: v for k, v in cfg.items() if k != "name"}, "by_N": {}}
    for N, pools in G["pools"].items():
        vault = 0.0; ext_pools = 0; ext_events = 0
        pool_state = []
        for vs in pools:
            dst = ret[vs].sum(axis=0); lv = live[vs].sum(axis=0)
            W, ev = window_series(dst, lv, cfg, start, M)
            x = expiry(ee, W)
            vault += 2 * bp.hold_series(dst, x, M, start)[meas].mean()
            ext_pools += ev > 0; ext_events += ev
            pool_state.append((dst, lv))
        months = (M - start) / (30 * DAY)
        r = {"vault_bytes_mean": vault, "pools": len(pools), "share_pools_extended": ext_pools / len(pools),
             "extensions_per_pool_per_30d": ext_events / len(pools) / months, "attacks": {}}
        rng = np.random.default_rng(G["seed"] * 1009 + N)
        for an, frac, rate in ATTACKS:
            res = {d: [] for d in DETECT}
            for t in range(G["trials"]):
                pi = int(rng.integers(len(pools))); vs = pools[pi]
                tau = int(rng.integers(start, M - 14 * DAY))
                cand = [v for v in vs if live[v, tau] > 0]
                if not cand:
                    continue
                v = cand[int(rng.integers(len(cand)))]
                dst, lv = pool_state[pi]
                for d in DETECT:
                    a = np.zeros(M)
                    if frac is not None:
                        a[tau] = frac * live[v, tau]
                    else:
                        a[tau:tau + d] = rate * live[v, tau] / DAY
                    W, _ = window_series(dst + a, lv, cfg, start, M)
                    s = np.flatnonzero(a)
                    held = expiry(ee[s], W) > tau + d
                    res[d].append(float(a[s][held].sum() / a[s].sum()))
            r["attacks"][an] = {f"d{d // DAY}": {"mean": float(np.mean(v)) if v else None,
                                                 "share_fully_caught": float(np.mean(np.array(v) >= 0.999)) if v else None,
                                                 "n": len(v)} for d, v in res.items()}
        out["by_N"][str(N)] = r
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("simdir"); ap.add_argument("out")
    ap.add_argument("--trials", type=int, default=400); ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--jobs", type=int, default=20)
    ap.add_argument("--mode", choices=["warm", "upper"], default="warm",
                    help="warm: live = blocks written since the trace start, retained = ret; upper: live = device capacity, retained = uniq (blkpost's modes)")
    a = ap.parse_args()
    t0 = time.time()
    idx = np.atleast_1d(np.genfromtxt(os.path.join(a.simdir, "blksim.tsv"), delimiter="\t", names=True, dtype=None, encoding=None))
    vols = [int(v) for v in idx["vol"]]
    M = int(np.fromfile(os.path.join(a.simdir, f"v{vols[0]}.sim"), dtype="<u4", count=2)[1])
    p = bp.PER.index(E)
    cap = {int(r["vol"]): int(r["capacity"]) for r in idx}
    ret = np.zeros((len(vols), M)); live = np.zeros((len(vols), M))
    for i, v in enumerate(vols):
        phase, r, uniq, newb, *_ = bp.load_vol(os.path.join(a.simdir, f"v{v}.sim"), M)
        if a.mode == "upper":
            ret[i] = uniq[p].astype(np.float64) * bp.BLK
            live[i] = cap[v] if cap[v] else int(newb.sum()) * bp.BLK
        else:
            ret[i] = r[p].astype(np.float64) * bp.BLK
            live[i] = np.cumsum(newb.astype(np.int64)) * bp.BLK
    ee = bp.rv_until(p, phase, 0, M).astype(np.int64)  # epoch end per minute
    start = bp.WARM_MIN
    rng = np.random.default_rng(a.seed)
    perm = rng.permutation(len(vols))
    pools = {N: [perm[i:i + N] for i in range(0, len(vols), N)] for N in POOLS}
    print(f"loaded {len(vols)} volumes, M = {M}, {time.time() - t0:.0f} s", file=sys.stderr)
    cs = configs()
    with Pool(a.jobs, initializer=init, initargs=(ret, live, ee, pools, start, M, a.trials, a.seed)) as pl:
        res = pl.map(run_config, range(len(cs)))
    json.dump({"trace": os.path.basename(os.path.normpath(a.simdir)), "M": M, "start": start, "E": E, "seed": a.seed,
               "trials": a.trials, "mode": a.mode, "pool_sizes": POOLS, "detect_min": DETECT, "results": res,
               "volumes": len(vols)}, open(a.out, "w"), indent=1)
    print(f"wrote {a.out}, {time.time() - t0:.0f} s", file=sys.stderr)


if __name__ == "__main__":
    main()
