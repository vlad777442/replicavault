#!/usr/bin/env python3
"""E2's B3 row on RBD, config A (notes/eval/e2-protocol.md, "B3 on RBD: smaller design").
Run on node0: sudo -E env PATH PYTHONPATH LD_LIBRARY_PATH python3 e2m.py --out DIR

  --runs N     per workload (default 5)
  --resume     continue on the cluster as it is (finished runs are skipped)
  --smoke      2 GiB image, 1 min interval, 1 run: tests the driver, not a measurement

New cluster with E2's PG layout and a filled 100 GiB image, as in e2b.py. Snapshot-mode rbd-mirror
to node5 every 15 min, no history checkpoints there. After the initial sync, the 2 h conditioning
and the runs of e2b.py's b1-15m and vanilla-long, the controls. Valid: no failed operation, 8 OSDs
up, at least one mirror snapshot taken in the measured window, and rbd-mirror replaying at its end.
Every 20 s, mirror-status.jsonl gets node5's sync state and the primary's mirror snapshots; every
10 s, each OSD host's CPU and 10 GbE counters are sampled during a run.
"""
import argparse
import json
import os
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import e2  # noqa: E402
from e2 import e1, bench, ev, sh, cj, RUN, CEPH, BASE  # noqa: E402
from e2r import Sampler  # noqa: E402

SYSTEM, POOL, IMG = "b3-15m", "bench-rbd", "bench"
IMAGE = POOL + "/" + IMG
WORKLOADS = ("rbd-randwrite-4k", "rbd-mix-4k")
MIN_FREE = 40 << 30                  # node5, usable bytes


def node5_state():
    """sync state of the image on node5, and the space left there"""
    # quiet: called every 20 s for hours, so not in run.json's command list
    p = sh(["ssh", "-n", "-o", "BatchMode=yes", "root@node5", ". /usr/local/lib/rv-env; rbd mirror image status %s "
            "--format json; echo; ceph df --format json" % IMAGE], check=False, timeout=60, quiet=True)
    j, df = [json.loads(x) for x in p.stdout.split("\n") if x.startswith("{")]
    d = j.get("description", "")
    out = {"state": j.get("state"), "last_update": j.get("last_update")}
    if "{" in d:
        out.update(json.loads(d[d.index("{"):]))
    else:
        out["description"] = d
    out["free"] = next(x["stats"]["max_avail"] for x in df["pools"] if x["name"] == POOL)
    return out


def mirror_snaps():
    """the primary's mirror snapshots: name -> creation time"""
    s = json.loads(sh([e1.RBD, "snap", "ls", "--all", IMAGE, "--format", "json"], quiet=True).stdout)
    return {x["name"]: time.mktime(time.strptime(x["timestamp"])) for x in s if ".mirror." in x["name"]}


class Poller(threading.Thread):
    def __init__(self, path):
        super().__init__(daemon=True)
        self.path, self.end, self.snaps = path, threading.Event(), {}

    def run(self):
        while not self.end.is_set():
            r = {"t": time.time()}
            try:
                snaps = mirror_snaps()
                self.snaps.update(snaps)
                r.update(primary_snaps=sorted(snaps.values()), node5=node5_state())
            except Exception as e:
                r["error"] = "%s: %s" % (type(e).__name__, str(e)[:200])
            with open(self.path, "a") as f:
                f.write(json.dumps(r) + "\n")
            self.end.wait(20)

    def stop(self):
        self.end.set()
        self.join(120)


def clear_node5():
    """remove the mirrored pool an earlier run of this driver left on node5; nothing else"""
    e1.node5("""set -e
want=$(awk -F= '$1=="fsid"{print $2}' /etc/ceph/rv-eval-secondary.state)
[ -n "$want" ] && [ "$(ceph fsid)" = "$want" ] || { echo "node5 fsid mismatch"; exit 1; }
systemctl stop b3-scheduler rv-ceph@rbd-mirror.node5
if ceph osd pool ls | grep -qx %(p)s; then
  other=$(rbd ls %(p)s | grep -vx %(i)s || true)
  [ -z "$other" ] || { echo "unexpected images in %(p)s: $other"; exit 1; }
  ceph config set mon mon_allow_pool_delete true
  ceph osd pool rm %(p)s %(p)s --yes-i-really-really-mean-it
  ceph config set mon mon_allow_pool_delete false
fi""" % {"p": POOL, "i": IMG}, timeout=600)


