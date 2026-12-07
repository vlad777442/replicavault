#!/usr/bin/env python3
"""Aggregate the P0 runs (results/eval/p0/<cell>-r<n>/run.json) into summary.json and a
markdown table on stdout.

Restore times: p0.py runs the restores one after another (B1, then RV, then B3, which first
waits for its next sync cycle to show the checkpoint survives it), and its verdict measures
times from the incident's end. So the verdict's B3 time contains RV's restore and that wait.
Here each system's own duration is reported too: begin of its restore -> first usable image,
and -> verified completion.

Measured recovery-point age: incident start minus the source time of the restored state.
B1: the snapshot time; B3: the checkpoint's source time; RV: the holders' epoch starts (the
range over the holders of the image's objects; with W-in the restored image matches no
single manifest, and its age is reported for the range only).
"""
import glob
import hashlib
import json
import os
import re
import statistics
import sys

ARGS = [a for a in sys.argv[1:] if not a.startswith("--")]
D = ARGS[0] if ARGS else os.path.join(os.path.dirname(__file__), "..", "..", "results", "eval", "p0")
CELLS = ["F-I1-Wout", "F-I2-Wout", "S-I1-Wout", "S-I2-Wout", "S-I1-Win", "S-I2-Win",
         "S-I1-Wpost", "S-I2-Wpost", "S-I1-Wpre"]


def per_run(path):
    r = json.load(open(path))
    v = r.get("verdict")
    if not v:
        return None
    inc = r["incident"]["start"]
    rs = r["restore"]
    own = {}
    for s in ("b1", "rv", "b3"):
        x = rs.get(s, {})
        if x.get("begin") and x.get("first_usable"):
            own[s] = {"usable_s": x["first_usable"] - x["begin"],
                      "verified_s": x["verified"] - x["begin"] if x.get("verified") else None}
    starts = v.get("epoch_starts_wall", {})
    rp = {"b1": inc - rs["b1"]["source_time"] if rs.get("b1", {}).get("source_time") else None,
          "b3": inc - rs["b3"]["checkpoint"]["source_time"] if rs.get("b3", {}).get("checkpoint") else None,
          "rv_min": inc - max(starts.values()) if starts else None,
          "rv_max": inc - min(starts.values()) if starts else None}
    w = r["write"]
    return {
        "cell": r["cell"], "run": int(r["run"]), "pass": v["pass"], "stop_rule": v["stop_rule"],
        "G": v["G"], "G_records": v.get("G_records"), "expected": v.get("expected"), "matches": {k: c["files_match"] for k, c in v["checks"].items()},
        "object_matches": {k: c["objects_match"] for k, c in v["checks"].items()},
        "object_counts": {k: c["object_counts"] for k, c in v["checks"].items()},
        "opens_fsck": {k: (c["opens"], c["fsck_clean"]) for k, c in v["checks"].items()},
        "c2": {k: v["criterion2_per_object"][k] for k in ("primary", "retainer")},
        "legit_write_survived": v["legit_write_survived"],
        "write_vs_starts": v.get("write_vs_starts"),
        "own_times": own, "verdict_times": v["times"], "rp_age_s": rp,
        "write_to_incident_s": inc - w["acked"],
        "rv_osd_down_s": rs.get("rv", {}).get("osd_down_s"),
        "acting_changed": v.get("acting_changed"),
        "i2_condition_held": v.get("i2_condition_held"),
        "c4_b3_after_next_cycle": v.get("c4_b3_after_next_cycle"),
        "b3_checkpoint": rs.get("b3", {}).get("checkpoint", {}).get("checkpoint"),
    }


def med(xs):
    xs = [x for x in xs if x is not None]
    return (statistics.median(xs), min(xs), max(xs)) if xs else None


def fmt(m, p=0):
    return "—" if m is None else ("%.*f [%.*f–%.*f]" % (p, m[0], p, m[1], p, m[2]))


def manifests(run_dirs):
    """rv/dump.sha256 per run: the dumped objects are kept on disk, not in git."""
    for d in run_dirs:
        root = os.path.join(d, "rv", "dump")
        if not os.path.isdir(root):
            continue
        lines = []
        for dp, _, fs in os.walk(root):
            for f in sorted(fs):
                fp = os.path.join(dp, f)
                h = hashlib.sha256(open(fp, "rb").read()).hexdigest()
                lines.append("%s  %s  %d" % (h, os.path.relpath(fp, root), os.path.getsize(fp)))
        with open(os.path.join(d, "rv", "dump.sha256"), "w") as f:
            f.write("# sha256  path  bytes (rv/dump is on node0's disk only, not in git)\n")
            f.write("\n".join(sorted(lines, key=lambda l: l.split()[1])) + "\n")


