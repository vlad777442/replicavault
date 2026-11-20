#!/usr/bin/env python3
"""Re-evaluate an r08 run from its kept scans with the corrected checks (r08-stray.sh as of
11-19), without touching the run's own result file:

- rule at s0: every stray entry of X for T has rv.stray_lost=1, and no stray entry on any
  other OSD has it; X's strays of its other PGs may carry 1 (x_other_lost1, reported);
- s1: check_s1 (rcexpiry, with the chain rule) passes, and every stray_lost=1 entry of s0
  is still there (x_T_lost1 and x_other_lost1 unchanged);
- s2: check_s2 passes and nothing is left.
--lost-at T (the `osd lost` time from the MON audit log, ISO with offset; 11-20): also the
per-entry decision, strictly, for every stray entry at s0 on every OSD: rv.stray_lost is 1
iff the entry is on X and was vaulted (rv.vaulted_at) after T. Every PG of X was last
updated before X was marked lost (X was down), so after T the rule gives 1 for all of
them, and before T, 0.

  r08recheck.py RESULT.json LOGDIR OUT.json [--lost-at T]
"""
import datetime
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


def decisions(logdir, tag, X, lost_at):
    t = datetime.datetime.fromisoformat(lost_at)
    r = {"entries": 0, "mismatch": 0, "examples": []}
    for f in sorted(glob.glob(os.path.join(logdir, "scan-%s-*.jsonl" % tag))):
        for l in open(f):
            x = json.loads(l)
            rv = x.get("rv") or {}
            if not x.get("vname", "").startswith("rv1_"):
                continue
            if not (rv.get("rv.kind") == "stray" or rv.get("rv.path") == "pgremove"):
                continue
            r["entries"] += 1
            want = "1" if str(x["osd"]) == X and datetime.datetime.fromisoformat(rv["rv.vaulted_at"]) > t else "0"
            if rv.get("rv.stray_lost") != want:
                r["mismatch"] += 1
                if len(r["examples"]) < 10:
                    r["examples"].append({"osd": x["osd"], "vname": x["vname"], "want": want,
                                          "rv.stray_lost": rv.get("rv.stray_lost"), "rv.vaulted_at": rv.get("rv.vaulted_at")})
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
    lost_at = sys.argv[5] if len(sys.argv) > 5 and sys.argv[4] == "--lost-at" else None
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
    if lost_at:
        r["lost_at"] = lost_at
        r["decision_s0"] = decisions(logdir, "s0-%d" % run["run"], X, lost_at)
        r["pass"] = r["pass"] and r["decision_s0"]["mismatch"] == 0
    json.dump(r, open(out, "w"), indent=1)
    print(json.dumps({k: r[k] for k in ("pass", "made", "rule_s0", "lost_held_s1", "check_s1", "check_s2",
                                         "items_s2", "decision_s0") if k in r}))
    sys.exit(0 if r["pass"] else 1)


if __name__ == "__main__":
    main()
