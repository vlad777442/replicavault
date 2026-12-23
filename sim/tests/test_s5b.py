#!/usr/bin/env python3
"""S5b against brute force, on random synthetic volumes: the tool (counts, placement), the rule, the vault,
drips, and the cap, the last two as a literal transcription of the build's per-group code (ceph-patch/dyn/0003, 0004)."""
import os, statistics, subprocess, sys, tempfile
import numpy as np
sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE + "/../scripts")
import s5b as s

TOOL = sys.argv[1] if len(sys.argv) > 1 else "/data/fast/bin/sharesim"
rng = np.random.default_rng(7)
D = 12; M = D * 1440


def trace(d, v, objs, n):
    t = np.sort(rng.integers(0, M * 60, n)); b = rng.integers(0, objs * 1024, n)
    hot = rng.random(n) < .5; b[hot] = rng.integers(0, 3000, hot.sum())
    r = np.zeros(n, [("t", "<u4"), ("b", "<u4"), ("n", "<u4")]); r["t"], r["b"], r["n"] = t, b, rng.integers(1, 300, n)
    r.tofile(f"{d}/v{v}.bin"); return r


def pymix(x):
    m = 2**64 - 1; x = (x + 0x9e3779b97f4a7c15) & m; x = ((x ^ x >> 30) * 0xbf58476d1ce4e5b9) & m; x = ((x ^ x >> 27) * 0x94d049bb133111eb) & m
    return x ^ x >> 31