def main():
    runs = []
    for p in sorted(glob.glob(os.path.join(D, "*-r[0-9]*", "run.json"))):
        if not re.search(r"/[FS]-I[12]-W(in|out|post|pre)-r\d+/run\.json$", p):
            continue
        if "--manifests" in sys.argv:
            manifests([os.path.dirname(p)])
        x = per_run(p)
        if x:
            runs.append(x)
    cells = {}
    for c in CELLS:
        rr = [x for x in runs if x["cell"] == c]
        if not rr:
            continue
        cells[c] = {
            "runs": len(rr), "pass": sum(x["pass"] for x in rr), "stop_rule": sum(x["stop_rule"] for x in rr),
            "G_s": med([x["G"] for x in rr]),
            "G_records_s": med([x["G_records"] for x in rr]),
            "matches": {s: sorted({"+".join(x["matches"][s]) or "neither" for x in rr}) for s in ("rv", "rvr", "b1", "b3")},
            "c2_ok": [x["c2"]["primary"]["ok"] for x in rr] + [x["c2"]["retainer"]["ok"] for x in rr],
            "c2_wrong": sum(x["c2"][k]["wrong"] + x["c2"][k]["ambiguous"] for x in rr for k in ("primary", "retainer")),
            "legit_write_survived": {s: sum(x["legit_write_survived"][s] for x in rr) for s in ("rv", "b1", "b3")},
            "own_usable_s": {s: med([x["own_times"].get(s, {}).get("usable_s") for x in rr]) for s in ("b1", "rv", "b3")},
            "own_verified_s": {s: med([x["own_times"].get(s, {}).get("verified_s") for x in rr]) for s in ("b1", "rv", "b3")},
            "rv_usable_excl_fsck_from_incident_s": med([x["verdict_times"]["rv"].get("first_usable_s_excl_fsck") for x in rr]),
            "rv_fsck_s": med([x["verdict_times"]["rv"].get("fsck_s_included") for x in rr]),
            "rp_age_s": {k: med([x["rp_age_s"][k] for x in rr]) for k in ("b1", "b3", "rv_min", "rv_max")},
            "rv_osd_down_max_s": med([max(x["rv_osd_down_s"].values()) for x in rr if x["rv_osd_down_s"]]),
            "acting_changed": sum(bool(x["acting_changed"]) for x in rr),
        }
    out = {"runs": runs, "cells": cells}
    with open(os.path.join(D, "summary.json"), "w") as f:
        json.dump(out, f, indent=1, sort_keys=True)
    print("| cell | runs | pass | G (s) | RV | RV retainers | B1 | B3 | legit write kept RV/B1/B3 |")
    print("|---|---|---|---|---|---|---|---|---|")
    for c, s in cells.items():
        m = s["matches"]
        lw = s["legit_write_survived"]
        print("| %s | %d | %d | %s | %s | %s | %s | %s | %d/%d/%d |" % (
            c, s["runs"], s["pass"], fmt(s["G_s"], 1), ",".join(m["rv"]), ",".join(m["rvr"]),
            ",".join(m["b1"]), ",".join(m["b3"]), lw["rv"], lw["b1"], lw["b3"]))
    print()
    print("| cell | B1 own usable (s) | RV own usable (s) | RV fsck (s) | B3 own usable (s) | RP age B1 (s) | RP age B3 (s) | RP age RV (s, holders) | RV max OSD down (s) |")
    print("|---|---|---|---|---|---|---|---|---|")
    for c, s in cells.items():
        u, a = s["own_usable_s"], s["rp_age_s"]
        print("| %s | %s | %s | %s | %s | %s | %s | %s – %s | %s |" % (
            c, fmt(u["b1"], 1), fmt(u["rv"]), fmt(s["rv_fsck_s"]), fmt(u["b3"], 1), fmt(a["b1"]), fmt(a["b3"]),
            fmt(a["rv_min"]), fmt(a["rv_max"]), fmt(s["rv_osd_down_max_s"])))


if __name__ == "__main__":
    main()
