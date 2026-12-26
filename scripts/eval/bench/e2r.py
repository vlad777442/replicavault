#!/usr/bin/env python3
"""E2's B1 and B3 rows on raw RADOS and their matched vanilla control, config A
(notes/eval/e2-protocol.md, "B1 and B3 rows on raw RADOS").
Run on node0: sudo -E env PATH PYTHONPATH LD_LIBRARY_PATH python3 e2r.py --system S --out DIR

  --system vanilla-rados | b1-15m-rados | b3-15m-rados    all on the vanilla build
  --runs N     per workload (default 5)
  --resume     continue on the cluster as it is (finished runs and conditioning are skipped)
  --smoke      few objects, 30 s interval, 1 run: tests the driver, not a measurement

New cluster with E2's PG layout, then two phases, each on its own pool: paced deletes
(bench-del), then rewrites (bench-rados). Only the tested pool is snapshotted or exported.
Each phase starts with the workload itself, unmeasured, until B1's oldest snapshot is due for
trimming (2 h of history), the same on every system. B3: the primary snapshots the pool every
interval (the last 2 kept) and node5 exports each new snapshot into locked storage. A run lasts two intervals. Valid: no
failed operation, 8 OSDs up, and in the measured window: B1 at least one snapshot and one trim,
none failed; B3 at least one completed export, none failed; vanilla neither.
Every 10 s, each OSD host's CPU and 10 GbE counters are sampled (B3's source-side cost).
"""
import argparse
import json
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import e2  # noqa: E402
from e2 import e1, bench, ev, sh, cj, RUN, CEPH, BASE  # noqa: E402

SYSTEMS = ("vanilla-rados", "b1-15m-rados", "b3-15m-rados")
HORIZON, UNIT, NIC = 7200, "e2-b1", "enp6s0f0"
POOL = {"rados-delete-rate": "bench-del", "rados-rewrite": "bench-rados"}   # phase order
B3_LOG, B3_SCHED = "/root/b3-rados-checkpoints.jsonl", "/root/b3-schedule.json"
RATE = 50


def b1_events(pool, t0, t1):
    out = {"snap": [], "trim": [], "failed": []}
    for line in open(e1.B1_LOG):
        r = json.loads(line)
        if t0 <= r["t"] <= t1 and r.get("target") == pool and r["op"] in ("snap", "trim"):
            out[r["op"] if r["ok"] else "failed"].append(r)
    return out


def b3_events(pool, t0, t1):
    """every logged export of the pool that overlaps [t0, t1]; one still running is not logged yet"""
    out = {"export": [], "failed": []}
    for line in e1.node5("tail -n 400 " + B3_LOG).stdout.splitlines():
        r = json.loads(line)
        if r["pool"] == pool and r.get("started", r["source_time"]) <= t1 and r["completed"] >= t0:
            out["export" if r["ok"] else "failed"].append(r)
    return out


def protect_start(a, pool, interval, keep):
    if a.system.startswith("b3"):
        b3_schedule([{"pool": pool, "interval": interval, "from_snap": True}])
        sh(["bash", os.path.join(BASE, "b3-install.sh")], user=True, timeout=1800)
        e1.node5("systemctl stop rv-ceph@rbd-mirror.node5")      # no RBD in these rows
        keep = 2                                                 # B3's history is on node5
    if a.system[:2] in ("b1", "b3"):
        with open(e1.B1_CONF, "w") as f:
            json.dump({"pool": [{"pool": pool, "interval": interval, "keep": keep}]}, f)
        env = ["--setenv=%s=%s" % (k, os.environ.get(k, "")) for k in ("PATH", "PYTHONPATH", "LD_LIBRARY_PATH")]
        sh(["systemd-run", "--unit", UNIT, "--collect"] + env + [sys.executable, os.path.join(BASE, "b1-snapshots.py"), "run"])
    ev("protection_started", system=a.system, pool=pool, interval=interval, keep=keep)


def protect_stop(a, pool):
    if a.system.startswith("b3"):
        b3_schedule([])                                          # reread every poll: no new export
        e1.node5("for i in $(seq 180); do pgrep -f '[b]3-rados-checkpoint.py sync' >/dev/null || exit 0; sleep 10; done; exit 1")
    if a.system[:2] in ("b1", "b3"):
        sh(["systemctl", "stop", UNIT])
        for s in [l.split()[1] for l in sh(["/usr/local/bin/rados", "-p", pool, "lssnap"]).stdout.splitlines()
                  if len(l.split()) >= 3 and l.split()[0].isdigit()]:
            sh([CEPH, "osd", "pool", "rmsnap", pool, s])
        time.sleep(30)                                           # let the trims reach the PGs
        end = time.time() + 7200                                 # e1.wait_clean counts trimming PGs as clean
        while any("snaptrim" in x["state"] for x in cj("pg", "dump", "pgs_brief")["pg_stats"]):
            if time.time() > end:
                raise RuntimeError("snapshot trimming did not end within 2 h")
            time.sleep(10)
    ev("protection_stopped", pool=pool)


