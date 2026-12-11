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
print("PASS" if ok else "FAIL")