def start_mirror(minutes, timeout):
    clear_node5()
    sh(["bash", os.path.join(BASE, "b3-install.sh")], user=True, timeout=1800)
    e1.node5("systemctl stop b3-scheduler")                  # no history checkpoints in this row
    setup = os.path.join(BASE, "b3-rbd-setup.sh")
    sh(["bash", setup, "pool", POOL], user=True)
    sh(["bash", setup, "image", IMAGE, "%dm" % minutes], user=True)
    e1.node5("""echo '{"rbd": [], "rgw": [], "rados": [], "cephfs": []}' > /root/b3-schedule.json""")
    end = time.time() + 600
    while not any(p.get("mirror_uuid") for p in e1.cj_rbd(["mirror", "pool", "info", POOL]).get("peers", [])):
        if time.time() > end:
            raise RuntimeError("no rbd-mirror peer registered")
        time.sleep(5)
    t0 = time.time()
    sh([e1.RBD, "mirror", "image", "snapshot", IMAGE])       # the first snapshot has no peer (e1.py, setup_b3)
    while True:
        try:
            n = node5_state()
        except (ValueError, StopIteration):                  # image not on node5 yet
            n = {}
        if (n.get("local_snapshot_timestamp") or 0) >= int(t0) - 1:
            break
        if time.time() - t0 > timeout:
            raise RuntimeError("initial sync not done after %d s: %s" % (timeout, n))
        time.sleep(10)
    ev("mirror_started", interval_min=minutes, initial_sync_s=round(time.time() - t0), node5_free_gib=n["free"] >> 30)


def stop_mirror(minutes):
    sh([e1.RBD, "mirror", "snapshot", "schedule", "remove", "--pool", POOL, "--image", IMG, "%dm" % minutes])
    sh([e1.RBD, "mirror", "image", "disable", IMAGE])
    e1.node5("systemctl stop rv-ceph@rbd-mirror.node5")
    t0 = time.time()
    time.sleep(30)
    while any("snaptrim" in x["state"] for x in cj("pg", "dump", "pgs_brief")["pg_stats"]):
        if time.time() > t0 + 4 * 3600:
            ev("trim_not_finished", seconds=time.time() - t0)
            return
        time.sleep(30)
    ev("mirror_removed", seconds=round(time.time() - t0), snaps_left=len(mirror_snaps()))