def b3_schedule(rados):
    e1.node5("[ -e %s.pre-e2 ] || cp %s %s.pre-e2; echo '%s' > %s" % (
        B3_SCHED, B3_SCHED, B3_SCHED, json.dumps({"rbd": [], "rgw": [], "rados": rados, "cephfs": []}), B3_SCHED))


def protection_alive(a):
    if a.system[:2] in ("b1", "b3") and sh(["systemctl", "is-active", UNIT], check=False).returncode:
        return False
    if a.system.startswith("b3"):
        return e1.node5("systemctl is-active b3-scheduler", check=False).returncode == 0
    return True


class Sampler:
    """/proc/stat's cpu line and the NIC's counters from every OSD host, every 10 s"""
    def __init__(self, path):
        user = ["sudo", "-u", e1.USER, "-H"] if os.geteuid() == 0 and e1.USER else []
        loop = ("while echo $(date +%%s.%%N) $(head -1 /proc/stat) $(grep %s: /proc/net/dev); do sleep 10; done" % NIC)
        self.f, self.ps = [], []
        for h in e1.state_get("osd_hosts").split():
            f = open("%s-host-%s.txt" % (path, h), "w")
            self.f.append(f)
            # -tt: closing ssh ends the remote loop
            self.ps.append(subprocess.Popen(user + ["ssh", "-tt", "-o", "BatchMode=yes", "root@" + h, loop],
                                            stdin=subprocess.DEVNULL, stdout=f, stderr=subprocess.DEVNULL))

    def stop(self):
        for p in self.ps:
            p.terminate()
        for p, f in zip(self.ps, self.f):
            p.wait()
            f.close()


def prep(a, w, warmup, runtime):
    n = RATE * (warmup + runtime) if w == "rados-delete-rate" else (200 if a.smoke else 4000)
    t0 = time.time()
    bench("prep", "--workload", w, "--count", n)
    ev("prepared", workload=w, objects=n, seconds=time.time() - t0)
    return n


def run_args(a, w, k, out, count, warmup, runtime):
    return ["run", "--workload", w, "--system", a.system, "--run", k, "--out", out, "--warmup", warmup,
            "--runtime", runtime, "--rate", RATE, "--count", count, "--settle-max", 20 if a.smoke else 300]


def condition(a, w, interval, keep, warmup, n):
    """not measured: the workload in run-sized pieces until the first trim is due, plus a minute"""
    t_end, i = time.time() + keep * interval + 60, 0
    while time.time() < t_end:
        if i and w == "rados-delete-rate":
            n = prep(a, w, warmup, 2 * interval)
        bench(*run_args(a, w, 100 + i, os.path.join(a.out, "conditioning"), n, warmup, 2 * interval),
              timeout=2 * interval + 1800)
        i += 1
    RUN.setdefault("conditioned", {})[w] = {"pieces": i, "ended": time.time()}
    ev("conditioned", workload=w, pieces=i)


