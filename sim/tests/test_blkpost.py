#!/usr/bin/env python3
"""End-to-end check of blksim + blkpost on a synthetic 20-day fleet.

Checks: (1) expected direction 1 holds exactly by construction (B1 at I=E, H=T+E is 1.5 x RV symmetric);
(2) a brute-force recomputation of the RV vault series (E=60, T=1 d) equals blkpost's mean and peak;
(3) overwrite recovery points are uniform on [0, P); (4) the steady asymmetric/symmetric ratio matches
(T + T/4 + E) / (2T + E) within 2 %.  Usage: test_blkpost.py BLKSIM BLKPOST_PY
"""
import json, os, random, subprocess, sys, tempfile
import numpy as np

blksim, blkpost = sys.argv[1], sys.argv[2]
M = 20 * 1440
fails = 0
with tempfile.TemporaryDirectory() as d:
    for s in ("in", "out", "post"):
        os.makedirs(os.path.join(d, s))
    rng = random.Random(3)
    for v in range(6):
        w, t, span = [], 0, rng.choice([4096, 20000, 200000])
        while t < M * 60:
            t += rng.choice([1, 5, 30, 120, 600])
            w.append((t, rng.randrange(span), rng.choice([1, 2, 8, 64, 256])))
        np.array(w, dtype="<u4").tofile(os.path.join(d, "in", f"v{v}.bin"))
    subprocess.run([blksim, "-i", f"{d}/in", "-o", f"{d}/out", "-m", str(M), "-j", "6", "-s", "5"], check=True)
    subprocess.run([sys.executable, blkpost, f"{d}/out", "syn", f"{d}/post", "--incidents", "20000"], check=True,
                   stderr=subprocess.DEVNULL)
    for mode in ("lower", "warm", "upper"):
        r = json.load(open(f"{d}/post/syn-{mode}.json"))
        rv = {(x["E"], x["T1"], x["T2"]): x for x in r["rv"]}
        for x in r["b1"]:
            key = (x["I"], x["T"], x["T"])
            if x["H_rule"] == "T+I" and key in rv and rv[key]["history_bytes"]["mean"] > 0:
                q = x["history_bytes"]["mean"] / rv[key]["history_bytes"]["mean"]
                if abs(q - 1.5) > 1e-9:
                    fails += 1; print(f"FAIL dir1 {mode} {key}: {q}")
        for P in (5, 60, 1440):
            s = r["incidents"][f"P{P}"]["rp_overwrite_min"]
            if not (0.45 * P < s["median"] < 0.55 * P and s["max"] <= P):
                fails += 1; print(f"FAIL rp {mode} P={P}: {s}")
        for E in (1, 10, 60):
            T = 1440
            a, b = rv[(E, T, T // 4)]["history_bytes"]["steady_mean"], rv[(E, T, T)]["history_bytes"]["steady_mean"]
            want = (T + T / 4 + E) / (2 * T + E)
            if abs(a / b / want - 1) > 0.02:
                fails += 1; print(f"FAIL asym {mode} E={E}: {a / b} vs {want}")
    r = json.load(open(f"{d}/post/syn-lower.json"))
    rv = {(x["E"], x["T1"], x["T2"]): x for x in r["rv"]}
    p, E, T = 5, 60, 1440
    tot = np.zeros(M)
    for v in range(6):
        a = np.fromfile(f"{d}/out/v{v}.sim", dtype="<u4"); o = 12; ph = a[o:o + 8].astype(int); o += 8
        ret = a[o:o + 8 * M].reshape(8, M)[p].astype(int)
        for m in np.nonzero(ret)[0]:
            k = (m + ph[p]) // E
            tot[m:min(M, (k + 1) * E - ph[p] + T)] += 2 * ret[m]
    tot *= 4096
    h = rv[(60, 1440, 1440)]["history_bytes"]
    if abs(tot.mean() - h["mean"]) > 1e-6 * tot.mean() or int(tot.max()) != h["peak"]:
        fails += 1; print(f"FAIL brute force: {tot.mean()} {tot.max()} vs {h}")
print("PASS" if not fails else f"{fails} FAILURES")
sys.exit(1 if fails else 0)
