#!/usr/bin/env python3
"""S3 + S4 postprocessor for the IBM object traces: objsim series -> cost, recovery point, S4 (sim/MODEL.md).

Per trace (one bucket = one pool), for every configuration:
  RV rados (§2.1): overwrite records by the epoch rule (decision 1; per-PUT rule as sensitivity), held from
     the overwrite until epoch end + T; delete entries held from the delete until + T. Two copies (T1, T2).
  RV rgw (§2.2): head records by the epoch rule, head delete entries at the delete; tails retained from
     destruction + GC (rgw_gc_obj_min_wait, 2 h) until + T. Two copies.
  B1 (§3): first destruction of a key per interval, if it existed at the snapshot, pins its size until
     snapshot + H, x 3. H = T + I.
  B3 rgw (§4.2): baseline live x r2; history = the B1 rule on bucket j-1, pinned from c_j for H, x r2;
     transfer = net bytes written in bucket j-1; FIFO on BW. B3 rados: a full export per checkpoint.
  Each with known sizes (main) and imputed sizes for unsized deletes (decision 7).
Incidents (§5): uniform times; RP and lost legitimate bytes (bytes written since the restore point).
S4 (decision 8): (a) predicted time to first miss; (b) age at deletion; share of deleted bytes caught
against window length, and its capacity cost.
Usage: objpost.py SIMDIR OUTDIR TRACE [TRACE ...]
"""
import json, math, os, sys
import numpy as np

PER = [1, 5, 10, 15, 30, 60, 360, 1440]
EPOCHS = [1, 5, 10, 30, 60, 360, 1440]
INTERVALS = [15, 60, 360, 1440]
WINDOWS = [60, 1440, 7 * 1440, 14 * 1440]
DETECT = [60, 4 * 1440, 14 * 1440]
GC = 120
R, R2 = 3, 2
BW = 10e9 / 8
S4_WINDOWS = [10, 60, 360, 1440, 4 * 1440, 7 * 1440, 14 * 1440, 30 * 1440]


def hold(amount, until, M):
    m = np.arange(M)
    sel = amount != 0
    u = np.clip(until[sel], 0, M)
    d = np.bincount(m[sel], weights=amount[sel], minlength=M + 1) - np.bincount(u, weights=amount[sel], minlength=M + 1)
    return np.cumsum(d[:M])


def shift_hold(amount, start_off, length, M):
    """amount[m] held from m + start_off until m + start_off + length."""
    m = np.arange(M)
    sel = amount != 0
    a = np.clip(m[sel] + start_off, 0, M); b = np.clip(m[sel] + start_off + length, 0, M)
    d = np.bincount(a, weights=amount[sel], minlength=M + 1) - np.bincount(b, weights=amount[sel], minlength=M + 1)
    return np.cumsum(d[:M])


def summ(s, steady_from):
    M = len(s)
    return {"peak": float(s.max()), "mean": float(s.mean()), "end": float(s[-1]),
            "steady_mean": float(s[steady_from:].mean()) if steady_from < M else None}


def stats(x):
    x = np.asarray(x, float); x = x[np.isfinite(x)]
    if x.size == 0:
        return None
    return {"median": float(np.median(x)), "p95": float(np.percentile(x, 95)), "max": float(x.max()), "mean": float(x.mean()), "n": int(x.size)}


