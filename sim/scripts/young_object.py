#!/usr/bin/env python3
"""Young-object rule (v2 candidate; Vlad, 2026-12-13). Not part of the main results.

Rule: a DELETE, or an RGW tail removal, of an object created within the current epoch is not retained, as the
overwrite rule keeps only epoch-start state. Compared with today's rule (objpost.py, MODEL §2), on the same
objsim run (objsim's yd_*/yt_* series; every other series is byte-identical to the main run).
  rados: overwrite records + delete entries, minus young deletes.
  rgw:   head records + head delete entries + tails from GC, minus young heads and young tails. Tails are judged
         two ways: at the destroying request (yt_req) and at GC removal, 2 h later (yt_gc, what an OSD sees).
Cost = (3 live + vault, both copies) / live, mean over the trace, known sizes, symmetric windows (objpost's
cost_ratio_mean). Recovery point for deletes: 0 when retained; for a young delete, the time since its epoch start
(the restored state is the epoch start, where the object did not exist yet), at 1-minute resolution.
Usage: young_object.py SIMDIR OUT.json TRACE..."""
import json, os, sys
import numpy as np
sys.path.insert(0, os.path.dirname(__file__))
from objpost import hold, shift_hold, PER, GC, R

simdir, out, traces = sys.argv[1], sys.argv[2], sys.argv[3:]
EPOCHS, WINDOWS = [1, 10, 60, 360, 1440], [1440, 7 * 1440]
res = {}
for t in traces:
    meta = json.load(open(os.path.join(simdir, f"{t}.meta"))); M = meta["minutes"]; phase = meta["phase"]
    ld = lambda n: np.fromfile(os.path.join(simdir, f"{t}.{n}.f64"))
    live = np.cumsum(ld("live")); lm = float(live.mean()); m = np.arange(M)
    dele, hd, tail, dn = ld("del_known"), ld("head_del"), ld("tail"), ld("del_n")
    rows = []
    for E in EPOCHS:
        ph = phase[PER.index(E)]; kb = (m + ph) // E; end = (kb + 1) * E - ph; age = m - (kb * E - ph)
        ow, oh = ld(f"ow_rados.P{E}"), ld(f"ow_head.P{E}")
        yd, yh, yn, ytr, ytg = (ld(f"{n}.P{E}") for n in ("yd_known", "yd_head", "yd_n", "yt_req", "yt_gc"))
        sized_n = float(np.sum(dn)) - float(np.sum(ld("del_unknown_n")))
        rp_age = np.repeat(age, yn.astype(np.int64)).astype(float)  # young deletes' recovery point, minutes
        n_all = float(dn.sum())
        rp = {"young_deletes": float(yn.sum()), "share_of_deletes": float(yn.sum()) / max(n_all, 1),
              "share_of_deleted_bytes": float(yd.sum()) / max(float(dele.sum()), 1),
              "young_rp_min": {"median": float(np.median(rp_age)), "p95": float(np.percentile(rp_age, 95)),
                               "max": float(rp_age.max())} if rp_age.size else None,
              "all_deletes_rp_p95_min": float(np.percentile(np.concatenate([rp_age, np.zeros(int(max(n_all - rp_age.size, 0)))]), 95)) if n_all else None,
              "share_tail_bytes_young_req": float(ytr.sum()) / max(float(tail.sum()), 1),
              "share_tail_bytes_young_gc": float(ytg.sum()) / max(float(tail.sum()), 1)}
        for T in WINDOWS:
            def cost(h): return float((R * live + h).mean() / max(lm, 1))
            v = {}
            v["rados_today"] = 2 * (hold(ow, end + T, M) + shift_hold(dele, 0, T, M))
            v["rados_young"] = 2 * (hold(ow, end + T, M) + shift_hold(dele - yd, 0, T, M))
            base = hold(oh, end + T, M)
            v["rgw_today"] = 2 * (base + shift_hold(hd, 0, T, M) + shift_hold(tail, GC, T, M))
            v["rgw_young_gc"] = 2 * (base + shift_hold(hd - yh, 0, T, M) + shift_hold(tail - ytg, GC, T, M))
            v["rgw_young_req"] = 2 * (base + shift_hold(hd - yh, 0, T, M) + shift_hold(tail - ytr, GC, T, M))
            rows.append({"E": E, "T": T, **{k: {"cost": cost(h), "vault_mean_bytes": float(h.mean())} for k, h in v.items()}, "rp": rp})
    res[t] = {"live_mean": lm, "rows": rows}
json.dump(res, open(out, "w"), indent=1)
for t, r in res.items():
    for x in r["rows"]:
        print(t, "E", x["E"], "T", x["T"] // 1440, "d", " ".join(f"{k} {x[k]['cost']:.2f}" for k in x if k not in ("E", "T", "rp")),
              "| young del %.3f (bytes %.3f) tails req %.3f gc %.3f" % (x["rp"]["share_of_deletes"], x["rp"]["share_of_deleted_bytes"], x["rp"]["share_tail_bytes_young_req"], x["rp"]["share_tail_bytes_young_gc"]))