def run_one(a, w, k, interval, poll):
    path = os.path.join(a.out, "%s-%s-run%d.json" % (SYSTEM, w, k))
    if a.resume and os.path.exists(path):
        return
    for attempt in (1, 2):
        smp = Sampler(path[:-5])
        try:
            r = bench("run", "--workload", w, "--system", SYSTEM, "--run", k, "--out", a.out, "--warmup", 5 if a.smoke else 30,
                      "--runtime", 2 * interval, "--settle-max", 20 if a.smoke else 300, "--fio-log",
                      check=False, timeout=2 * interval + 1800)
        finally:
            smp.stop()
        j = json.load(open(path)) if os.path.exists(path) else {}
        res, m, ok = j.get("result") or {}, {}, False
        if j:
            end = j["meta"]["wall_end"]
            poll.snaps.update(mirror_snaps())
            n = node5_state()
            m = {"snaps": sorted(t for t in poll.snaps.values() if end - 2 * interval <= t <= end), "node5_at_end": n}
            j["b3"] = m
            with open(path + ".tmp", "w") as f:
                json.dump(j, f, indent=1)
            os.replace(path + ".tmp", path)
            ok = r.returncode == 0 and res.get("ops_per_s", 0) > 0 and j["meta"]["osds_up"] == 8 \
                and not (res.get("fio") or {}).get("error") and bool(m["snaps"]) and n["state"] == "up+replaying"
            ev("run", workload=w, k=k, ok=ok, ops_s=round(res.get("ops_per_s", 0), 1), p99=(res.get("lat_ms") or {}).get("p99"),
               snaps=len(m["snaps"]), copy_age_s=round(time.time() - (n.get("local_snapshot_timestamp") or 0)),
               state=n["state"], replay=n.get("replay_state"), pct=n.get("syncing_percent"), node5_free_gib=n["free"] >> 30)
            if n["free"] < MIN_FREE:
                raise RuntimeError("node5 is running out of space: %d GiB left" % (n["free"] >> 30))
        if ok:
            return
        if os.path.exists(path):
            os.replace(path, path[:-5] + "-failed%d-%d.json" % (attempt, time.time()))
        if attempt == 2:
            raise RuntimeError("%s run %d failed twice: %s" % (w, k, (r.stdout + r.stderr)[-500:]))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", required=True)
    ap.add_argument("--runs", type=int, default=5)
    ap.add_argument("--resume", action="store_true")
    ap.add_argument("--smoke", action="store_true")
    a = ap.parse_args()
    a.out = os.path.abspath(a.out)
    interval = 60 if a.smoke else 900
    rj = os.path.join(a.out, "run.json")
    if os.path.exists(rj) and not a.resume:
        raise SystemExit("%s has results: --resume, or another directory" % a.out)
    os.makedirs(a.out, exist_ok=True)
    poll = Poller(os.path.join(a.out, "mirror-status.jsonl"))
    if a.resume:
        RUN.update(json.load(open(rj)))
        if e1.state_get("fsid") != RUN["cluster"]["state"]["fsid"]:
            raise SystemExit("the running cluster is not this leg's")
        if not any(e["event"] == "conditioned" for e in RUN["timeline"]):
            raise SystemExit("stopped before the conditioning ended: start the leg again")
        poll.start()
    else:
        RUN.update({"dir": a.out, "experiment": "E2-long", "system": SYSTEM, "smoke": a.smoke, "started": time.time(),
                    "interval": interval, "repo_commit":
                    sh(["git", "-C", e1.REPO, "rev-parse", "HEAD"], check=False, user=True).stdout.strip()})
        e2.deploy("vanilla", fresh=True, layout=os.path.join(e1.REPO, "results/eval/e2/A/layout.json"))
        t0 = time.time()
        bench("prep", "--workload", "rbd-randwrite-4k", "--image-size", "2G" if a.smoke else "100G")
        ev("image_filled", seconds=time.time() - t0)
        e2.record()
        start_mirror(interval // 60, 900 if a.smoke else 4 * 3600)
        poll.start()
        secs = 120 if a.smoke else 7260                      # as e2b.py: 8 intervals and a minute
        bench("run", "--workload", "rbd-randwrite-4k", "--system", SYSTEM, "--run", 0, "--out",
              os.path.join(a.out, "conditioning"), "--warmup", 0, "--runtime", secs, "--settle-max", 20, timeout=secs + 1800)
        ev("conditioned", seconds=secs)
    try:
        for k in range(1, (1 if a.smoke else a.runs) + 1):
            for w in WORKLOADS:
                run_one(a, w, k, interval, poll)
            RUN.setdefault("df", {})[str(k)] = {"df": cj("df"), "osd_df": cj("osd", "df")}
            ev("round_done", k=k, health=sh([CEPH, "health"], quiet=True).stdout.strip())
    finally:
        e1.save()
    poll.stop()
    stop_mirror(interval // 60)
    RUN["layout_at_end"] = e2.pg_layout()
    RUN["crashes"] = sh([CEPH, "crash", "ls", "-f", "json"], check=False).stdout[-2000:]
    RUN["final_fsck"] = e2.fsck_all()
    ev("final_fsck", all_clean=RUN["final_fsck"]["all_clean"])
    RUN["ended"] = time.time()
    e1.save()
    print("LEG DONE %s fsck_clean=%s" % (SYSTEM, RUN["final_fsck"]["all_clean"]), flush=True)


if __name__ == "__main__":
    main()