def run(simdir, t):
    meta = json.load(open(os.path.join(simdir, f"{t}.meta")))
    M = meta["minutes"]; phase = meta["phase"]
    ld = lambda n: np.fromfile(os.path.join(simdir, f"{t}.{n}.f64"))
    live = np.cumsum(ld("live"))
    lm = float(live.mean())
    res = {"trace": t, "meta": meta, "live_mean": lm, "live_peak": float(live.max()),
           "deleted_bytes_known": float(ld("del_known").sum()), "deleted_bytes_imputed": float(ld("del_imp").sum()),
           "deletes": float(ld("del_n").sum()), "deletes_unsized": float(ld("del_unknown_n").sum()),
           "putover_bytes_perput": float(ld("putover_perput").sum()), "rv": [], "b1": [], "b3": []}
    m = np.arange(M)
    bk = lambda P: (m + phase[PER.index(P)]) // P
    bstart = lambda k, P: k * P - phase[PER.index(P)]
    for sizes in ("known", "imputed"):
        dele = ld("del_known") if sizes == "known" else ld("del_imp")
        for E in EPOCHS:
            ow = ld(f"ow_rados.P{E}"); oh = ld(f"ow_head.P{E}"); rec = ld(f"rec.P{E}")
            end = bstart(bk(E) + 1, E)
            for T in WINDOWS:
                for asym in (False, True):
                    T1, T2 = T, (T // 4 if asym else T)
                    rows = {}
                    for variant in ("rados", "rados_perput", "rgw"):
                        h = np.zeros(M)
                        for Tc in (T1, T2):
                            if variant == "rados":
                                h += hold(ow, end + Tc, M) + shift_hold(dele, 0, Tc, M)
                            elif variant == "rados_perput":
                                h += hold(ld("putover_perput"), end + Tc, M) + shift_hold(dele, 0, Tc, M)
                            else:
                                hd = ld("head_del") if sizes == "known" else ld("head_del") + (ld("del_imp") - ld("del_known"))
                                h += hold(oh, end + Tc, M) + shift_hold(hd, 0, Tc, M) + shift_hold(ld("tail"), GC, Tc, M)
                        rows[variant] = {"history_bytes": summ(h, E + T1), "cost_ratio_mean": float((R * live + h).mean() / max(lm, 1))}
                    res["rv"].append({"sizes": sizes, "E": E, "T1": T1, "T2": T2, **rows,
                                      "records_total": float(rec.sum()),
                                      "delete_entries_total": int(meta["deletes"])})
        for I in INTERVALS:
            b1 = ld(f"b1.P{I}") if sizes == "known" else ld(f"b1_imp.P{I}")
            k = bk(I); s = bstart(k, I)
            nb = (M + I) // I + 1
            kst = bstart(np.arange(nb), I)
            xb = np.bincount(k, weights=ld(f"xfer.P{I}"), minlength=nb)[:nb]
            hb = np.bincount(k, weights=b1, minlength=nb)[:nb]
            xfer = np.zeros(nb); xfer[1:] = np.clip(xb[:-1], 0, None)
            c = np.zeros(nb); prev = -1e18
            for j in range(nb):
                st = max(kst[j] * 60.0, prev); c[j] = st + xfer[j] / BW; prev = c[j]
            cmin = c / 60.0
            for T in WINDOWS:
                H = T + I
                h1 = hold(b1, s + H, M) * R
                res["b1"].append({"sizes": sizes, "I": I, "T": T, "H": H, "history_bytes": summ(h1, H),
                                  "cost_ratio_mean": float((R * live + h1).mean() / max(lm, 1))})
                hist = np.zeros(M + 1); exp = np.zeros(M + 1)
                for j in range(1, nb):
                    if cmin[j] >= M:
                        continue
                    a0 = int(math.ceil(cmin[j])); a1 = min(M, int(math.ceil(cmin[j] + H)))
                    hist[a0] += hb[j - 1] * R2; hist[a1] -= hb[j - 1] * R2
                    lv = live[min(M - 1, max(0, int(kst[j])))]
                    exp[a0] += lv * R2; exp[a1] -= lv * R2
                hist = np.cumsum(hist[:M]); exp = np.cumsum(exp[:M])
                for variant, hh in (("rgw", hist), ("rados_export", exp)):
                    tot = R * live + R2 * live + hh if variant == "rgw" else R * live + hh
                    res["b3"].append({"sizes": sizes, "I": I, "T": T, "H": H, "variant": variant,
                                      "history_bytes": summ(hh, H), "cost_ratio_mean": float(tot.mean() / max(lm, 1)),
                                      "transfer_bytes_per_day": float(xfer.sum() / (M / 1440)),
                                      "sync_lag_min": stats(cmin - kst)})
                if T == WINDOWS[0]:
                    res.setdefault("_q", {})[I] = (kst, cmin)
    # incidents
    rng = np.random.default_rng(1); n = 100000
    tau = rng.uniform(0, M - 1e-6, n); mi = np.floor(tau).astype(int)
    inc = {}
    for P in sorted(set(EPOCHS) | set(INTERVALS)):
        k = (mi + phase[PER.index(P)]) // P; b = bstart(k, P)
        cs = np.concatenate([[0], np.cumsum(ld(f"xfer.P{P}"))])
        lost = cs[mi] - cs[np.clip(b, 0, M)]
        inc[f"P{P}"] = {"rp_overwrite_min": stats(tau - b), "lost_bytes": stats(np.clip(lost, 0, None)),
                        "catch_rv": {f"T{T}_d{d}": float(np.mean(bstart(k + 1, P) + T > tau + d)) for T in WINDOWS for d in DETECT}}
    for I in INTERVALS:
        kst, cmin = res["_q"][I]
        pos = np.searchsorted(cmin, tau, side="right") - 1; ok = pos >= 0
        sj = np.where(ok, kst[np.clip(pos, 0, None)], np.nan)
        cs = np.concatenate([[0], np.cumsum(ld(f"xfer.P{I}"))])
        lost = np.where(ok, cs[mi] - cs[np.clip(np.nan_to_num(sj).astype(int), 0, M)], np.nan)
        inc[f"B3_I{I}"] = {"rp_min": stats((tau - sj)[ok]), "lost_bytes": stats(np.clip(lost[ok], 0, None)),
                           "no_completed_sync": int((~ok).sum())}
    res["incidents"] = inc
    del res["_q"]
    # S4
    d = ld("deletes").reshape(-1, 7)
    tmin, size, age_put, age_acc, ngets, gap, ttfm = d.T
    known = size >= 0
    s4 = {"deletes": int(len(d)), "sized": int(known.sum()), "with_prediction": int((ttfm >= 0).sum()),
          "age_since_put_min": stats(age_put[age_put >= 0]), "age_since_access_min": stats(age_acc[age_acc >= 0]),
          "ttfm_pred_min": stats(ttfm[ttfm >= 0])}
    span = M / 1440
    rows = []
    for W in S4_WINDOWS:
        has = ttfm >= 0
        rows.append({"W_min": W,
                     "share_deletes_caught_pred": float(np.mean(ttfm[has] <= W)) if has.any() else None,
                     "share_bytes_caught_pred": float(size[has & known][ttfm[has & known] <= W].sum() / max(1, size[has & known].sum())) if (has & known).any() else None,
                     "capacity_bytes_rv_deletes_only": float(2 * size[known].sum() / span * (W / 1440))})
    s4["by_window"] = rows
    hist_edges = np.logspace(0, math.log10(60 * 1440), 60)
    s4["ttfm_cdf"] = {"edges_min": hist_edges.tolist(),
                      "cdf": [float(np.mean(ttfm[ttfm >= 0] <= e)) for e in hist_edges] if (ttfm >= 0).any() else None}
    s4["age_put_cdf"] = [float(np.mean(age_put[age_put >= 0] <= e)) for e in hist_edges] if (age_put >= 0).any() else None
    s4["age_access_cdf"] = [float(np.mean(age_acc[age_acc >= 0] <= e)) for e in hist_edges] if (age_acc >= 0).any() else None
    res["s4"] = s4
    return res


def main():
    simdir, outdir = sys.argv[1], sys.argv[2]
    os.makedirs(outdir, exist_ok=True)
    for t in sys.argv[3:]:
        r = run(simdir, t)
        json.dump(r, open(os.path.join(outdir, f"ibm-{t}.json"), "w"), indent=1)
        print(f"{t}: live {r['live_mean']/1e9:.1f} GB, deleted {r['deleted_bytes_known']/1e9:.1f} GB known "
              f"({r['deleted_bytes_imputed']/1e9:.1f} imputed), deletes {r['deletes']:.0f}", file=sys.stderr)


if __name__ == "__main__":
    main()