def run_one(a, w, k, interval, warmup):
    pool, runtime = POOL[w], 2 * interval
    path = os.path.join(a.out, "%s-%s-run%d.json" % (a.system, w, k))
    if a.resume and os.path.exists(path):
        return
    for attempt in (1, 2):
        n = prep(a, w, warmup, runtime)
        smp = Sampler(path[:-5])
        try:
            r = bench(*run_args(a, w, k, a.out, n, warmup, runtime), check=False, timeout=runtime + 1800)
        finally:
            smp.stop()
        j = json.load(open(path)) if os.path.exists(path) else {}
        res, end, start = j.get("result") or {}, time.time(), 0
        prot, ok = {}, False
        if j:
            end = j["meta"]["wall_end"]
            start = end - runtime
            if a.system.startswith("b1"):
                prot = b1_events(pool, start, end)
                good = bool(prot["snap"] and prot["trim"]) and not prot["failed"]
            elif a.system.startswith("b3"):
                prot, snaps = b3_events(pool, start, end), b1_events(pool, start, end)
                prot["failed"] += snaps["failed"]
                prot.update(snap=snaps["snap"], trim=snaps["trim"])
                good = any(start <= x["completed"] <= end for x in prot["export"]) and bool(snaps["snap"]) and not prot["failed"]
            else:
                x = b1_events(pool, start, end)
                good = not (x["snap"] or x["trim"])
            j["protection"] = prot
            with open(path + ".tmp", "w") as f:
                json.dump(j, f, indent=1)
            os.replace(path + ".tmp", path)
            ok = r.returncode == 0 and res.get("ops_per_s", 0) > 0 and not res.get("errors") \
                and j["meta"]["osds_up"] == 8 and good
        ev("run", workload=w, k=k, ok=ok, ops_s=round(res.get("ops_per_s", 0), 1), errors=res.get("errors"),
           p50=(res.get("lat_ms") or {}).get("p50"), p99=(res.get("lat_ms") or {}).get("p99"),
           lag=res.get("max_issue_lag_s"), protection={x: len(v) for x, v in prot.items()},
           export_s=[round(x["seconds"]) for x in prot.get("export", [])])
        if ok:
            return
        if os.path.exists(path):
            os.replace(path, path[:-5] + "-failed%d-%d.json" % (attempt, time.time()))
        if attempt == 2:
            raise RuntimeError("%s run %d failed twice: %s" % (w, k, (r.stdout + r.stderr)[-500:]))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--system", required=True, choices=SYSTEMS)
    ap.add_argument("--out", required=True)
    ap.add_argument("--runs", type=int, default=5)
    ap.add_argument("--resume", action="store_true")
    ap.add_argument("--smoke", action="store_true")
    a = ap.parse_args()
    a.out = os.path.abspath(a.out)
    interval, warmup = (30, 5) if a.smoke else (900, 30)
    keep = 2 if a.smoke else HORIZON // interval
    rj = os.path.join(a.out, "run.json")
    if os.path.exists(rj) and not a.resume:
        raise SystemExit("%s has results: --resume, or another directory" % a.out)
    os.makedirs(a.out, exist_ok=True)
    if a.resume:
        RUN.update(json.load(open(rj)))
        if e1.state_get("fsid") != RUN["cluster"]["state"]["fsid"]:
            raise SystemExit("the running cluster is not this leg's")
    else:
        if not sh(["systemctl", "is-active", UNIT], check=False).returncode:
            raise SystemExit("an earlier %s service is still running" % UNIT)
        RUN.update({"dir": a.out, "experiment": "E2-rados", "system": a.system, "smoke": a.smoke, "started": time.time(),
                    "interval": interval, "keep": keep, "repo_commit":
                    sh(["git", "-C", e1.REPO, "rev-parse", "HEAD"], check=False, user=True).stdout.strip()})
        e2.deploy("vanilla", fresh=True, layout=os.path.join(e1.REPO, "results/eval/e2/A/layout.json"))
        e2.record()
        if a.system.startswith("b3"):
            sh(["bash", os.path.join(BASE, "b3-rados-setup.sh")] + sorted(POOL.values()), user=True)
    for w, pool in POOL.items():
        if w in RUN.get("phases_done", []):
            continue
        if w not in RUN.get("conditioned", {}):
            if a.resume and w in RUN.get("protected", []):
                raise SystemExit("%s stopped during conditioning: start the leg again" % w)
            n = prep(a, w, warmup, 2 * interval)                 # the pool is filled before the first snapshot
            protect_start(a, pool, interval, keep)
            RUN.setdefault("protected", []).append(w)
            condition(a, w, interval, keep, warmup, n)
        elif not protection_alive(a):
            raise SystemExit("the snapshot or export service is not running")
        for k in range(1, (1 if a.smoke else a.runs) + 1):
            run_one(a, w, k, interval, warmup)
            RUN.setdefault("df", {})["%s-%d" % (w, k)] = {"df": cj("df"), "osd_df": cj("osd", "df")}
        protect_stop(a, pool)
        RUN["b1_log"] = RUN.get("b1_log", {})
        RUN["b1_log"][pool] = b1_events(pool, RUN["started"], time.time())
        if a.system.startswith("b3"):
            RUN.setdefault("b3_log", {})[pool] = b3_events(pool, RUN["started"], time.time())
        RUN.setdefault("phases_done", []).append(w)
        ev("phase_done", workload=w)
    e1.node5("systemctl stop b3-scheduler", check=False)
    RUN["layout_at_end"] = e2.pg_layout()
    RUN["crashes"] = sh([CEPH, "crash", "ls", "-f", "json"], check=False).stdout[-2000:]
    RUN["final_fsck"] = e2.fsck_all()
    ev("final_fsck", all_clean=RUN["final_fsck"]["all_clean"])
    RUN["ended"] = time.time()
    e1.save()
    print("LEG DONE %s fsck_clean=%s" % (a.system, RUN["final_fsck"]["all_clean"]), flush=True)


if __name__ == "__main__":
    main()
