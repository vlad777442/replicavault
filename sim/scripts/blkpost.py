#!/usr/bin/env python3
"""S3 postprocessor for block traces: blksim counts -> cost and recovery point per system (sim/MODEL.md).

Reads OUT/v<id>.sim, OUT/blksim.tsv and OUT/fleet_osd.bin written by blksim, and applies:
  RV  (§1.4): each retained block from its first touch until its epoch's end + T, on the primary (T1)
              and on the retainer (T2): 2 copies.
  B1  (§3):   snapshot j at the start of bucket j pins the blocks overwritten in bucket j until
              snapshot time + H, x 3 replicas. H = T + I (main) or T.
  B3  (§4.1): sync j at s_j (bucket boundary) sends the unique blocks of bucket j-1; one fleet-wide FIFO
              queue on BW; completion c_j. Secondary: baseline live x r2 x (2 as built | 1 ideal) plus history
              per checkpoint (as built: 4 MiB x changed objects; ideal: changed existing blocks) for H,
              x r2. Primary: mirror snapshot j pins bucket j's overwrites until c_{j+1}, x 3.
  B0:         live x 3.
Recovery point and lost legitimate bytes (§5) for incidents at uniform random times in the measured period.
Modes (§1.3): lower (measure from minute 0), warm (measure from day 8), upper (every block existed).

Output: one JSON per (trace, mode) with every configuration, plus per-volume TSVs for the dominance check.
Usage: blkpost.py SIMDIR TRACE_NAME OUTDIR [--modes lower,warm,upper] [--incidents N] [--seed S]
"""
import argparse, json, math, os, sys, time
import numpy as np

PER = [1, 5, 10, 15, 30, 60, 360, 1440]
NP = len(PER)
BLK = 4096
OBJ = 4 << 20
DAY = 1440

EPOCHS = [1, 5, 10, 30, 60, 360, 1440]      # RV epochs, minutes (CLAUDE-sim S3)
INTERVALS = [15, 60, 360, 1440]             # B1 / B3 intervals, minutes
WINDOWS = [60, 1440, 7 * 1440, 14 * 1440]   # T, minutes
DETECT = [60, 4 * 1440, 14 * 1440]          # detection delays d, minutes (§5)
R, R2 = 3, 2                                # primary pool size; second cluster's replication
BW = 10e9 / 8                               # bytes/s, shared fleet-wide (§4)
WARM_MIN = 7 * DAY


def load_vol(path, M):
    a = np.fromfile(path, dtype="<u4")
    assert a[0] == 0x31534d42 and a[1] == M, path
    o = 4 + NP
    phase = a[o:o + NP].astype(np.int64); o += NP
    ret = a[o:o + NP * M].reshape(NP, M); o += NP * M
    uniq = a[o:o + NP * M].reshape(NP, M); o += NP * M
    newb = a[o:o + M]; o += M
    rec, chg, runs = [], [], []
    for p in range(NP):
        nb = (M + PER[p]) // PER[p] + 1
        rec.append(a[o:o + nb]); o += nb
        chg.append(a[o:o + nb]); o += nb
        r = a[o:o + nb].astype(np.int64); runs.append(np.where(r >= 2**31, r - 2**32, r)); o += nb
    return phase, ret, uniq, newb, rec, chg, runs


def bucket_of(minutes, p, phase):
    return (minutes + phase[p]) // PER[p]


def bucket_start(k, p, phase):
    return k * PER[p] - phase[p]


def hold_series(amount_at_minute, until_minute, M, start_min):
    """Occupancy over time: amount_at_minute[m] held from minute m until until_minute[m] (exclusive).
    Only amounts first held at m >= start_min count. Returns an int64 array of length M."""
    m = np.arange(M)
    sel = (m >= start_min) & (amount_at_minute != 0)
    a = amount_at_minute[sel].astype(np.float64)  # exact for integers < 2**53
    u = np.clip(until_minute[sel], 0, M)
    d = np.bincount(m[sel], weights=a, minlength=M + 1) - np.bincount(u, weights=a, minlength=M + 1)
    return np.rint(np.cumsum(d[:M])).astype(np.int64)


def rv_until(p, phase, T, M):
    """For each minute m, the expiry minute of a record of the epoch containing m: epoch end + T."""
    m = np.arange(M)
    k = bucket_of(m, p, phase)
    return bucket_start(k + 1, p, phase) + T


def b1_until(p, phase, H, M):
    """Snapshot j taken at the start of bucket j, trimmed at its start + H."""
    m = np.arange(M)
    k = bucket_of(m, p, phase)
    return bucket_start(k, p, phase) + H


