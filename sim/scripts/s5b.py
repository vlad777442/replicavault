#!/usr/bin/env python3
"""S5b: rule (b) as the dynamic build runs it (MODEL.md §13), on sharesim's output.
Usage: s5b.py images SHAREDIR SIMDIR OUT.json [--jobs J] [--trials N] [--drips N]
       s5b.py pool   SHAREDIR SIMDIR OUT.json [--jobs J] [--taus N]
Minimum trigger size (MODEL.md §13.9): --min MIB [--half]; --views, --caps and --backs choose the runs"""
import argparse, json, os, sys, time
from multiprocessing import Pool
import numpy as np

BLK, BPO, HR, DAY = 4096, 1024, 60, 1440
K, FLOOR, LH, BASE, INC = 30, 0.001, 72, 60, 14 * DAY
START = 7 * DAY                                  # day 8
INF = 1 << 40
VIEWS = {"whole": (0, 1), "8": (1, 8), "100": (9, 100)}       # first holder, number of holders
ATT = {"full": 1.0, "intermittent": 0.1, "imagedelete": 1.0}
DRIP = {"drip0.5": 0.005, "drip2": 0.02, "drip10": 0.10}
G = {}


def mix(x):
    x = np.asarray(x, np.uint64)
    with np.errstate(over="ignore"):
        x = x + np.uint64(0x9e3779b97f4a7c15)
        x = (x ^ (x >> np.uint64(30))) * np.uint64(0xbf58476d1ce4e5b9)
        x = (x ^ (x >> np.uint64(27))) * np.uint64(0x94d049bb133111eb)
        return x ^ (x >> np.uint64(31))


class Vol:
    """one volume from a .shr file; objs/holders as sharesim places them"""
    def __init__(s, d, v, cap, seed, acting):
        s.v, s.cap = v, cap
        a = np.memmap(f"{d}/v{v}.shr", np.uint8, "r")
        h = np.frombuffer(a[:32], "<u4")
        assert h[0] == 0x31524853
        s.M, s.H, s.n10, s.n60, s.nh, s.nev = (int(x) for x in h[1:7])
        s.o = 32
        def take(dt, *shape):
            n = int(np.prod(shape)) * np.dtype(dt).itemsize
            r = np.frombuffer(a[s.o:s.o + n], dt).reshape(shape); s.o += n
            return r
        s.S = {10: take("<u4", 2, s.H, s.nh), 60: take("<u4", 2, 1, s.nh)}
        s.A = {10: take("<u4", 2, s.H, s.n10), 60: take("<u4", 2, 1, s.n60)}
        s.L = {10: take("<u8", 2, s.H, s.n10), 60: take("<u8", 2, 1, s.n60)}
        s.ev = take(np.dtype([("o", "<u4"), ("h", "<u2"), ("n", "<u2")]), s.nev)
        s.fin = take("<u8", s.H)
        s.seed, s.acting = seed, acting

    def objects(s, mode):
        """object ids, and for warm the events' index into them"""
        if mode == "upper":
            n = s.cap // (BPO * BLK)
            return np.arange(n, dtype=np.uint64) if n else np.unique(s.ev["o"]).astype(np.uint64)
        return np.unique(s.ev["o"]).astype(np.uint64)

    def pairs(s, ob, view):
        """holders of each object within the view: (n, 2), both 0 for 'whole'"""
        if view == "whole":
            return np.zeros((ob.size, 2), np.int64)
        act = s.acting[view]
        g = mix(np.uint64(s.seed) ^ mix((np.uint64(s.v) << np.uint64(32)) | ob)) % np.uint64(len(act))
        return act[g.astype(np.int64)][:, :2].astype(np.int64)

    def live_blocks(s, mode, ob, hour):
        """live blocks per object of ob at the start of `hour`"""
        if mode == "upper":
            return np.full(ob.size, BPO, np.int64)
        e = s.ev[s.ev["h"] < hour]
        return np.bincount(np.searchsorted(ob, e["o"]), weights=e["n"], minlength=ob.size).astype(np.int64)

    def live_hours(s, mode, ob, pr, view):
        """live blocks per holder at the START of each hour (holders, nh)"""
        n = VIEWS[view][1]
        if mode == "upper":
            t = np.bincount(pr[:, 0], minlength=n) + (np.bincount(pr[:, 1], minlength=n) if n > 1 else 0)
            return np.repeat((t * BPO)[:, None], s.nh, 1)
        i = np.searchsorted(ob, s.ev["o"])
        d = np.zeros((n, s.nh + 1))
        for r in range(2 if n > 1 else 1):
            d += np.bincount(pr[i, r] * (s.nh + 1) + s.ev["h"] + 1, weights=s.ev["n"], minlength=n * (s.nh + 1)).reshape(n, -1)
        return np.cumsum(d, 1)[:, :s.nh].astype(np.int64)


