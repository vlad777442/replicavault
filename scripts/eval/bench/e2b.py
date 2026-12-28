#!/usr/bin/env python3
"""E2's B1 rows on RBD and their matched vanilla control, config A (notes/eval/e2-protocol.md, "B1 rows on RBD").
Run on node0: sudo -E env PATH PYTHONPATH LD_LIBRARY_PATH python3 e2b.py --system b1-15m --out DIR

  --system b1-15m|b1-1h   vanilla build; an RBD snapshot every interval, the last 2 h of them kept
           vanilla-long   the same, without snapshots: conditioning and run length of b1-15m
  --runs N                per workload (default 5)
  --resume                continue on the cluster as it is (finished runs are skipped)
  --smoke                 2 GiB image, 30 s interval, 1 run: tests the driver, not a measurement

New cluster with E2's PG layout, 100 GiB image filled, then unmeasured random writes until the
oldest snapshot is due for trimming, so every measured run contains creation and trimming.
Each run lasts two full intervals and (B1) must hold at least one snapshot and one trim, none failed.
"""
import argparse
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import e2  # noqa: E402
from e2 import e1, bench, ev, sh, cj, RUN, CEPH, BASE  # noqa: E402

INTERVAL = {"b1-15m": 900, "b1-1h": 3600, "vanilla-long": 900}
HORIZON = 7200                       # RV's window: B1 keeps as much history (e1.py, "matched horizon")
WORKLOADS = ("rbd-randwrite-4k", "rbd-mix-4k")
IMAGE, UNIT = "bench-rbd/bench", "e2-b1"


def b1_events(t0, t1):
    out = {"snap": [], "trim": [], "failed": []}
    for line in open(e1.B1_LOG):
        r = json.loads(line)
        if t0 <= r["t"] <= t1 and r.get("target") == IMAGE and r["op"] in ("snap", "trim"):
            out[r["op"] if r["ok"] else "failed"].append(r)
    return out


def start_b1(interval, keep):
    with open(e1.B1_CONF, "w") as f:
        json.dump({"rbd": [{"image": IMAGE, "interval": interval, "keep": keep}]}, f)
    env = ["--setenv=%s=%s" % (k, os.environ.get(k, "")) for k in ("PATH", "PYTHONPATH", "LD_LIBRARY_PATH")]
    sh(["systemd-run", "--unit", UNIT, "--collect"] + env +
       [sys.executable, os.path.join(BASE, "b1-snapshots.py"), "run"])
    ev("b1_started", interval=interval, keep=keep)


def drop_snaps():
    """after the last run: a deep fsck reads every snapshot's clones (25 h with 8 of them, b1-15m)"""
    t0 = time.time()
    sh([e1.RBD, "snap", "purge", IMAGE])
    time.sleep(30)                       # let the trims reach the PGs
    while any("snaptrim" in x["state"] for x in cj("pg", "dump", "pgs_brief")["pg_stats"]):
        if time.time() > t0 + 4 * 3600:
            ev("trim_not_finished", seconds=time.time() - t0)      # the fsck then reads what is left
            return
        time.sleep(30)
    ev("snapshots_removed", seconds=time.time() - t0)


