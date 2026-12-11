#!/usr/bin/env python3
"""S5 checks: expiry() and window_series() against brute force on random inputs. PASS/FAIL."""
import os, sys
import numpy as np
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
import s5_dynamic as s5

rng = np.random.default_rng(7); ok = True
for trial in range(200):
    M = int(rng.integers(50, 400))
    W = np.maximum.accumulate(rng.integers(1, 60, M)) * int(rng.integers(1, 4))
    e = rng.integers(0, M, 64)
    x = s5.expiry(e, W)
    for ei, xi in zip(e, x):
        u = ei
        while u < M and u < ei + W[u]:
            u += 1
        if u >= M:
            u = max(u, ei + W[-1])
        ok &= (u == xi)
    # window_series
    start = int(rng.integers(0, M // 2)); H = int(rng.integers(1, M))
    dst = rng.random(M) * rng.integers(0, 3, M); live = rng.random(M) * 10 + (rng.random(M) > 0.1)
    cfg = {"base": 5, "H": H, "thr": [0.1, 0.5, 2.0], "cap": 30}
    W2, ev = s5.window_series(dst, live, cfg, start, M)
    kmax = 0; Wb = np.zeros(M, np.int64); evb = 0
    for t in range(M):
        s = sum(dst[u] for u in range(max(start, t - H + 1), t + 1)) if t >= start else 0.0
        S = s / live[t] if live[t] > 0 else 0.0
        k = sum(S >= th for th in cfg["thr"])
        if k > kmax:
            evb += 1; kmax = k
        Wb[t] = min(5 * 2 ** kmax, 30)
    ok &= bool(np.array_equal(W2, Wb)) and ev == evb
# rule rel: brute force on minute data aggregated by hour
for trial in range(150):
    nh = int(rng.integers(30, 120)); M = nh * 60 - int(rng.integers(0, 59))
    dst = (rng.random(M) < 0.05) * rng.random(M) * 50
    if rng.random() < 0.5:
        a = int(rng.integers(0, M)); dst[a:a + 120] += 500
    live = np.full(M, 1000.0)
    k = int(rng.choice([2, 3, 10])); w = int(rng.integers(1, 5)); L = int(rng.integers(w + 2, 25)); start = int(rng.integers(0, M // 2))
    t = s5.rel_trigger(dst, live, k, w, L, start, M)
    nhh = (M + 59) // 60
    Dh = [dst[60 * h:60 * h + 60].sum() for h in range(nhh)]
    Rw = [sum(Dh[max(0, h - w + 1):h + 1]) for h in range(nhh)]
    tb = None
    for h in range(L, nhh):
        B = np.median(Rw[h - L:h - w + 1])
        lh = live[min(h * 60 + 59, M - 1)]
        if Rw[h] > 0 and Rw[h] >= k * max(B, s5.REL_FLOOR * lh) and (h + 1) * 60 > start:
            tb = max((h + 1) * 60, start); break
    ok &= (t == tb)
# rule kind: delete signal only
for trial in range(100):
    M = 3 * 1440; live = np.full(M, 1e6); dl = np.zeros(M); start = 100
    if rng.random() < 0.7:
        a = int(rng.integers(0, M)); dl[a] = rng.random() * 1e5
    cfg = {"rule": "kind", "base": 60, "cap": 1440, "del_thr": 0.05, "ow_rel": False}
    W, ev = s5.window_series(np.zeros(M), live, cfg, start, M, deleted=dl)
    hit = np.flatnonzero((np.arange(M) >= start) & (dl >= 0.05 * 1e6))
    exp = np.full(M, 60); 
    if hit.size: exp[hit[0]:] = 1440
    ok &= bool(np.array_equal(W, exp)) and ev == int(hit.size > 0)
print("PASS" if ok else "FAIL")
