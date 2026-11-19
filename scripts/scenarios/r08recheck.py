#!/usr/bin/env python3
"""Re-evaluate an r08 run from its kept scans with the corrected checks (r08-stray.sh as of
11-19), without touching the run's own result file:

- rule at s0: every stray entry of X for T has rv.stray_lost=1, and no stray entry on any
  other OSD has it; X's strays of its other PGs may carry 1 (x_other_lost1, reported);
- s1: check_s1 (rcexpiry, with the chain rule) passes, and every stray_lost=1 entry of s0
  is still there (x_T_lost1 and x_other_lost1 unchanged);
- s2: check_s2 passes and nothing is left.

  r08recheck.py RESULT.json LOGDIR OUT.json
"""
import glob
import json
import os
import sys


def strays(logdir, tag, T, X):
    r = {"x_T_lost1": 0, "x_T_lost0": 0, "x_other_lost1": 0, "other_lost1": 0, "other_lost0": 0,
         "no_attr": 0, "x_T_total": 0}
    for f in sorted(glob.glob(os.path.join(logdir, "scan-%s-*.jsonl" % tag))):
        for l in open(f):
            x = json.loads(l)
            rv = x.get("rv") or {}
            if not x.get("vname", "").startswith("rv1_"):
                continue
            if not (rv.get("rv.kind") == "stray" or rv.get("rv.path") == "pgremove"):
                continue
            xt = str(x["osd"]) == X and rv.get("rv.pgid") == T
            if xt:
                r["x_T_total"] += 1
            lost = rv.get("rv.stray_lost")
            if lost is None:
                r["no_attr"] += 1
            elif not xt and str(x["osd"]) == X and lost == "1":
                r["x_other_lost1"] += 1
            else:
                r[("x_T_" if xt else "other_") + "lost" + lost] += 1
    return r


def items(logdir, tag):
    n = 0
    for f in glob.glob(os.path.join(logdir, "scan-%s-*.jsonl" % tag)):
        for l in open(f):
            x = json.loads(l)
            k = x.get("kind")
            if (k is None and "vname" in x and not x["vname"].startswith("rvctl_")) or \
                    k in ("retired_object", "retired_collection"):
                n += 1
    return n


def main():
    res, logdir, out = sys.argv[1:4]
    orig = json.load(open(res))
    run = orig["runs"][0]
    g = run["notes"]["g06"]
    T, X = g["pgid"], str(g["lost_osd"])
    s0, s1, s2 = (strays(logdir, "%s-%d" % (t, run["run"]), T, X) for t in ("s0", "s1", "s2"))
    made = s0["x_T_total"] > 0 and (s0["other_lost0"] + s0["no_attr"]) > 0
    rule = (s0["x_T_lost1"] == s0["x_T_total"] and s0["x_T_lost0"] == 0 and s0["other_lost1"] == 0
            and s0["no_attr"] == 0)
    hold = s1["x_T_lost1"] == s0["x_T_lost1"] and s1["x_other_lost1"] == s0["x_other_lost1"]
    items2 = items(logdir, "s2-%d" % run["run"])
    r = {"recheck_of": os.path.basename(res), "original_pass": run["pass"],
         "checks": "r08-stray.sh as of 11-19 (622ce80, 6995b7d): X's other lost strays apart; s1 by rcexpiry",
         "target": {"pgid": T, "lost_osd": int(X)}, "strays_s0": s0, "strays_s1": s1, "strays_s2": s2,
         "made": made, "rule_s0": rule, "lost_held_s1": hold,
         "check_s1": run["check_s1"]["pass"], "check_s2": run["check_s2"]["pass"],
         "items_s0": run["items_s0"], "items_s2": items2}
    r["pass"] = made and rule and r["check_s1"] and hold and r["check_s2"] and items2 == 0
    json.dump(r, open(out, "w"), indent=1)
    print(json.dumps({k: r[k] for k in ("pass", "made", "rule_s0", "lost_held_s1", "check_s1", "check_s2",
                                         "items_s2")}))
    sys.exit(0 if r["pass"] else 1)


if __name__ == "__main__":
    main()
