#!/usr/bin/env python3
"""S5: dynamic windows (MODEL.md section 10) on a block trace (blksim output). Three rules (section 10.8):
  abs  - thresholds on the destroyed fraction over H_d, each crossing doubles the windows (section 10.2);
  rel  - destruction in the last w hours >= k x the pool's trailing median (over L), windows jump to the cap;
  kind - the delete signal (fraction over 7 d >= theta) jumps to the cap; optionally rule rel on the overwrite signal.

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
# (name, fraction at tau, rate per day over [tau, tau + d), kind)
ATTACKS = [("full", 1.0, None, "ow"), ("intermittent", 0.10, None, "ow"), ("drip0.5", None, 0.005, "ow"),
           ("drip2", None, 0.02, "ow"), ("drip10", None, 0.10, "ow"), ("imagedelete", 1.0, None, "del")]
REL_FLOOR = 0.001  # baseline floor: 0.1 % of the pool's live bytes per w


def configs():
    c = [{"name": f"fixed {T // 60} h" if T < DAY else f"fixed {T // DAY} d", "fixed": T} for T in (60, DAY, 8 * DAY, 14 * DAY)]
    for base in (60, DAY):
        for H in (7 * DAY, 30 * DAY):
            for tn, th in THRESH.items():
                cap = min(base * 2 ** len(th), CAP_MAX)
                c.append({"name": f"dyn base {'1 h' if base == 60 else '1 d'}, H {H // DAY} d, thr {tn} %", "rule": "abs", "base": base, "H": H,
                          "thr": th, "thr_name": tn, "cap": cap})
    bn = lambda b: "1 h" if b == 60 else "1 d"
    for base in (60, DAY):
        for k in (3, 10, 30):
            for w in (1, 6):
                for L in (3, 7):
                    c.append({"name": f"rel base {bn(base)}, k {k}, w {w} h, L {L} d", "rule": "rel", "base": base, "cap": CAP_MAX,
                              "k": k, "w": w, "L": L * 24})
    for base in (60, DAY):
        for th in (0.01, 0.05, 0.20):
            for ow in (False, True):
                c.append({"name": f"kind base {bn(base)}, delete {th:.0%}" + (", ow rel k 10" if ow else ", ow off"), "rule": "kind",
                          "base": base, "cap": CAP_MAX, "del_thr": th, "ow_rel": ow, "k": 10, "w": 6, "L": 7 * 24})
    return c


def rel_trigger(destroyed, live, k, w, L, start, M):
    """First minute at which rule (b) triggers, or None. Hourly: R_w(h) >= k * max(median of R_w over [h-L, h-w], floor)."""
    nh = (M + 59) // 60
    Dh = np.add.reduceat(destroyed, np.arange(0, M, 60))
    cs = np.concatenate([[0.0], np.cumsum(Dh)])
    h = np.arange(nh)
    Rw = cs[h + 1] - cs[np.maximum(h + 1 - w, 0)]
    if nh <= L:
        return None
    win = np.lib.stride_tricks.sliding_window_view(Rw, L - w + 1)  # window j covers hours [j, j + L - w]
    B = np.full(nh, np.inf)
    B[L:] = np.median(win[:nh - L], axis=1)
    lh = live[np.minimum(h * 60 + 59, M - 1)]
    trig = (Rw > 0) & (Rw >= k * np.maximum(B, REL_FLOOR * lh)) & ((h + 1) * 60 > start)
    t = np.flatnonzero(trig)
    return int(max((t[0] + 1) * 60, start)) if t.size else None


def jump_series(tmin, base, cap, M):
    W = np.full(M, base, np.int64)
    if tmin is not None and tmin < M:
        W[tmin:] = cap
    return W


def window_series(destroyed, live, cfg, start, M, deleted=None):
    """W(t) per minute (int64), from the pool's destroyed bytes per minute (all kinds), live bytes per minute and,
    for rule kind, deleted bytes per minute. Returns (W, number of extensions)."""
    if "fixed" in cfg:
        return np.full(M, cfg["fixed"], np.int64), 0
    rule = cfg.get("rule", "abs")
    if rule == "rel":
        t = rel_trigger(destroyed, live, cfg["k"], cfg["w"], cfg["L"], start, M)
        return jump_series(t, cfg["base"], cfg["cap"], M), int(t is not None and t < M)
    if rule == "kind":
        dl = np.zeros(M) if deleted is None else deleted.copy()
        dl[:start] = 0
        cs = np.cumsum(dl); H = 7 * DAY
        win = cs - np.concatenate([np.zeros(H), cs[:-H]]) if H < M else cs
        S = np.divide(win, live, out=np.zeros(M), where=live > 0)
        f = np.flatnonzero(S >= cfg["del_thr"])
        t = int(f[0]) if f.size else None
        if cfg["ow_rel"]:
            ow = destroyed - (0 if deleted is None else deleted)
            t2 = rel_trigger(ow, live, cfg["k"], cfg["w"], cfg["L"], start, M)
            t = t2 if t is None else (t if t2 is None else min(t, t2))
        return jump_series(t, cfg["base"], cfg["cap"], M), int(t is not None and t < M)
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
            pool_state.append((dst, lv))  # the trace has no deletes: the normal delete signal is zero
        months = (M - start) / (30 * DAY)
        r = {"vault_bytes_mean": vault, "pools": len(pools), "share_pools_extended": ext_pools / len(pools),
             "extensions_per_pool_per_30d": ext_events / len(pools) / months, "attacks": {}}
        rng = np.random.default_rng(G["seed"] * 1009 + N)
        for an, frac, rate, kind in ATTACKS:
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
                    W, _ = window_series(dst + a, lv, cfg, start, M, deleted=a if kind == "del" else None)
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