def medians(S):
    """median of the LH buckets before each hour; hours before LH: 0 (never used, no holder is eligible)"""
    B = np.zeros(S.shape)
    if S.shape[1] > LH:
        w = np.lib.stride_tricks.sliding_window_view(S, LH, axis=1)[:, :-1]
        B[:, LH:] = np.median(w, axis=2)
    return B


def floors(S, live):
    """(rule's live bytes per hour, first eligible hour) per holder. Census every L/7; the lowest of the last L that found data."""
    H, nh = S.shape
    ct = np.arange(0, nh * 60, LH * 60 / 7)                    # census times, minutes
    c = live[:, np.minimum((ct // 60).astype(int), nh - 1)].astype(float)
    c[c == 0] = np.inf
    low = np.empty((H, nh))
    for h in range(nh):                                         # judged at the end of hour h
        now = (h + 1) * 60
        a, b = np.searchsorted(ct, now - LH * 60), np.searchsorted(ct, now, "right")
        low[:, h] = c[:, a:b].min(1)
    fc = np.where(np.isfinite(c).any(1), ct[np.isfinite(c).argmax(1)] // 60, 10**6)
    fs = np.where((S > 0).any(1), (S > 0).argmax(1), 10**6)
    return low, np.minimum(fc, fs).astype(np.int64) + LH


def need(med, low):
    """destroyed blocks per hour that trigger: rule (b), and the minimum size if one is set (§13.9)"""
    t = K * np.maximum(med, FLOOR * low)                       # no census: inf, never triggers
    if G.get("min"):
        t = np.maximum(t, np.minimum(G["min"], low / 2) if G.get("half") else G["min"])
    return t


def thresholds(S, live):
    low, el = floors(S, live)
    t = need(medians(S), low)
    t[np.arange(S.shape[1])[None, :] < el[:, None]] = np.inf
    return t, low, el


def first_trigger(S, thr):
    """minute of the first trigger per holder after START, or INF"""
    h = np.arange(S.shape[1])
    c = (S > 0) & (S >= thr) & ((h + 1) * 60 > START)
    return np.where(c.any(1), (c.argmax(1) + 1) * 60, INF)


def epoch_end(m, E, ph):
    p = ph if E == 60 else 0
    return (m + p) // E * E - p + E


def vault(A, L, E, ph, trig, M):
    """mean blocks held over [START + 14 d, M) by all holders, given each one's trigger minute"""
    lo = START + 14 * DAY
    p = ph if E == 60 else 0
    end = np.arange(A.shape[1]) * E - p + E
    ok = end > START
    A, end = A[:, ok].astype(float), end[ok]
    beg = end - np.divide(L[:, ok].astype(float), A, out=np.zeros(A.shape), where=A > 0)      # mean first touch
    ex = np.where(end + BASE >= trig[:, None], end + INC, end + BASE)
    return float((A * np.clip(np.minimum(ex, M) - np.maximum(beg, lo), 0, None)).sum() / (M - lo))


def outcome(saved, by):
    """(caught, partial share of objects) from the per-object booleans"""
    f = saved.mean() if saved.size else 0.0
    return [float(f == 1.0), float(f), float(np.average(saved, weights=by)) if by.sum() else 0.0]


def drip_run(S, live, low, el, t0, pr, by, tau, rate, d, E, ph, n):
    """objects destroyed one after another at rate x live per day over [tau, tau + d); -> saved per attacked object"""
    cum = np.cumsum(by)
    att = cum - by < rate * d / DAY * cum[-1]                   # the object during which the drip ends is still attacked
    at = np.minimum(tau + (cum[att] - by[att] / 2) / (rate * cum[-1]) * DAY, tau + d - 1).astype(np.int64)
    p, b = pr[att], by[att]
    h0, h1 = tau // 60, min((tau + d) // 60, S.shape[1] - 1)
    X = S[:, h0 - LH:h1 + 1].astype(float).copy()
    for r in range(2 if n > 1 else 1):
        X += np.bincount(p[:, r] * X.shape[1] + at // 60 - h0 + LH, weights=b, minlength=X.size).reshape(X.shape)
    med = np.median(np.lib.stride_tricks.sliding_window_view(X, LH, axis=1)[:, :-1], axis=2)
    s, hh = X[:, LH:], np.arange(h0, h1 + 1)
    c = (s > 0) & (s >= need(med, low[:, h0:h1 + 1])) & (hh >= el[:, None])
    t = np.where(c.any(1), (h0 + c.argmax(1) + 1) * 60, INF)
    t = np.where(t0 <= h0 * 60, t0, t)
    e = epoch_end(at, E, ph)
    ok = lambda r: t[p[:, r]] <= np.minimum(e + BASE, tau + d)
    return ok(0) | ok(1), b


def load(v):
    return Vol(G["dir"], v, G["cap"][v], G["seed"], G["acting"])


def one_volume(v):
    x, out = load(v), {}
    M, ph = x.M, G["ph60"]
    for mode in ("warm", "upper"):
        q = 0 if mode == "warm" else 1
        ob = x.objects(mode)
        lh = {}
        for E, view in G["configs"]:
            f, n = VIEWS[view]
            sl = slice(0, 1) if E == 60 else slice(f, f + n)
            S = x.S[E][q][sl].astype(np.int64)
            pr = x.pairs(ob, view)
            live = x.live_hours(mode, ob, pr, view)
            if mode == "warm":                                  # same placement as the tool
                assert (live[:, -1] <= x.fin[f:f + n]).all() and x.fin[f:f + n].sum() == x.ev["n"].sum(dtype=np.int64) * (2 if n > 1 else 1)
            thr, low, el = thresholds(S, live)
            t0 = first_trigger(S, thr)
            has = live[:, -1] > 0
            never = np.full(n, INF); always = np.zeros(n, np.int64)
            c = 2 if n == 1 else 1                              # 'whole' stands for both copies
            endb = x.live_blocks(mode, ob, x.nh) > 0
            ext = (t0[pr[:, 0]] < INF) | (t0[pr[:, 1]] < INF)
            r = {"holders": has.sum(), "extended": (t0 < INF).sum(), "any": bool((t0 < INF).any()), "covers": bool(ext[endb].all() and endb.any()),
                 "ext_by_osd": (t0 < INF).astype(int).tolist(), "has_by_osd": has.astype(int).tolist(),
                 "vault": c * vault(x.A[E][q][sl], x.L[E][q][sl], E, ph, t0, M), "vault_base": c * vault(x.A[E][q][sl], x.L[E][q][sl], E, ph, never, M),
                 "vault_14d": c * vault(x.A[E][q][sl], x.L[E][q][sl], E, ph, always, M), "live": bool(has.any()),
                 "live_mean": float(live[0 if n == 1 else slice(None)][..., (START + 14 * DAY) // 60:].sum(0).mean() if n > 1 else live[0, (START + 14 * DAY) // 60:].mean() * 2) / 2}
            r = {k: (float(z) if isinstance(z, (np.integer, np.floating)) else z) for k, z in r.items()}
            r["attacks"] = {}
            for an, taus in G["trials"][v].items():
                rows = []
                for tau in taus:
                    h = tau // 60
                    by = x.live_blocks(mode, ob, h)
                    k = by > 0
                    if not k.any():
                        continue
                    p, b = pr[k], by[k]
                    if an in ATT:
                        a = ATT[an] * (np.bincount(p[:, 0], b, n) + (np.bincount(p[:, 1], b, n) if n > 1 else 0))
                        e = int(epoch_end(tau, E, ph))
                        t = np.where((a > 0) & (S[:, h] + a >= thr[:, h]), (h + 1) * 60, INF)
                        t = np.minimum(t, t0)
                        sv = (t[p] <= e + BASE).any(1)
                        pre = bool((t0[p] <= h * 60).any(1).all())
                        rows.append([0] + outcome(sv, b) + [pre])
                    else:
                        for d in (4 * DAY, 14 * DAY):
                            sv, bb = drip_run(S, live, low, el, t0, p, b, tau, DRIP[an], d, E, ph, n)
                            pre = bool((t0[p] <= h * 60).any(1).all())
                            rows.append([d // DAY] + outcome(sv, bb) + [pre])
                r["attacks"][an] = rows
            out[f"{mode}/{E}/{view}"] = r
    return v, out


def images(a, vols):
    rng = np.random.default_rng(1009)
    tr = {v: {k: [] for k in (*ATT, *DRIP)} for v in vols}
    for k in tr[vols[0]]:
        for _ in range(a.trials if k in ATT else a.drips):
            tr[vols[int(rng.integers(len(vols)))]][k].append(int(rng.integers(START, G["M"] - 14 * DAY)))
    G["trials"] = tr
    G["configs"] = [c for c in ((60, "whole"), (10, "whole"), (10, "8"), (10, "100")) if c[1] in a.views]
    with Pool(a.jobs) as p:
        res = dict(p.imap_unordered(one_volume, vols, chunksize=2))
    out = {}
    days = (G["M"] - START) / (30 * DAY)
    for c in res[vols[0]]:
        rs = [res[v][c] for v in vols]
        n = VIEWS[c.split("/")[2]][1]
        L = [r for r in rs if r["live"]]
        eo, ho = np.sum([r["ext_by_osd"] for r in rs], 0), np.sum([r["has_by_osd"] for r in rs], 0)
        o = {"images": len(L), "image_any": np.mean([r["any"] for r in L]), "image_covers_all": np.mean([r["covers"] for r in L]),
             "share_pairs": eo.sum() / ho.sum(), "osd_share_min": (eo / ho).min(), "osd_share_max": (eo / ho).max(),
             "triggers_per_osd_30d": eo.mean() / days, "triggers_per_osd_30d_max": eo.max() / days,
             "images_per_osd": ho.mean(), "live_TB": sum(r["live_mean"] for r in rs) * BLK / 1e12}
        for k in ("vault", "vault_base", "vault_14d"):
            o[k + "_TB"] = sum(r[k] for r in rs) * BLK / 1e12
        o["vault_share_of_14d"] = o["vault_TB"] / o["vault_14d_TB"]
        o["attacks"] = {}
        for k in (*ATT, *DRIP):
            R = np.array([q for r in rs for q in r["attacks"][k]], float)
            for d in np.unique(R[:, 0]):
                q = R[R[:, 0] == d]
                part = (q[:, 1] == 0) & (q[:, 2] > 0)
                o["attacks"][k + (f"/d{int(d)}" if d else "")] = {
                    "n": len(q), "caught": q[:, 1].mean(), "partial": part.mean(), "missed": (q[:, 2] == 0).mean(),
                    "partial_mean_objects_saved": q[part, 2].mean() if part.any() else None,
                    "objects_saved_mean": q[:, 2].mean(), "bytes_saved_mean": q[:, 3].mean(), "already_extended": q[:, 4].mean()}
        out[c] = json.loads(json.dumps(o, default=float))
    return out


# ---- all images at once (§13.8)

def pool_prep(j):
    v, mode, views, taus = j
    x = load(v); q = 0 if mode == "warm" else 1
    ob = x.objects(mode); r = {}
    for view in views:
        f, n = VIEWS[view]
        S = x.S[10][q][f:f + n].astype(np.float32)
        live = x.live_hours(mode, ob, x.pairs(ob, view), view)
        thr, low, el = thresholds(S.astype(np.int64), live)
        r[view] = (S, thr.astype(np.float32), low.astype(np.float32), el, live[:, [t // 60 for t in taus]])
    return v, r


class Caps:
    """the build's triggers and cap, for all (volume, OSD) at once; time in minutes, bytes in blocks"""
    def __init__(s, V, O, cap, back):
        s.t = np.full((V, O), INF); s.c = np.full((V, O), -1)   # fired; grant closed (INF: open, -1: never granted)
        s.cap, s.back = cap, back                               # cap per OSD or None; hours of backlog the counters count
        s.g = np.zeros(O)                                       # granted blocks
        s.capped = np.zeros(O, bool); s.first = np.full(O, INF)

    def close(s, now):
        if s.cap is None:
            return
        full = (s.g >= s.cap) & (s.c == INF).any(0)
        if full.any():
            s.c = np.where((s.c == INF) & full, now, s.c)
            s.capped |= full; s.first = np.where(full & (s.first == INF), now, s.first)

    def step(s, now, inc, meets, backlog):
        """inc: blocks counted since the last step; meets: rule met now; backlog(): blocks of the last L up to now"""
        s.g += np.where((s.c == INF) | (s.c > now - now % 60 - 60 * (now % 60 == 0)), inc, 0).sum(0)
        s.close(now)
        new = meets & (s.t == INF)
        if new.any():
            s.t[new] = now
            give = new & ~s.capped
            s.c[give] = INF
            s.g += np.where(give, backlog(), 0).sum(0)
            s.close(now)

    def copy(s):
        r = object.__new__(Caps); r.__dict__ = {k: (z.copy() if isinstance(z, np.ndarray) else z) for k, z in s.__dict__.items()}
        return r


def pool_job(j):
    mode, view, ti, tau, capname, back = j
    D = G["pool"][mode][view]; S, thr, low, el = D["S"], D["thr"], D["low"], D["el"]
    V, O, nh = S.shape
    livet = D["live"][:, :, ti].astype(float)
    cap = None if capname == "none" else np.full(O, 200 * 2**30 / BLK) if capname == "200G" else livet.sum(0) * float(capname[:-1]) / 100
    st = Caps(V, O, cap, back)
    h0 = tau // 60
    bl = lambda h: (lambda: S[:, :, max(h - back + 1, 0):h + 1].sum(2, dtype=float))
    for h in range(START // 60, h0):
        st.step((h + 1) * 60, S[:, :, h], (S[:, :, h] > 0) & (S[:, :, h] >= thr[:, :, h]), bl(h))
    base = {"mode": mode, "view": view, "tau_day": tau / DAY + 1, "cap": capname, "backlog_h": back,
            "osds_at_cap_at_tau": float(st.capped.mean()), "days_to_cap_median": float(np.median((st.first[st.capped] - START) / DAY)) if st.capped.any() else None,
            "groups_extended_at_tau": float((st.t < INF).sum() / (livet > 0).sum()), "granted_TB_per_osd": float(st.g.mean() * BLK / 1e12),
            "live_TB_per_osd": float(livet.sum(0).mean() * BLK / 1e12)}
    rows = []
    vols = [(i, v) for i, v in enumerate(G["vols"]) if livet[i].sum() > 0]
    objs = {}
    for i, v in vols:
        x = load(v); ob = x.objects(mode); by = x.live_blocks(mode, ob, h0); k = by > 0
        objs[i] = (x.pairs(ob[k], view), by[k])
    e1 = tau // 10 * 10 + 10
    # one image alone, sudden full encryption, under this cap
    hit = (livet > 0) & (S[:, :, h0] + livet >= thr[:, :, h0])
    okh = np.where(st.t < INF, st.c >= e1 - 10, hit & ~st.capped)
    one = np.array([outcome(okh[i][p].any(1), b) for i, (p, b) in objs.items()])
    base["single_full"] = {"caught": float(one[:, 0].mean()), "partial": float(((one[:, 0] == 0) & (one[:, 1] > 0)).mean()), "bytes": float(one[:, 2].mean())}
    for frac, an in ((1.0, "full"), (0.1, "intermittent")):
        for Dm in (1, 360, 1440):
            s = st.copy()
            T0, T1 = h0 * 60, (tau + Dm + 80 + 59) // 60 * 60
            nm = T1 - T0
            a = np.zeros((nm, V, O), np.float32); at = {}
            for i, (p, b) in objs.items():
                cum = np.cumsum(b, dtype=float)
                m = tau + np.minimum(((cum - b / 2) / cum[-1] * Dm).astype(np.int64), Dm - 1)
                at[i] = m
                for r in range(2):
                    np.add.at(a, (m - T0, i, p[:, r]), (frac * b).astype(np.float32))
            X = S[:, :, h0 - LH:T1 // 60].astype(np.float64).copy()
            bkt = None
            for mi in range(nm):
                now = T0 + mi + 1; h = (T0 + mi) // 60; c = h - h0 + LH
                if mi % 60 == 0:
                    natural = S[:, :, h] / 60.0; X[:, :, c] = 0
                    th = thr[:, :, h] if h == h0 else np.where(h >= el, need(np.median(X[:, :, c - LH:c], axis=2), low[:, :, h]), np.inf)
                inc = natural + a[mi]
                X[:, :, c] += inc
                cur = X[:, :, c]
                s.step(now, inc, (cur > 0) & (cur >= th * (1 - 1e-9)), lambda: X[:, :, max(c - back + 1, 0):c + 1].sum(2))
            res = []
            for i, (p, b) in objs.items():
                e = at[i] // 10 * 10 + 10
                t, c = s.t[i][p], s.c[i][p]
                res.append(outcome(((t <= e[:, None] + BASE) & (c >= e[:, None] - 10)).any(1), b) + [b.sum()])
            R = np.array(res)
            rows.append({"attack": an, "D_min": Dm, "images": len(R), "caught": float(R[:, 0].mean()), "partial": float(((R[:, 0] == 0) & (R[:, 1] > 0)).mean()),
                         "missed": float((R[:, 1] == 0).mean()), "objects_saved_mean": float(R[:, 1].mean()),
                         "bytes_saved_pool": float((R[:, 2] * R[:, 3]).sum() / R[:, 3].sum()), "osds_at_cap_after": float(s.capped.mean()),
                         "granted_TB_per_osd_after": float(s.g.mean() * BLK / 1e12), "granted_TB_max_osd": float(s.g.max() * BLK / 1e12),
                         "granted_over_cap_max": float((s.g / s.cap).max()) if s.cap is not None else None,
                         "caught_by_image": R[:, 0].astype(int).tolist() if capname == "none" and Dm == 1 and an == "full" else None})
            del a, X
    base["pool"] = rows
    return base


def pool(a, vols):
    taus = [int(START + (i + 0.5) * (G["M"] - 14 * DAY - START) / a.taus) for i in range(a.taus)]
    G["vols"] = vols; G["pool"] = {}
    views = [w for w in ("8", "100") if w in a.views]
    for mode in ("warm", "upper"):
        with Pool(a.jobs) as p:
            r = dict(p.imap_unordered(pool_prep, [(v, mode, views, taus) for v in vols], chunksize=2))
        G["pool"][mode] = {w: {k: np.stack([r[v][w][i] for v in vols]) for i, k in enumerate(("S", "thr", "low", "el", "live"))} for w in views}
        print("prepared", mode, file=sys.stderr)
    out = []
    for view, jobs in (("100", a.big), ("8", a.jobs)):
        if view not in views:
            continue
        js = [(m, view, i, t, c, b) for m in G["pool"] for i, t in enumerate(taus) for c, b in
              [("none", LH)] + [(c, b) for c in a.caps for b in a.backs]]
        with Pool(jobs, maxtasksperchild=4) as p:
            out += list(p.imap_unordered(pool_job, js, chunksize=1))
        print("done", view, file=sys.stderr)
    return {"taus": taus, "runs": out}


def setup(d, simdir):
    par = open(f"{d}/params.txt").read().split()
    G.update(dir=d, seed=int(par[1]), ph60=int(par[5]), M=int(par[7]))
    idx = np.genfromtxt(f"{simdir}/blksim.tsv", delimiter="\t", names=True, dtype=None, encoding=None)
    G["cap"] = {int(r["vol"]): int(r["capacity"]) for r in idx}
    G["acting"] = {n: np.fromfile(f"{d}/acting-{n}.bin", np.uint8).reshape(-1, 3) for n in ("8", "100")}
    return sorted(int(f[1:-4]) for f in os.listdir(d) if f.endswith(".shr"))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("what", choices=["images", "pool"]); ap.add_argument("dir"); ap.add_argument("simdir"); ap.add_argument("out")
    ap.add_argument("--jobs", type=int, default=30); ap.add_argument("--big", type=int, default=10)
    ap.add_argument("--trials", type=int, default=5000); ap.add_argument("--drips", type=int, default=1000)
    ap.add_argument("--taus", type=int, default=10); ap.add_argument("--vols", type=int, default=0)
    ap.add_argument("--min", type=float, default=0, help="MiB per hour and share"); ap.add_argument("--half", action="store_true")
    ap.add_argument("--views", nargs="+", default=["whole", "8", "100"]); ap.add_argument("--caps", nargs="*", default=["200G", "10%", "50%", "100%"])
    ap.add_argument("--backs", nargs="+", type=int, default=[LH, 2])
    a = ap.parse_args(); t = time.time()
    G.update(min=a.min * 2**20 / BLK, half=a.half)
    vols = setup(a.dir, a.simdir)
    if a.vols:
        vols = vols[:a.vols]
    r = (images if a.what == "images" else pool)(a, vols)
    json.dump({"volumes": len(vols), "seed": G["seed"], "args": vars(a), "results": r}, open(a.out, "w"), indent=1)
    print(f"wrote {a.out}, {time.time() - t:.0f} s", file=sys.stderr)


if __name__ == "__main__":
    main()