def run_one(a, w, k, interval):
    path = os.path.join(a.out, "%s-%s-run%d.json" % (a.system, w, k))
    if a.resume and os.path.exists(path):
        return
    for attempt in (1, 2):
        r = bench("run", "--workload", w, "--system", a.system, "--run", k, "--out", a.out, "--warmup", 5 if a.smoke else 30,
                  "--runtime", 2 * interval, "--settle-max", 20 if a.smoke else 300, "--fio-log",
                  check=False, timeout=2 * interval + 1800)
        j = json.load(open(path)) if os.path.exists(path) else {}
        res = j.get("result") or {}
        b1 = {}
        if j:
            end = j["meta"]["wall_end"]
            b1 = b1_events(end - 2 * interval, end)
            j["b1"] = b1
            with open(path + ".tmp", "w") as f:
                json.dump(j, f, indent=1)
            os.replace(path + ".tmp", path)
        ok = r.returncode == 0 and res.get("ops_per_s", 0) > 0 and j["meta"]["osds_up"] == 8 \
            and not (res.get("fio") or {}).get("error") and not b1["failed"] \
            and (bool(b1["snap"] and b1["trim"]) if a.system.startswith("b1") else not (b1["snap"] or b1["trim"]))
        ev("run", workload=w, k=k, ok=ok, ops_s=round(res.get("ops_per_s", 0), 1), p99=(res.get("lat_ms") or {}).get("p99"),
           dev_mb=round(j.get("device_bytes_written_total", 0) / 1e6), snaps=len(b1.get("snap", [])),
           trims=len(b1.get("trim", [])), snap_failed=len(b1.get("failed", [])), health=j.get("health_after"))
        if ok:
            return
        if os.path.exists(path):
            os.replace(path, path[:-5] + "-failed%d-%d.json" % (attempt, time.time()))
        if attempt == 2:
            raise RuntimeError("%s run %d failed twice: %s" % (w, k, (r.stdout + r.stderr)[-500:]))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--system", required=True, choices=sorted(INTERVAL))
    ap.add_argument("--out", required=True)
    ap.add_argument("--runs", type=int, default=5)
    ap.add_argument("--resume", action="store_true")
    ap.add_argument("--smoke", action="store_true")
    a = ap.parse_args()
    a.out = os.path.abspath(a.out)
    interval = 30 if a.smoke else INTERVAL[a.system]
    keep = 2 if a.smoke else HORIZON // interval
    rj = os.path.join(a.out, "run.json")
    if os.path.exists(rj) and not a.resume:
        raise SystemExit("%s has results: --resume, or another directory" % a.out)
    os.makedirs(a.out, exist_ok=True)
    if a.resume:
        RUN.update(json.load(open(rj)))
        if e1.state_get("fsid") != RUN["cluster"]["state"]["fsid"]:
            raise SystemExit("the running cluster is not this leg's")
        if a.system.startswith("b1") and sh(["systemctl", "is-active", UNIT], check=False).returncode:
            raise SystemExit("the snapshot service is not running")
    else:
        RUN.update({"dir": a.out, "experiment": "E2-long", "system": a.system, "smoke": a.smoke, "started": time.time(),
                    "interval": interval, "keep": keep, "repo_commit":
                    sh(["git", "-C", e1.REPO, "rev-parse", "HEAD"], check=False, user=True).stdout.strip()})
        if not sh(["systemctl", "is-active", UNIT], check=False).returncode:
            raise SystemExit("an earlier %s service is still running" % UNIT)
        e2.deploy("vanilla", fresh=True, layout=os.path.join(e1.REPO, "results/eval/e2/A/layout.json"))
        t0 = time.time()
        bench("prep", "--workload", "rbd-randwrite-4k", "--image-size", "2G" if a.smoke else "100G")
        ev("image_filled", seconds=time.time() - t0)
        e2.record()
        if a.system.startswith("b1"):
            start_b1(interval, keep)
        # not measured: writes until the first trim is due, plus a minute
        secs = keep * interval + 60
        cond = os.path.join(a.out, "conditioning")
        bench("run", "--workload", "rbd-randwrite-4k", "--system", a.system, "--run", 0, "--out", cond,
              "--warmup", 0, "--runtime", secs, "--settle-max", 20, timeout=secs + 1800)
        ev("conditioned", seconds=secs)
    try:
        for k in range(1, (1 if a.smoke else a.runs) + 1):
            for w in WORKLOADS:
                run_one(a, w, k, interval)
            RUN.setdefault("df", {})[str(k)] = {"df": cj("df"), "osd_df": cj("osd", "df"),
                                                "snaps": json.loads(sh([e1.RBD, "snap", "ls", IMAGE, "--format", "json"]).stdout)}
            ev("round_done", k=k, health=sh([CEPH, "health"], quiet=True).stdout.strip())
    except BaseException:
        e1.save()
        raise                        # the service keeps running, so --resume continues the same schedule
    if a.system.startswith("b1"):
        sh(["systemctl", "stop", UNIT])
    RUN["b1_log"] = b1_events(RUN["started"], time.time())
    if a.system.startswith("b1"):
        e1.save()
        drop_snaps()
    RUN["layout_at_end"] = e2.pg_layout()
    RUN["crashes"] = sh([CEPH, "crash", "ls", "-f", "json"], check=False).stdout[-2000:]
    RUN["final_fsck"] = e2.fsck_all()
    ev("final_fsck", all_clean=RUN["final_fsck"]["all_clean"])
    RUN["ended"] = time.time()
    e1.save()
    print("LEG DONE %s fsck_clean=%s" % (a.system, RUN["final_fsck"]["all_clean"]), flush=True)


if __name__ == "__main__":
    main()