def tool():
    with tempfile.TemporaryDirectory() as d:
        os.mkdir(d + "/in"); os.mkdir(d + "/out"); tr = {v: trace(d + "/in", v, o, 1500) for v, o in ((3, 5), (77, 60))}
        subprocess.run([TOOL, "-i", d + "/in", "-o", d + "/out", "-m", str(M), "-s", "1", "-pl", "8,128", "-pl", "100,4096"], check=True)
        par = open(d + "/out/params.txt").read().split(); ph = int(par[5])
        act = {n: np.fromfile(f"{d}/out/acting-{n}.bin", np.uint8).reshape(-1, 3) for n in ("8", "100")}
        for a, k in ((act["8"], 8), (act["100"], 100)):
            assert all(len({x // 2 for x in g}) == 3 and max(g) < k for g in a.tolist())
        fw_all = []
        for v, r in tr.items():
            x = s.Vol(d + "/out", v, 0, 1, act)
            S = {10: np.zeros((2, 109, x.nh)), 60: np.zeros((2, 1, x.nh))}; A = {10: np.zeros((2, 109, x.n10)), 60: np.zeros((2, 1, x.n60))}; L = {e: A[e].copy() for e in A}
            fw, seen, fin = {}, set(), np.zeros(109)
            for t, b0, n in r.tolist():
                m = t // 60
                for b in range(b0, b0 + n):
                    o = b // 1024; g = pymix(1 ^ pymix(v << 32 | o))
                    hold = [0] + [1 + q for q in act["8"][g % 128][:2]] + [9 + q for q in act["100"][g % 4096][:2]]
                    for E, p in ((10, 0), (60, ph)):
                        k = (m + p) // E
                        if (E, k, b) in seen: continue
                        seen.add((E, k, b)); end = k * E - p + E
                        for q in ((0, 1) if b in fw and fw[b] < end - E else (1,)):
                            for h in hold if E == 10 else [0]:
                                S[E][q, h, m // 60] += 1; A[E][q, h, k] += 1; L[E][q, h, k] += end - m
                    if b not in fw:
                        fw[b] = m
                        for h in hold: fin[h] += 1
            for E in (10, 60):
                assert (S[E] == x.S[E]).all() and (A[E] == x.A[E]).all() and (L[E] == x.L[E]).all()
            assert (fin == x.fin).all()
            ob = x.objects("warm"); fwb = np.array(list(fw)); fwm = np.array(list(fw.values()))
            for view, (f, n) in s.VIEWS.items():
                live = x.live_hours("warm", ob, x.pairs(ob, view), view)
                assert (live.sum(0) == [(fwm < h * 60).sum() * (2 if n > 1 else 1) for h in range(x.nh)]).all()
                last = np.zeros(n)                    # the reader's placement against the tool's, at the end of the trace
                p = x.pairs(ob, view); by = x.live_blocks("warm", ob, x.nh + 1)
                for q in range(2 if n > 1 else 1): last += np.bincount(p[:, q], by, n)
                assert (last == x.fin[f:f + n]).all()
            assert (x.live_blocks("warm", ob, 100) == [((fwb // 1024 == o) & (fwm < 6000)).sum() for o in ob.tolist()]).all()
    print("tool, placement, live bytes: PASS")


def rule_naive(S, live, hours):
    """per holder: list of hours whose bucket meets the rule, following GroupCounters::evaluate"""
    out = []
    ct = [i * 72 * 60 / 7 for i in range(1000) if i * 72 * 60 / 7 < hours * 60]
    for a, l in zip(S.tolist(), live.tolist()):
        c = [(t, l[int(t // 60)]) for t in ct]
        seen = min([int(t // 60) for t, n in c if n] + [h for h in range(hours) if a[h]] + [10**9])
        f = []
        for b in range(hours):
            now = (b + 1) * 60
            L = [n for t, n in c if n and now - 4320 <= t <= now]
            if a[b] and b >= seen + 72 and L and a[b] >= 30 * max(statistics.median(a[b - 72:b]), .001 * min(L)): f.append(b)
        out.append(f)
    return out


def groups(n, hours, dens):
    live = np.cumsum(rng.integers(0, 4000, (n, hours)) * (rng.random((n, hours)) < .1), 1); live[: n // 5, : hours // 3] = 0
    S = rng.integers(0, 60, (n, hours)) * (rng.random((n, hours)) < dens); S += (rng.random((n, hours)) < .01) * rng.integers(0, 6000, (n, hours))
    S[live == 0] = 0
    return S, live


def rule():
    for dens in (.2, .6, 1):
        S, live = groups(40, 288, dens); thr, low, el = s.thresholds(S, live); want = rule_naive(S, live, 288)
        for i in range(40): assert np.flatnonzero((S[i] > 0) & (S[i] >= thr[i])).tolist() == want[i]
        t0 = s.first_trigger(S, thr)
        for i in range(40):
            w = [(b + 1) * 60 for b in want[i] if (b + 1) * 60 > s.START]; assert t0[i] == (w[0] if w else s.INF)
    print("rule, eligibility, census floor: PASS")


def vaults():
    M2 = 30 * 1440
    for E, ph in ((10, 0), (60, 23)):
        amt = rng.integers(0, 9, (3, M2)) * (rng.random((3, M2)) < .05)
        k = (np.arange(M2) + ph) // E if E == 60 else np.arange(M2) // E
        n = k[-1] + 1; end = k * E - (ph if E == 60 else 0) + E
        A = np.array([np.bincount(k, a, n) for a in amt]); L = np.array([np.bincount(k, a * (end - np.arange(M2)), n) for a in amt])
        for trig in (np.array([s.INF, 15 * 1440 + 60, 23 * 1440]), np.zeros(3, int)):
            occ = 0.0; lo = s.START + s.INC
            for i in range(3):
                for m in np.flatnonzero(amt[i]):
                    if m < s.START: continue
                    x = end[m] + (s.INC if end[m] + 60 >= trig[i] else 60)
                    occ += amt[i, m] * max(0, min(x, M2) - max(m, lo))
            got = s.vault(A, L, E, ph, trig, M2); assert abs(got - occ / (M2 - lo)) < 2e-3 * occ / (M2 - lo), (got, occ / (M2 - lo))
    print("vault: PASS")


def drips():
    for _ in range(60):
        n = 8; hours = 480; S, live = groups(n, hours, float(rng.choice([.3, .8, 1]))); live = np.maximum(live // int(rng.choice([1, 40])), 1); no = int(rng.integers(1, 80))
        pr = np.array([rng.choice(n, 2, replace=False) for _ in range(no)]); by = rng.integers(1, 1025, no)
        tau = int(rng.integers(s.START, s.START + 2000)); rate = float(rng.choice([.02, .1, .3])); d = int(rng.choice([1440, 4 * 1440]))
        thr, low, el = s.thresholds(S, live); t0 = s.first_trigger(S, thr)
        got, bb = s.drip_run(S, live, low, el, t0, pr, by, tau, rate, d, 10, 0, n)
        X = S.astype(float).copy(); cum = 0; at = []
        for o in range(no):
            if cum >= rate * d / 1440 * by.sum(): break
            m = min(int(tau + (cum + by[o] / 2) / (rate * by.sum()) * 1440), tau + d - 1); at.append(m); cum += by[o]
            for q in pr[o]: X[q, m // 60] += by[o]
        r = rule_naive_low(X, low, el)
        want = []
        for o, m in enumerate(at):
            ok = False
            for q in pr[o]:
                f = [(b + 1) * 60 for b in r[q] if (b + 1) * 60 > s.START and b <= (tau + d) // 60]
                ok |= bool(f) and f[0] <= min(m // 10 * 10 + 70, tau + d)
            want.append(ok)
        # natural triggers before tau are judged on S, which equals X there
        assert got.tolist() == want, (got, want)
    print("drips: PASS")


def rule_naive_low(X, low, el):
    return [[b for b in range(el[i], X.shape[1]) if X[i, b] > 0 and X[i, b] >= 30 * max(statistics.median(X[i, b - 72:b].tolist()), .001 * low[i, b])] for i in range(len(X))]


def caps():
    """Triggers::evaluate, transcribed per OSD with explicit intervals and bucket sums, against the vectorised Caps"""
    V, O, n = 25, 6, 400
    for back in (72, 2):
        for capv in (None, 300., 3000., 20000.):
            inc = rng.integers(0, 20, (n, V, O)) * (rng.random((n, V, O)) < .3); start = 80 * 60          # one step per minute, from hour 80
            hist = rng.integers(0, 30, (V, O, 80)).astype(float); meets = rng.random((n, V, O)) < .004
            c = s.Caps(V, O, None if capv is None else np.full(O, capv), back)
            B = np.concatenate([hist, np.zeros((V, O, n // 60 + 2))], 2); rows = []
            for i in range(n):
                h = 80 + i // 60; B[:, :, h] += inc[i]
                c.step(start + i + 1, inc[i].astype(float), meets[i], lambda: B[:, :, h - back + 1:h + 1].sum(2))
            for o in range(O):
                b = {(v, h): hist[v, o, h] for v in range(V) for h in range(80)}; trig = {}      # v -> [from hour, to minute or None, capped]
                def granted():
                    t = 0
                    for v, (f, to, cp) in trig.items():
                        if f is None: continue
                        for (w, h), x in b.items():
                            if w == v and h >= f and (to is None or h * 60 < to): t += x
                    return t
                for i in range(n):
                    now = start + i + 1; h = 80 + i // 60
                    for v in range(V): b[v, h] = b.get((v, h), 0) + inc[i, v, o]
                    def enforce():
                        if capv is not None and granted() >= capv:
                            for t in trig.values():
                                if t[0] is not None and t[1] is None: t[1], t[2] = now, True
                    if i % 7 == 0 or meets[i, :, o].any() or capv: enforce()
                    over = any(t[2] for t in trig.values())
                    for v in range(V):
                        if meets[i, v, o] and v not in trig: trig[v] = [None, None, True] if over else [h - back + 1, None, False]
                    enforce()
                for v in range(V):
                    if v not in trig: assert c.t[v, o] == s.INF; continue
                    f, to, _ = trig[v]; assert c.c[v, o] == (-1 if f is None else s.INF if to is None else to), (c.c[v, o], trig[v])
                assert abs(granted() - c.g[o]) < 1e-6, (granted(), c.g[o])
    print("cap and grants: PASS")


def minimum():
    """§13.9: the minimum size, plain and with half of a small share, against the definition"""
    try:
        for half in (False, True):
            for F in (40, 700, 5000):
                S, live = groups(40, 288, .6); s.G.update(min=0, half=False); t0, low, el = s.thresholds(S, live); s.G.update(min=F, half=half); t1, _, _ = s.thresholds(S, live)
                for i in range(40):
                    for h in range(288):
                        a, l = S[i, h], low[i, h]
                        want = a > 0 and a >= t0[i, h] and (a >= F or (half and 2 * a >= l)); assert (a > 0 and a >= t1[i, h]) == want, (a, l, F, half)
    finally:
        s.G.update(min=0, half=False)
    print("minimum size: PASS")


for f in (rule, minimum, vaults, drips, tool, caps):
    f()
