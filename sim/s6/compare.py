#!/usr/bin/env python3
"""compare.py DIR: the S6 run against the simulator. Writes DIR/compare.json, prints a summary.

Reads (from run_s6.py) replay.csv, state.json, placement.json, scan-rbd-osd<N>.jsonl (scripts/owrestore.py),
and prediction.json (this directory's, committed before the run). Three numbers per epoch and per copy, for records and bytes:
  predicted   from the trace, committed before the run
  simulated   from the logged issue times; the simulator is judged on this one: within 10 % of measured
  measured    from the disk scan; the copy is the OSD's rank in the PG: 0 primary, 1 retainer
A write is "at a boundary" if an epoch began between its issue and its completion, give or take SLACK:
the log cannot say which epoch it fell in, and the two copies may even differ. "simulated_late" puts those
writes into the later epoch. Every (object, epoch) is also compared one by one."""
import collections, json, os, sys
from s6model import E, NS, OBJ, per_epoch, read_log, simulate, total

HERE = os.path.dirname(os.path.abspath(__file__))
SLACK = 5_000_000                     # ns: clock skew between hosts (0.25 ms measured) and message delay
KEYS = ("records", "footprint", "d_bytes", "d_runs")


def jl(p):
    with open(p) as f:
        return [json.loads(l) for l in f if l.startswith("{")]


def diff(sim, meas):
    return None if not meas else round(100 * (sim - meas) / meas, 3)


