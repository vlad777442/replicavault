#!/usr/bin/env python3
"""Finish an E4 vanilla run whose driver (e4.py) died while its load, B1 and B3 kept running.
sudo -E env ... python3 e4-resume.py --out DIR

Restarts the sampler at once (appending to samples.jsonl.gz), waits for the traces to end by themselves,
then does what e4.py's main() does after them. The time without samples, and what cannot be known because
the traces are no longer this process's children (their exit codes), are recorded under "driver_gap".
"""
import argparse
import gzip
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import e4  # noqa: E402
from e4 import e1, e2, ev, sh, cj, RUN, CEPH, B1, B3, UNIT, IMG, MAX_LATE  # noqa: E402


def alive(pool):
    want = [b"run", b"--image", (pool + "/" + IMG).encode()]
    for p in filter(str.isdigit, os.listdir("/proc")):
        try:
            a = open("/proc/%s/cmdline" % p, "rb").read().split(b"\0")
        except OSError:
            continue
        if any(x.endswith(b"e4trace.py") for x in a) and any(a[i:i + 3] == want for i in range(len(a))):
            return True
    return False


def last_line(path):
    return json.loads(open(path).read().strip().split("\n")[-1])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    a.out = os.path.abspath(a.out)
    old = json.load(open(os.path.join(a.out, "run.json")))
    if old["system"] != "vanilla" or old.get("ended") or old.get("driver_gap"):
        raise SystemExit("not an unfinished vanilla run")
    if sh([CEPH, "fsid"]).stdout.strip() != e1.state_get("fsid"):
        raise SystemExit("the running cluster is not the state file's")
    RUN.update(old)
    pools = RUN["pools"]
    dead = [p for p in pools if not alive(p)]
    if dead:
        raise SystemExit("no running trace for %s" % dead)
    ids = {p["pool_name"]: p["pool_id"] for p in cj("osd", "pool", "ls", "detail") if p["pool_name"] in pools}
    if set(ids) != set(pools):
        raise SystemExit("pools missing: %s" % (set(pools) - set(ids)))
    path = os.path.join(a.out, "samples.jsonl.gz")
    with gzip.open(path, "rt") as f:
        before = json.loads(f.read().strip().split("\n")[-1])["t"]
    smp = e4.Sampler(path, ids, False, True, 60)
    smp.start()
    RUN["driver_gap"] = {"last_sample_before": before, "resumed": time.time(),
                         "why": "e4.py was killed by its operator's attempt to pause the launcher; load, B1 and B3 kept running",
                         "not_known": "exit codes of the trace processes; judged by their own end line",
                         "osd_up_from_at_resume": {o["osd"]: o["up_from"] for o in cj("osd", "dump")["osds"]}}
    e1.save()
    ev("driver_resumed", gap_s=round(time.time() - before))
    ref = json.load(open(e4.LAYOUT))["acting"]
    acting = {k.split(".")[1]: v for k, v in ref.items() if k.startswith("bench-rbd.")}
    try:
        while any(alive(p) for p in pools):
            if time.time() > RUN["t0"] + RUN["trace_seconds"] + 1800:
                raise RuntimeError("traces still running 30 min after their end")
            time.sleep(5)
        res = {}
        for p in pools:
            r = last_line(os.path.join(a.out, "trace-%s.jsonl" % p))
            r["ok"] = r.get("end") is True and not r["errors"] and r["worst_late_s"] <= MAX_LATE
            res[p] = r
        RUN["traces"] = res
        ev("trace_done", ok={p: r["ok"] for p, r in res.items()}, worst_late_s={p: r.get("worst_late_s") for p, r in res.items()})
        ev("measured_until")
    finally:
        smp.stop()
        sh(["systemctl", "stop", UNIT], check=False)
        RUN["b1_log"], RUN["b3_log"] = e4.b1_log(RUN["started"]), e4.checkpoints()
        e1.node5("systemctl stop b3-scheduler rv-ceph@rbd-mirror.node5", check=False)
        e1.save()
    RUN["sample_errors"], RUN["min_osds_up"] = smp.errors, smp.min_up
    RUN["driver_gap"]["osd_up_from_at_end"] = {o["osd"]: o["up_from"] for o in cj("osd", "dump")["osds"]}
    e4.check_placement(pools, acting)
    RUN["crashes"] = sh([CEPH, "crash", "ls", "-f", "json"], check=False).stdout[-4000:]
    for p in B3:
        sh([e1.RBD, "mirror", "image", "disable", p + "/" + IMG], check=False)
    for p in B1:
        sh([e1.RBD, "snap", "purge", p + "/" + IMG])
    time.sleep(30)
    t = time.time()
    while any("snaptrim" in x["state"] for x in cj("pg", "dump", "pgs_brief")["pg_stats"]) and time.time() < t + 4 * 3600:
        time.sleep(30)
    ev("snapshots_removed", seconds=round(time.time() - t))
    RUN["final_fsck"] = e2.fsck_all()
    g = RUN["driver_gap"]
    RUN["valid"] = (all(r["ok"] for r in RUN["traces"].values()) and smp.min_up == 8 and RUN["final_fsck"]["all_clean"]
                    and g["osd_up_from_at_resume"] == g["osd_up_from_at_end"])
    RUN["ended"] = time.time()
    ev("final_fsck", all_clean=RUN["final_fsck"]["all_clean"])
    print("E4 DONE vanilla valid=%s" % RUN["valid"], flush=True)


if __name__ == "__main__":
    main()
