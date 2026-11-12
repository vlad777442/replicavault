#!/usr/bin/env python3
"""Tables for results/ow/OW_REPORT.md from the overwrite-retention result files.

  owsummary.py results/ow/<file>.json ...      markdown on stdout

Per file and run: Q3 (objects restored from both / one / neither of primary and
retainer, per epoch), Q2 (retained bytes as the records' 4 KiB-rounded footprint,
summed over OSDs, against the bound and the client's unique bytes; per-object overs),
planerr, fsck, epoch fit, path shares from the OSDs' rv_* counters (report only),
records, meta collection objects, OSD startup.

o06: Q3 is also given restricted to the run's own objects (prefix o06-r<run>-). Runs
2-5 of results/ow/o06-20261111T120129.json counted earlier runs' objects as created in
the epoch (whole-pool manifest after, run-only manifest before; fixed in 219689f).
"""
import json
import sys

MiB = 1 << 20


def shares(c):
    g = lambda k: sum(v.get(k, 0) for v in c.values())
    rel, cp, ip = g("rv_release_bytes"), g("rv_copy_bytes"), g("rv_inplace_bytes")
    t = rel + cp + ip
    if not t:
        return "–"
    return "%.1f / %.1f / %.1f" % (100 * rel / t, 100 * cp / t, 100 * ip / t)


def q3_text(q, own=None):
    if own is not None:
        failed = [n for n in q.get("failed_names", []) if n.startswith(own)]
        n_own = q["objects"] - sum(1 for n in q.get("failed_names", []) if not n.startswith(own))
        return "%d/%d (own objects; %d earlier-run objects excluded)" % (
            n_own - len(failed), n_own, q["objects"] - n_own)
    s = "%d/%d" % (q["both"], q["objects"])
    if q["primary_only"] + q["retainer_only"]:
        s += ", %d one only" % (q["primary_only"] + q["retainer_only"])
    if q["neither"]:
        s += ", %d neither" % q["neither"]
    return s


def main():
    rows = []
    for path in sys.argv[1:]:
        r = json.load(open(path))
        name = path.rsplit("/", 1)[-1]
        for run in r["runs"]:
            for tag, e in run["epochs"].items():
                q2, q3 = e["q2"], e["q3"]
                tot = lambda k: sum(p[k] for p in q2["osds"].values())
                own = None
                if r["scenario"] == "o06" and run["run"] > 1:
                    own = "o06-r%d-" % run["run"]
                rows.append({
                    "file": name, "scen": r["scenario"], "mode": r["mode"], "git": r["ceph_git"][:7],
                    "run": run["run"], "tag": tag, "setting": run["params"].get("setting", ""),
                    "q3": q3_text(q3, own), "q3_pass": run["q3_pass"],
                    "fp": tot("d_footprint") / MiB if q2["osds"] else 0,
                    "bound": tot("bound") / MiB if q2["osds"] else 0,
                    "uniq": q2["unique_first_changed_total"] / MiB,
                    "over": q2.get("n_over", 0), "q2": run["q2_pass"],
                    "records": tot("records") if q2["osds"] else 0,
                    "meta": max((m["meta_objects"] for m in e["meta"].values()), default=0),
                    "planerr": run.get("planerr"), "fsck": run.get("fsck_pass"),
                    "fit": run.get("epoch_fit", True), "shares": shares(run.get("counters", {})),
                    "startup": max(run.get("startup_s", {}).values(), default=0),
                    "deep": r["batch_deep_fsck"].get("pass"),
                })
    print("| file | build | run/epoch | setting | Q3 both/total | Q2 retained / bound / unique (MiB, all OSDs) | objects over | records | planerr | fsck | deep | fit | zero-copy/copy/inplace % |")
    print("|---|---|---|---|---|---|---|---|---|---|---|---|---|")
    for x in rows:
        print("| %s | %s %s | %d/%s | %s | %s | %.1f / %.1f / %.1f | %d | %d | %s | %s | %s | %s | %s |" % (
            x["file"], x["mode"], x["git"], x["run"], x["tag"], x["setting"], x["q3"],
            x["fp"], x["bound"], x["uniq"], x["over"], x["records"], x["planerr"], x["fsck"],
            x["deep"], x["fit"], x["shares"]))


if __name__ == "__main__":
    main()