def main(d, prediction=HERE + "/prediction.json"):
    st = json.load(open(d + "/state.json"))
    pl = json.load(open(d + "/placement.json"))         # object name -> [primary, retainer, third]
    pred = json.load(open(prediction))
    h, log = read_log(d + "/replay.csv")
    es = h["epoch_seconds"]
    ep = lambda t: t // (es * NS)
    e0 = ep(h["start_ns"])
    ops = [(i, o, n) for _, _, i, _, o, n, _ in log]
    sim = simulate(ops, ep)
    late = simulate([(c + SLACK, o, n) if ep(i - SLACK) != ep(c + SLACK) else (i, o, n) for _, _, i, c, o, n, _ in log], ep)
    edge = [x for x in log if ep(x[2] - SLACK) != ep(x[3] + SLACK)]
    unsure = {(e, x) for _, _, i, c, o, n, _ in edge for e in range(ep(i - SLACK), ep(c + SLACK) + 1)
              for x in range(o // OBJ, (o + n - 1) // OBJ + 1)}

    pre = st["prefill"]["block_name_prefix"] + "."
    got, stray, problems = [{}, {}], [], []
    before = collections.Counter()
    osds = st["osds"]
    for osd in osds:
        rows = jl("%s/scan-rbd-osd%d.jsonl" % (d, osd))
        if not any(r["kind"] == "meta" for r in rows):
            problems.append("osd.%d: incomplete scan" % osd)
        for r in rows:
            if r["kind"] != "record" or not r["name"].startswith(pre):
                continue
            if r["epoch"] < e0:
                before["records"] += 1
                before["created_in_the_epoch"] += not r["existed0"]
                before["footprint"] += r["d_footprint"]
                continue
            act = pl[r["name"]]
            key = (r["epoch"], int(r["name"][len(pre):], 16))
            if osd not in act[:2] or key in got[act.index(osd)]:
                stray.append([osd, r["name"], r["epoch"]])
                continue
            got[act.index(osd)][key] = {"d_bytes": r["d_bytes"], "footprint": r["d_footprint"], "d_runs": r["d_runs"]}
            if r["h_bytes"] or r["c_bytes"] or r["s_bytes"] or not r["existed0"] or r.get("read_ok") is False or r.get("omap_anomalies"):
                problems.append({k: r.get(k) for k in ("osd", "name", "epoch", "existed0", "d_bytes", "h_bytes", "c_bytes", "s_bytes", "read_ok", "error")})

    es_, el = per_epoch(sim), per_epoch(late)
    pe = {int(k): v for k, v in pred["epochs"].items()}
    out = {"epochs": [], "per_copy": {}, "objects": {}}
    zero = dict.fromkeys(KEYS, 0)
    meas = [per_epoch(g) for g in got]
    edges = collections.Counter(e for e, _ in {(e, x[0]) for x in edge for e in (ep(x[2] - SLACK), ep(x[3] + SLACK))})
    for e in sorted(set(es_) | set(meas[0]) | set(meas[1]) | {e0 + k for k in pe}):
        out["epochs"].append({"epoch": e, "index": e - e0, "writes_at_its_boundaries": edges[e],
                              "predicted": {k: pe.get(e - e0, zero)[k] for k in KEYS}, "simulated": dict(es_.get(e, zero)),
                              "simulated_late": dict(el.get(e, zero)),
                              "primary": dict(meas[0].get(e, zero)), "retainer": dict(meas[1].get(e, zero))})
    ts = total(es_) if es_ else zero
    for r, name in enumerate(("primary", "retainer")):
        m = total(meas[r])
        out["per_copy"][name] = {"measured": m, "simulated": ts, "simulated_late": total(el), "predicted": pred["per_copy"],
                                 "simulated_vs_measured_pct": {k: diff(ts[k], m[k]) for k in KEYS},
                                 "predicted_vs_measured_pct": {k: diff(pred["per_copy"][k], m[k]) for k in KEYS}}
        g = got[r]
        ks = set(g) | set(sim)
        bad = sorted(k for k in ks if g.get(k) != sim.get(k))
        out["objects"][name] = {"object_epochs": len(ks), "identical": len(ks) - len(bad),
                                "differ_at_a_boundary": sum(k in unsure for k in bad),
                                "differ_otherwise": sum(k not in unsure for k in bad),
                                "missing_on_disk": len(set(sim) - set(g)), "not_simulated": len(set(g) - set(sim)),
                                "sample": [{"key": k, "measured": g.get(k), "simulated": sim.get(k)} for k in bad if k not in unsure][:10]}
    worst = [abs(v["simulated_vs_measured_pct"][k]) if v["simulated_vs_measured_pct"][k] is not None else 1e9
             for v in out["per_copy"].values() for k in ("records", "footprint")]
    lag = [(x[2] - x[1]) / 1e6 for x in log]
    out.update(writes=len(log), write_errors=sum(x[6] < 0 for x in log), writes_at_a_boundary=len(edge),
               writes_issued_in_another_epoch_than_scheduled=sum(ep(x[1]) != ep(x[2]) for x in log),
               max_behind_ms=max(lag), records_before_the_replay=dict(before), records_on_the_wrong_osd=stray[:20],
               wrong_osd_count=len(stray), problems=problems[:20], problem_count=len(problems),
               placement_changed=st.get("placement_changed"))
    out["valid"] = not (out["write_errors"] or stray or problems or st.get("placement_changed") or len(log) != pred["writes"])
    out["within_10_pct"] = max(worst) <= 10
    json.dump(out, open(d + "/compare.json", "w"), indent=1)

    print("%-6s %8s | %23s | %23s | %23s | %23s" % ("epoch", "boundary", "predicted", "simulated", "primary", "retainer"))
    row = lambda x: "%7d rec %8.1f MiB" % (x["records"], x["footprint"] / 2**20)
    for x in out["epochs"]:
        print("%-6d %8d | %s | %s | %s | %s" % (x["index"], x["writes_at_its_boundaries"], *(row(x[k]) for k in ("predicted", "simulated", "primary", "retainer"))))
    for n, v in out["per_copy"].items():
        print("%s: simulated vs measured, records %s %%, bytes %s %%; from the trace alone: %s %%, %s %%" % (
            n, *(v[w][k] for w in ("simulated_vs_measured_pct", "predicted_vs_measured_pct") for k in ("records", "footprint"))))
        o = out["objects"][n]
        print("  (object, epoch) pairs: %(identical)d of %(object_epochs)d identical, %(differ_at_a_boundary)d differ at a boundary, %(differ_otherwise)d otherwise" % o)
    print("run valid: %s; within 10 %%: %s" % (out["valid"], out["within_10_pct"]))
    return 0 if out["valid"] and out["within_10_pct"] else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