def stats(x):
    x = np.asarray(x, float)
    if x.size == 0:
        return None
    return {"median": float(np.median(x)), "p95": float(np.percentile(x, 95)), "max": float(np.max(x)), "mean": float(np.mean(x))}


def series_summary(s, start, steady_from, M):
    """Peak and mean over the measured period, and mean over the steady part (after one full window)."""
    meas = s[start:M]
    out = {"peak": int(meas.max()) if meas.size else 0, "mean": float(meas.mean()) if meas.size else 0.0,
           "end": int(s[M - 1])}
    if steady_from < M:
        out["steady_mean"] = float(s[steady_from:M].mean())
    else:
        out["steady_mean"] = None  # the window is longer than the measured period: never reached
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("simdir"); ap.add_argument("trace"); ap.add_argument("outdir")
    ap.add_argument("--modes", default="lower,warm,upper")
    ap.add_argument("--incidents", type=int, default=100000)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--vols", default="", help="comma-separated subset")
    a = ap.parse_args()
    os.makedirs(a.outdir, exist_ok=True)

    idx = np.genfromtxt(os.path.join(a.simdir, "blksim.tsv"), delimiter="\t", names=True, dtype=None, encoding=None)
    idx = np.atleast_1d(idx)
    vols = [int(v) for v in idx["vol"]]
    if a.vols:
        keep = {int(x) for x in a.vols.split(",")}
        vols = [v for v in vols if v in keep]
    cap = {int(r["vol"]): int(r["capacity"]) for r in idx}
    first = np.fromfile(os.path.join(a.simdir, f"v{vols[0]}.sim"), dtype="<u4", count=2)
    M = int(first[1])
    t0 = time.time()

    # Load everything once (uint32 arrays; ~2.9 MB per volume for a month).
    V = {}
    for v in vols:
        V[v] = load_vol(os.path.join(a.simdir, f"v{v}.sim"), M)
    phase = V[vols[0]][0]
    print(f"loaded {len(vols)} volumes, M={M}, {time.time() - t0:.0f} s", file=sys.stderr)

    for mode in a.modes.split(","):
        start = WARM_MIN if mode == "warm" else 0
        if start >= M:
            print(f"skip mode {mode}: trace shorter than the warm-up", file=sys.stderr); continue
        res = {"trace": a.trace, "mode": mode, "minutes": M, "measured_from_min": start, "volumes": len(vols),
               "params": {"R": R, "R2": R2, "BW_Bps": BW, "epochs": EPOCHS, "intervals": INTERVALS,
                          "windows": WINDOWS, "detect": DETECT, "phase": [int(x) for x in phase],
                          "incidents": a.incidents, "seed": a.seed},
               "rv": [], "b1": [], "b3": [], "b0": {}}
        pidx = {P: PER.index(P) for P in PER}

        # --- live bytes per volume and fleet (§1.3, §2.3 analogue) ---
        live = {}
        for v in vols:
            newb = V[v][3].astype(np.int64)
            if mode == "upper":
                c = cap[v] if cap[v] else int(np.cumsum(newb)[-1]) * BLK
                live[v] = np.full(M, c, np.int64)
            else:
                live[v] = np.cumsum(newb) * BLK
        fleet_live = sum(live.values())
        lm = fleet_live[start:M]
        res["b0"] = {"live_mean": float(lm.mean()), "live_peak": int(lm.max()), "physical_mean": float(R * lm.mean())}
        live_mean_per_vol = {v: float(live[v][start:M].mean()) for v in vols}

        def ret_of(v, p):  # R per minute, in blocks (upper: every first touch counts, §1.3)
            return (V[v][2][p] if mode == "upper" else V[v][1][p]).astype(np.int64)

        def chg_of(v, p):
            return (V[v][4][p] if mode == "upper" else V[v][5][p]).astype(np.int64)

        # --- ReplicaVault (§1.4, §1.6) ---
        for E in EPOCHS:
            p = pidx[E]
            for T in WINDOWS:
                for asym in (False, True):
                    T1, T2 = T, (T // 4 if asym else T)
                    u1, u2 = rv_until(p, phase, T1, M), rv_until(p, phase, T2, M)
                    fleet = np.zeros(M, np.int64); per_vol_mean = {}
                    for v in vols:
                        r = ret_of(v, p)
                        s = hold_series(r, u1, M, start) + hold_series(r, u2, M, start)
                        fleet += s
                        per_vol_mean[v] = float(s[start:M].mean()) * BLK
                    hist = fleet * BLK
                    # records: one per (object, epoch); live from the epoch until its end + T, on each copy
                    nb = (M + E) // E + 1
                    ks = np.arange(nb)
                    kst = bucket_start(ks, p, phase)
                    rec_tot = np.zeros(nb, np.int64); runs_tot = np.zeros(nb, np.int64)
                    for v in vols:
                        rec_tot += V[v][4][p]; runs_tot += V[v][6][p]
                    meas_b = (kst >= start) & (kst < M)
                    recs_live = np.zeros(M + 1, np.int64)
                    for Tc in (T1, T2):
                        b0 = np.clip(kst[meas_b], 0, M); b1 = np.clip(kst[meas_b] + E + Tc, 0, M)
                        np.add.at(recs_live, b0, rec_tot[meas_b]); np.add.at(recs_live, b1, -rec_tot[meas_b])
                    recs_live = np.cumsum(recs_live[:M])
                    steady = start + E + T1
                    tot = hist + R * fleet_live
                    res["rv"].append({
                        "E": E, "T1": T1, "T2": T2,
                        "history_bytes": series_summary(hist, start, steady, M),
                        "physical_bytes": series_summary(tot, start, steady, M),
                        "cost_ratio_mean": float(tot[start:M].mean() / max(1, lm.mean())),
                        "records_per_epoch": stats(rec_tot[meas_b]),
                        "records_total": int(rec_tot[meas_b].sum()),
                        "records_live": series_summary(recs_live, start, steady, M),
                        "runs_total": int(runs_tot[meas_b].sum()),
                        "top_share": top_share(per_vol_mean),
                    })
            print(f"[{mode}] RV E={E} done, {time.time() - t0:.0f} s", file=sys.stderr)

        # --- B1 (§3) ---
        for I in INTERVALS:
            p = pidx[I]
            for T in WINDOWS:
                for Hname, H in (("T+I", T + I), ("T", T)):
                    u = b1_until(p, phase, H, M)
                    fleet = np.zeros(M, np.int64); per_vol_mean = {}
                    for v in vols:
                        s = hold_series(ret_of(v, p), u, M, start)
                        fleet += s; per_vol_mean[v] = float(s[start:M].mean()) * BLK * R
                    hist = fleet * BLK * R
                    tot = hist + R * fleet_live
                    nb = (M + I) // I + 1
                    kst = bucket_start(np.arange(nb), p, phase)
                    meas_b = (kst >= start) & (kst < M)
                    clones = sum(chg_of(v, p) for v in vols)
                    res["b1"].append({
                        "I": I, "T": T, "H": H, "H_rule": Hname,
                        "history_bytes": series_summary(hist, start, start + H, M),
                        "physical_bytes": series_summary(tot, start, start + H, M),
                        "cost_ratio_mean": float(tot[start:M].mean() / max(1, lm.mean())),
                        "clones_per_interval_x3": stats(R * clones[meas_b]),
                        "top_share": top_share(per_vol_mean),
                    })

        # --- B3 (§4.1) ---
        b3_queue = {}
        for I in INTERVALS:
            p = pidx[I]
            nb = (M + I) // I + 1
            kst = bucket_start(np.arange(nb), p, phase)  # s_j for j = bucket index
            # transfer of sync j = unique blocks written in bucket j-1 (fleet), bytes
            bk = bucket_of(np.arange(M), p, phase)
            uniq_b = np.zeros(nb, np.int64); rb = np.zeros(nb, np.int64); ch = np.zeros(nb, np.int64)
            for v in vols:
                uniq_b += np.rint(np.bincount(bk, weights=V[v][2][p], minlength=nb)).astype(np.int64)[:nb]
                rb += np.rint(np.bincount(bk, weights=ret_of(v, p), minlength=nb)).astype(np.int64)[:nb]
                ch += chg_of(v, p)[:nb]
            xfer = np.zeros(nb, float); xfer[1:] = uniq_b[:-1] * BLK
            c = np.zeros(nb, float); prev = -1e18
            for j in range(nb):
                s_j = kst[j] * 60.0
                st = max(s_j, prev)
                c[j] = st + xfer[j] / BW
                prev = c[j]
            c_min = c / 60.0
            lag = c_min - kst
            b3_queue[I] = (kst, c_min)
            meas = (kst >= start) & (kst < M)
            for T in WINDOWS:
                H = T + I
                # history per checkpoint j (pinned from c_j for H): changes between s_{j-1} and s_j
                hist_built = np.zeros(M + 1, float); hist_ideal = np.zeros(M + 1, float); prim = np.zeros(M + 1, float)
                for j in range(1, nb):
                    if kst[j - 1] < start or c_min[j] >= M:
                        continue
                    a0 = int(math.ceil(c_min[j])); a1 = min(M, int(math.ceil(c_min[j] + H)))
                    hist_built[a0] += ch[j - 1] * OBJ * R2; hist_built[a1] -= ch[j - 1] * OBJ * R2
                    hist_ideal[a0] += rb[j - 1] * BLK * R2; hist_ideal[a1] -= rb[j - 1] * BLK * R2
                # primary: mirror snapshot j pins bucket j's overwrites until c_{j+1}, x R
                for j in range(nb - 1):
                    if kst[j] < start or kst[j] >= M:
                        continue
                    a0 = max(0, int(kst[j])); a1 = min(M, int(math.ceil(c_min[j + 1])))
                    prim[a0] += rb[j] * BLK * R; prim[a1] -= rb[j] * BLK * R  # [S] pinned from the bucket start
                hb = np.cumsum(hist_built[:M]); hi = np.cumsum(hist_ideal[:M]); hp = np.cumsum(prim[:M])
                for variant, hist, base_copies in (("built", hb, 2), ("ideal", hi, 1)):
                    tot = R * fleet_live + hp + base_copies * R2 * fleet_live + hist
                    res["b3"].append({
                        "I": I, "T": T, "H": H, "variant": variant,
                        "secondary_baseline_mean": float(base_copies * R2 * lm.mean()),
                        "secondary_history_bytes": series_summary(hist, start, start + H, M),
                        "primary_mirror_snap_bytes": series_summary(hp, start, start + I, M),
                        "physical_bytes": series_summary(tot, start, start + H, M),
                        "cost_ratio_mean": float(tot[start:M].mean() / max(1, lm.mean())),
                        "transfer_bytes_per_day": float(xfer[meas].sum() / max(1e-9, (M - start) / DAY)),
                        "sync_lag_min": stats(lag[meas]),
                    })

        # --- incidents (§5): recovery point and lost legitimate bytes ---
        rng = np.random.default_rng(a.seed)
        n = a.incidents
        tau = rng.uniform(start, M - 1e-6, n)                    # minutes
        vol_u = rng.choice(len(vols), n)                          # uniform volume
        w = np.array([max(live_mean_per_vol[v], 1.0) for v in vols]); w /= w.sum()
        vol_w = rng.choice(len(vols), n, p=w)                     # byte-weighted volume
        mi = np.floor(tau).astype(np.int64)
        inc = {"n": n}
        # per period: cumulative unique blocks within the bucket, per volume, at each minute (exclusive)
        for P in sorted(set(EPOCHS) | set(INTERVALS)):
            p = pidx[P]
            k = bucket_of(mi, p, phase)
            bst = bucket_start(k, p, phase)
            rp = tau - bst
            entry = {"rp_overwrite_min": stats(rp)}
            for name, vsel in (("uniform", vol_u), ("byteweighted", vol_w)):
                lost = np.zeros(n)
                for vi in np.unique(vsel):
                    v = vols[vi]
                    u = V[v][2][p].astype(np.int64)
                    cs = np.concatenate([[0], np.cumsum(u)])
                    sel = vsel == vi
                    lo = np.clip(bst[sel], 0, M)
                    lost[sel] = (cs[mi[sel]] - cs[lo]) * BLK      # unique within the bucket, up to tau's minute
                entry[f"lost_bytes_{name}"] = stats(lost)
            # catch: RV record of epoch k held until bucket end + T; B1 snapshot age < H
            entry["catch_rv"] = {f"T{T}_d{d}": float(np.mean(bucket_start(k + 1, p, phase) + T > tau + d))
                                 for T in WINDOWS for d in DETECT}
            entry["catch_b1_HTplusI"] = {f"T{T}_d{d}": float(np.mean(tau + d - bst < T + P))
                                         for T in WINDOWS for d in DETECT}
            inc[f"P{P}"] = entry
        # B3: newest completed sync before tau
        for I in INTERVALS:
            kst, c_min = b3_queue[I]
            order = np.argsort(c_min)
            cs_sorted = c_min[order]
            pos = np.searchsorted(cs_sorted, tau, side="right") - 1
            ok = pos >= 0
            j = np.where(ok, order[np.clip(pos, 0, None)], -1)
            # newest by source time among completed: FIFO keeps c monotone, so this is the latest j
            s_j = np.where(ok, kst[np.clip(j, 0, None)], np.nan)
            rp = tau - s_j
            p = pidx[I]
            entry = {"rp_min": stats(rp[ok]), "no_completed_sync": int((~ok).sum())}
            for name, vsel in (("uniform", vol_u), ("byteweighted", vol_w)):
                lost = np.full(n, np.nan)
                for vi in np.unique(vsel):
                    v = vols[vi]
                    u = V[v][2][p].astype(np.int64)
                    cs = np.concatenate([[0], np.cumsum(u)])  # [S] sum over buckets: an upper bound if > 1 bucket
                    sel = (vsel == vi) & ok
                    lo = np.clip(s_j[sel], 0, M).astype(np.int64)
                    lost[sel] = (cs[mi[sel]] - cs[lo]) * BLK
                entry[f"lost_bytes_{name}"] = stats(lost[ok])
            entry["catch_HTplusI"] = {f"T{T}_d{d}": float(np.mean(ok & (tau + d - np.where(ok, c_min[np.clip(j, 0, None)], 0) < T + I)))
                                      for T in WINDOWS for d in DETECT}
            inc[f"B3_I{I}"] = entry
        res["incidents"] = inc

        # --- per-OSD peaks (§7a) ---
        res["per_osd"] = per_osd(a.simdir, M, start, mode, phase, pidx)
        res["elapsed_s"] = time.time() - t0
        with open(os.path.join(a.outdir, f"{a.trace}-{mode}.json"), "w") as f:
            json.dump(res, f, indent=1)
        print(f"[{mode}] wrote, {time.time() - t0:.0f} s", file=sys.stderr)


def top_share(per_vol):
    x = np.sort(np.array(list(per_vol.values()), float))[::-1]
    tot = x.sum()
    if tot <= 0:
        return {"top1pct": None, "top10pct": None, "top_vols": []}
    n = len(x)
    k1, k10 = max(1, n // 100), max(1, n // 10)
    top = sorted(per_vol.items(), key=lambda kv: -kv[1])[:10]
    return {"top1pct": float(x[:k1].sum() / tot), "top10pct": float(x[:k10].sum() / tot),
            "top_vols": [[int(v), float(b)] for v, b in top]}


def per_osd(simdir, M, start, mode, phase, pidx):
    """Busiest-OSD peak occupancy per system, from the fleet per-OSD per-rank sums (MODEL §7a).
    `upper` is not supported here (per-OSD capacity is not split by placement); it returns None."""
    if mode == "upper":
        return None
    raw = np.fromfile(os.path.join(simdir, "fleet_osd.bin"), dtype=np.uint8)
    hdr = np.frombuffer(raw[:32].tobytes(), dtype="<u4")
    Mf, npp, nosd, nrank, npg = (int(x) for x in hdr[1:6])
    off = 32 + 4 * npp + 4 * npp + npg * nrank
    g = np.frombuffer(raw[off:].tobytes(), dtype="<u8")
    n1 = nosd * nrank * npp * Mf
    ret = g[:n1].reshape(nosd, nrank, npp, Mf).astype(np.int64)
    newb = g[2 * n1:2 * n1 + nosd * Mf].reshape(nosd, Mf).astype(np.int64)
    live = np.cumsum(newb, axis=1) * BLK  # every replica's live bytes on that OSD
    out = {"b0_busiest_peak": int(live[:, start:].max())}
    rows = []
    for E in EPOCHS:
        p = pidx[E]
        for T in WINDOWS:
            for asym in (False, True):
                T1, T2 = T, (T // 4 if asym else T)
                u1, u2 = rv_until(p, phase, T1, M), rv_until(p, phase, T2, M)
                occ = []
                for o in range(nosd):
                    h = hold_series(ret[o, 0, p], u1, M, start) + hold_series(ret[o, 1, p], u2, M, start)
                    occ.append(live[o] + h * BLK)
                occ = np.array(occ)
                rows.append({"system": "rv", "E": E, "T1": T1, "T2": T2, "busiest_peak": int(occ[:, start:].max()),
                             "busiest_osd": int(occ[:, start:].max(axis=1).argmax())})
    for I in INTERVALS:
        p = pidx[I]
        for T in WINDOWS:
            u = b1_until(p, phase, T + I, M)
            occ = np.array([live[o] + sum(hold_series(ret[o, r, p], u, M, start) for r in range(nrank)) * BLK for o in range(nosd)])
            rows.append({"system": "b1", "I": I, "T": T, "H": T + I, "busiest_peak": int(occ[:, start:].max()),
                         "busiest_osd": int(occ[:, start:].max(axis=1).argmax())})
    out["rows"] = rows
    return out


if __name__ == "__main__":
    main()
