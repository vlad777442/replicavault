#!/usr/bin/env python3
"""Check MODEL.md section 8's expected directions against blkpost (block) and objpost (IBM) results.
Usage: check_directions.py BLOCK_JSON [IBM_JSON ...]   Prints one line per check: HELD / FAILED / NOTE."""
import json, sys
r = json.load(open(sys.argv[1])); P = r["params"]
sm = lambda d: d.get("steady_mean") or d["mean"]
rv = lambda E, T1, T2: [y for y in r["rv"] if y["E"] == E and y["T1"] == T1 and y["T2"] == T2][0]
b1 = lambda I, T, H="T+I": [y for y in r["b1"] if y["I"] == I and y["T"] == T and y["H_rule"] == H][0]
b3 = lambda I, T, v: [y for y in r["b3"] if y["I"] == I and y["T"] == T and y["variant"] == v][0]
inc = r["incidents"]; out = []
def say(n, ok, txt): out.append(f"D{n} {'HELD' if ok is True else 'FAILED' if ok is False else 'NOTE'}: {txt}")

COM = [I for I in P["intervals"] if I in P["epochs"]]
rat = [b1(I, T)["history_bytes"]["mean"] / rv(I, T, T)["history_bytes"]["mean"] for I in COM for T in P["windows"] if rv(I, T, T)["history_bytes"]["mean"] > 0]
say(1, all(abs(x - 1.5) < 1e-9 for x in rat), f"B1/RV history at I = E, H = T + I: {min(rat):.12f} to {max(rat):.12f} over {len(rat)} points")

a = [sm(rv(E, T, T // 4)["history_bytes"]) / sm(rv(E, T, T)["history_bytes"]) for E in (1, 5, 10, 30, 60) for T in (10080, 20160)]
say(2, all(0.55 < x < 0.70 for x in a), f"asym/sym history, T in (7, 14) d, E <= 60: {min(a):.3f} to {max(a):.3f} (predicted about 0.625)")

lo_b = min(b3(I, T, "built")["cost_ratio_mean"] for I in P["intervals"] for T in P["windows"])
lo_i = min(b3(I, T, "ideal")["cost_ratio_mean"] for I in P["intervals"] for T in P["windows"])
say(3, lo_b >= 7 and lo_i >= 5, f"B3 cost floor: as built min {lo_b:.2f} (>= 7), ideal min {lo_i:.2f} (>= 5)")
worse = [(I, T, rv(I, T, T)["cost_ratio_mean"], b3(I, T, v)["cost_ratio_mean"], v) for I in COM for T in P["windows"] if T <= 10080
         for v in ("built", "ideal") if rv(I, T, T)["cost_ratio_mean"] >= b3(I, T, v)["cost_ratio_mean"]]
say(3, not worse, f"fleet RV < B3 at matched E = I for T <= 7 d: exceptions {worse}")
vl = sm(rv(60, 10080, 10080)["history_bytes"]) / r["b0"]["live_mean"]
say(3, None, f"the stated reason (vault <= live) does not hold: vault/live at E = 60, T = 7 d is {vl:.2f}; RV still wins because B3's history grows too")

for E in P["intervals"]:
    m = inc[f"P{E}"]["rp_overwrite_min"]; b = inc[f"B3_I{E}"]["rp_min"]
    say(4, abs(m["median"] - E / 2) < 0.05 * E and b["median"] >= m["median"] and b["p95"] > 0.95 * E,
        f"E = I = {E}: RV/B1 median {m['median']:.1f} (E/2 = {E/2}), B3 median {b['median']:.1f}, p95 {b['p95']:.1f} (> {0.95*E:.1f})")

nested = [1, 5, 10, 30, 60, 360, 1440]
for T in P["windows"]:
    h = [sm(rv(E, T, T)["history_bytes"]) for E in nested]
    rec = [sm(rv(E, T, T)["records_live"]) for E in nested]
    say(5, None, f"T = {T}: vault TB by E {[round(x/1e12,2) for x in h]}; live records M {[round(x/1e6,1) for x in rec]}")
h60 = [sm(rv(E, 60, 60)["history_bytes"]) for E in (360, 1440)]
say(5, h60[1] > h60[0], f"T = 1 h: vault grows with E for E >= 6 h: {h60[0]/1e12:.2f} -> {h60[1]/1e12:.2f} TB")

for I in P["intervals"]:
    a_, b_ = inc[f"P{I}"]["lost_bytes_uniform"]["median"], inc[f"B3_I{I}"]["lost_bytes_uniform"]["median"]
    say(6, b_ >= a_, f"I = E = {I}: lost legitimate bytes median RV {a_/1e6:.1f} MB, B3 {b_/1e6:.1f} MB")

ts = rv(60, 10080, 10080)["top_share"]
say(7, ts["top10pct"] >= 0.5, f"top 10 % of volumes hold {ts['top10pct']:.0%} of history (top 1 %: {ts['top1pct']:.0%}); largest {[v for v, _ in ts['top_vols'][:5]]}")

for I in P["intervals"]:
    p, h = sm(b3(I, 10080, "built")["primary_mirror_snap_bytes"]), sm(b1(I, 10080)["history_bytes"])
    say(8, 0 < p < h, f"I = {I}, T = 7 d: B3 primary snapshot bytes {p/1e12:.2f} TB, B1 history {h/1e12:.2f} TB")

for f in sys.argv[2:]:
    o = json.load(open(f)); t = f.split("ibm-")[-1].split(".")[0]
    x = [y for y in o["rv"] if y["sizes"] == "known" and y["E"] == 60 and y["T1"] == 1440 and y["T2"] == 1440][0]
    ra, rg = x["rados"]["history_bytes"]["mean"], x["rgw"]["history_bytes"]["mean"]
    ex = [y for y in o["b3"] if y["sizes"] == "known" and y["I"] == 60 and y["T"] == 1440]
    e = {y["variant"]: y["cost_ratio_mean"] for y in ex}
    say(9, rg <= ra * 1.000001 and e["rados_export"] > e["rgw"], f"IBM {t}: RV history rgw {rg/1e9:.3f} GB <= rados {ra/1e9:.3f} GB; B3 rados_export {e['rados_export']:.1f} > rgw {e['rgw']:.1f}")
print("\n".join(out))
