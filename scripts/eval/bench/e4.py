#!/usr/bin/env python3
"""E4 with AB6, capacity (notes/eval/e4-protocol.md). One run = one new cluster (config A).
Run on node0: sudo -E env PATH PYTHONPATH LD_LIBRARY_PATH python3 e4.py --run NAME --out DIR [--smoke]

  vanilla     7 pools: no protection; B1 every 10 min, 15 min, 1 h; B3 every 15 min, 1 h, 24 h
  rv-sym      RV, 600 s epochs, windows 2 h/2 h        rv-asym   the same, windows 2 h/30 min
  rv-e300     RV, 300 s epochs, 2 h/2 h                rv-e1800  RV, 1800 s epochs, 2 h/2 h
  --smoke     2 GiB images, short trace and intervals: tests the driver, not a measurement

Every pool holds one RBD image, gets the same trace (e4trace.py) from the same t0, and has the PG
placement of bench-rbd in E3's layout.json, so settings do not differ by placement. History kept by
B1 and B3 covers RV's 2 h window, and at least one checkpoint.
samples.jsonl.gz, every minute: per OSD and pool the store's own statfs (pool -1 is the meta pool: the
vault, and the OSD's metadata), ceph df, and node5's ceph df. A run is valid if no operation failed,
no trace fell more than 5 s behind, all 8 OSDs stayed up and the final deep fsck is clean.
"""
import argparse
import gzip
import json
import os
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import e2  # noqa: E402
import e3  # noqa: E402
from e2 import e1, ev, sh, cj, RUN, CEPH, BASE  # noqa: E402

LAYOUT = os.path.join(e1.REPO, "results/eval/e3/A/layout.json")   # made without RGW and CephFS pools, as here
TRACE = os.path.join(HERE, "e4trace.py")
UNIT, IMG, HORIZON, MAX_LATE = "e4-b1", "img", 7200, 5.0
RV = {"rv-sym": ("rv-full-wallep", "policy-default.conf", 600), "rv-asym": ("rv-full-wallep", "policy-e4-asym.conf", 600),
      "rv-e300": ("rv-full-wallep-e300", "policy-default.conf", 300),
      "rv-e1800": ("rv-full-wallep-e1800", "policy-default.conf", 1800)}
B1 = {"e4-b1-10m": 600, "e4-b1-15m": 900, "e4-b1-1h": 3600}
B3 = {"e4-b3-15m": 900, "e4-b3-1h": 3600, "e4-b3-24h": 86400}


def keep(interval):
    return max(1, HORIZON // interval)


def make_pool(name, acting):
    sh([CEPH, "osd", "pool", "create", name, "128"])
    sh([CEPH, "osd", "pool", "set", name, "pg_autoscale_mode", "off"])
    sh([CEPH, "osd", "pool", "application", "enable", name, "rbd"])
    pid = next(p["pool_id"] for p in cj("osd", "pool", "ls", "detail") if p["pool_name"] == name)
    with ThreadPoolExecutor(8) as ex:
        list(ex.map(lambda x: sh([CEPH, "osd", "pg-upmap", "%d.%s" % (pid, x[0])] + [str(o) for o in x[1]], quiet=True),
                    acting.items()))
    sh([e1.RBD, "pool", "init", name])
    return pid


def check_placement(pools, acting):
    now = e2.pg_layout()["acting"]
    bad = [p + "." + ps for p in pools for ps, osds in acting.items() if now.get(p + "." + ps) != osds]
    if bad:
        raise RuntimeError("%d PGs not placed as bench-rbd's, e.g. %s" % (len(bad), bad[:3]))


class Sampler(threading.Thread):
    def __init__(self, path, pools, rv, node5, every):
        super().__init__(daemon=True)
        import rados
        self.c = rados.Rados(conffile="/etc/ceph/ceph.conf")
        self.c.connect()
        self.path, self.pools, self.rv, self.n5, self.every = path, pools, rv, node5, every
        self.osds, self.stop_ev, self.errors, self.min_up = [int(o) for o in cj("osd", "ls")], threading.Event(), 0, 8

    def ask(self, osd, **cmd):
        rc, out, err = self.c.osd_command(osd, json.dumps(dict(cmd, format="json")), b"", timeout=20)
        if rc:
            raise RuntimeError("osd.%d %s: %d %s" % (osd, cmd["prefix"], rc, err))
        return json.loads(out)

    def one(self):
        s = {"t": time.time(), "osd": {}}
        for o in self.osds:
            s["osd"][o] = {n: self.ask(o, prefix="dump_pool_statfs", poolid=i) for n, i in dict(self.pools, meta=-1).items()}
            if self.rv:
                s["osd"][o]["clock"] = self.ask(o, prefix="rv clock dump")
        s["df"], s["osd_df"] = cj("df", "detail"), cj("osd", "df")
        s["up"] = cj("osd", "stat")["num_up_osds"]
        self.min_up = min(self.min_up, s["up"])
        if self.n5:
            p = sh(["ssh", "-n", "-o", "BatchMode=yes", "root@node5", ". /usr/local/lib/rv-env; ceph df detail --format json; "
                    "echo; ceph osd df --format json"], timeout=60, quiet=True)
            s["node5_df"], s["node5_osd_df"] = [json.loads(x) for x in p.stdout.split("\n") if x.startswith("{")]
        return s

    def run(self):
        while not self.stop_ev.is_set():
            t = time.time()
            try:
                s = self.one()
            except Exception as e:
                self.errors += 1
                s = {"t": t, "error": "%s: %s" % (type(e).__name__, str(e)[:300])}
            with gzip.open(self.path, "at") as f:
                f.write(json.dumps(s) + "\n")
            self.stop_ev.wait(max(1.0, self.every - (time.time() - t)))

    def stop(self):
        self.stop_ev.set()
        self.join(180)
        self.c.shutdown()


def clear_node5():
    """remove the pools this driver and e2m.py made on node5 (e4-*, bench-rbd); nothing else"""
    e1.node5("""set -e
want=$(awk -F= '$1=="fsid"{print $2}' /etc/ceph/rv-eval-secondary.state)
[ -n "$want" ] && [ "$(ceph fsid)" = "$want" ] || { echo "node5 fsid mismatch"; exit 1; }
systemctl stop b3-scheduler rv-ceph@rbd-mirror.node5
ceph config set mon mon_allow_pool_delete true
for p in $(ceph osd pool ls | grep -E '^(e4-b3-|bench-rbd$)' || true); do
  ceph osd pool rm $p $p --yes-i-really-really-mean-it
done
ceph config set mon mon_allow_pool_delete false""", timeout=600)


def start_b3(intervals, timeout):
    clear_node5()
    sh(["bash", os.path.join(BASE, "b3-install.sh")], user=True, timeout=1800)
    e1.node5("systemctl stop b3-scheduler; cp -a /root/b3-rbd-checkpoints.jsonl /root/b3-rbd-checkpoints.jsonl.before-e4 "
             "2>/dev/null; : > /root/b3-rbd-checkpoints.jsonl")
    setup, sched = os.path.join(BASE, "b3-rbd-setup.sh"), []
    for p, iv in intervals.items():
        sh(["bash", setup, "pool", p], user=True)
        sh(["bash", setup, "image", p + "/" + IMG, "%dm" % (iv // 60)], user=True)
        e1.node5("ceph osd pool create %s-hist 16 && ceph osd pool application enable %s-hist rbd" % (p, p))
        sched.append({"image": p + "/" + IMG, "interval": iv, "keep": keep(iv), "hist_pool": p + "-hist", "fine": True})
    conf = json.dumps({"rbd": sched, "rgw": [], "rados": [], "cephfs": []})
    e1.node5("echo '%s' > /root/b3-schedule.json" % conf)
    for p in intervals:
        end = time.time() + 600
        while not any(x.get("mirror_uuid") for x in e1.cj_rbd(["mirror", "pool", "info", p]).get("peers", [])):
            if time.time() > end:
                raise RuntimeError("no rbd-mirror peer registered for " + p)
            time.sleep(5)
        sh([e1.RBD, "mirror", "image", "snapshot", p + "/" + IMG])
        if intervals[p] >= 86400:                  # by default a daily snapshot comes at 00:00 UTC; here 24 h from now
            sched_cmd, tgt = [e1.RBD, "mirror", "snapshot", "schedule"], ["--pool", p, "--image", IMG, "1440m"]
            sh(sched_cmd + ["remove"] + tgt)
            sh(sched_cmd + ["add"] + tgt + [time.strftime("%Y-%m-%dT%H:%M:00+00:00", time.gmtime())])
    e1.node5("systemctl start b3-scheduler")
    t0 = time.time()
    while {r["image"].split("/")[0] for r in checkpoints() if r.get("ok")} < set(intervals):
        if time.time() - t0 > timeout:
            raise RuntimeError("first checkpoints not done after %d s" % timeout)
        time.sleep(15)
    ev("b3_started", first_checkpoints_s=round(time.time() - t0), schedule=sched)


def checkpoints():
    out = e1.node5("cat /root/b3-rbd-checkpoints.jsonl").stdout
    return [json.loads(x) for x in out.split("\n") if x.startswith("{")]


def start_b1(intervals):
    with open(e1.B1_CONF, "w") as f:
        json.dump({"rbd": [{"image": p + "/" + IMG, "interval": iv, "keep": keep(iv)} for p, iv in intervals.items()]}, f)
    env = ["--setenv=%s=%s" % (k, os.environ.get(k, "")) for k in ("PATH", "PYTHONPATH", "LD_LIBRARY_PATH")]
    sh(["systemd-run", "--unit", UNIT, "--collect"] + env + [sys.executable, os.path.join(BASE, "b1-snapshots.py"), "run"])
    ev("b1_started", keep={p: keep(iv) for p, iv in intervals.items()})


def b1_log(t0):
    return [r for r in map(json.loads, open(e1.B1_LOG)) if r["t"] >= t0 and str(r.get("target", "")).startswith("e4-")]


def traces(a, pools, t0, seconds):
    """one process per pool, the same plan and t0; returns each pool's last line"""
    ps = {}
    for p in pools:
        err = open(os.path.join(a.out, "trace-%s.err" % p), "w")
        ps[p] = subprocess.Popen([sys.executable, "-W", "ignore", TRACE, "run", "--image", p + "/" + IMG, "--size-gib", str(a.gib),
                                  "--t0", repr(t0), "--seconds", str(seconds),
                                  "--out", os.path.join(a.out, "trace-%s.jsonl" % p)], stdout=err, stderr=err)
    res = {}
    for p, x in ps.items():
        rc = x.wait()
        last = open(os.path.join(a.out, "trace-%s.jsonl" % p)).read().strip().split("\n")[-1]
        r = json.loads(last) if last else {}
        r.update(rc=rc, ok=rc == 0 and r.get("end") is True and not r["errors"] and r["worst_late_s"] <= MAX_LATE)
        res[p] = r
    return res


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--run", required=True, choices=["vanilla"] + sorted(RV))
    ap.add_argument("--out", required=True)
    ap.add_argument("--smoke", action="store_true")
    a = ap.parse_args()
    a.out = os.path.abspath(a.out)
    if os.path.exists(os.path.join(a.out, "run.json")):
        raise SystemExit("%s has results" % a.out)
    if not sh(["systemctl", "is-active", UNIT], check=False).returncode:
        raise SystemExit("an earlier %s service is still running" % UNIT)
    os.makedirs(a.out, exist_ok=True)
    rv = a.run in RV
    a.gib = 2 if a.smoke else 25
    b1 = {p: 60 * (i + 1) for i, p in enumerate(B1)} if a.smoke else B1
    b3 = {p: 120 * (i + 1) for i, p in enumerate(B3)} if a.smoke else B3
    pools = ["e4-rv"] if rv else ["e4-none"] + list(b1) + list(b3)
    seconds = 600 if a.smoke else (7 * 3600 if rv else 25 * 3600)
    RUN.update({"dir": a.out, "experiment": "E4", "system": a.run, "smoke": a.smoke, "started": time.time(),
                "pools": pools, "trace_seconds": seconds, "b1": {} if rv else b1, "b3": {} if rv else b3,
                "repo_commit": sh(["git", "-C", e1.REPO, "rev-parse", "HEAD"], check=False, user=True).stdout.strip()})
    if rv:
        prof, policy, epoch = RV[a.run]
        e2.SYSTEMS[a.run] = ("rc-eval", prof)
        RUN.update(policy=policy, epoch_seconds=epoch)
    e2.deploy(a.run, interfaces=False, fresh=True, layout=LAYOUT)
    if rv:
        e3.install_policy(policy)
    ref = json.load(open(LAYOUT))["acting"]
    acting = {k.split(".")[1]: v for k, v in ref.items() if k.startswith("bench-rbd.")}
    if not rv:                                     # 10 pools of 128 PGs, 3 copies: about 480 PGs per OSD
        sh([CEPH, "config", "set", "global", "mon_max_pg_per_osd", "600"])
    ids = {p: make_pool(p, acting) for p in pools}
    time.sleep(10)
    e1.wait_clean()
    check_placement(pools, acting)
    ev("pools_ready", ids=ids)
    fills = {p: subprocess.Popen([sys.executable, "-W", "ignore", TRACE, "fill", "--image", p + "/" + IMG, "--size-gib", str(a.gib)],
                                 stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True) for p in pools}
    out = {p: (x.communicate()[0], x.returncode) for p, x in fills.items()}
    if any(rc for _, rc in out.values()):
        raise RuntimeError("fill failed: %s" % str(out)[:600])
    ev("images_filled")
    e2.record()
    smp = Sampler(os.path.join(a.out, "samples.jsonl.gz"), ids, rv, not rv, 10 if a.smoke else 60)
    smp.one()                                      # fails here, not hours later, if a figure is missing
    if not rv:
        start_b3(b3, 1200 if a.smoke else 4 * 3600)
        start_b1(b1)
    smp.start()
    t0 = RUN["t0"] = time.time() + 30
    ev("trace_start", t0=t0, seconds=seconds)
    try:
        RUN["traces"] = traces(a, pools, t0, seconds)
        ev("trace_done", ok={p: r["ok"] for p, r in RUN["traces"].items()},
           worst_late_s={p: r.get("worst_late_s") for p, r in RUN["traces"].items()})
        if rv and not a.smoke:                     # no writes until everything is due and released
            e1.sleep_until(t0 + seconds + HORIZON + epoch + 900)
        ev("measured_until")
    finally:
        smp.stop()
        if not rv:
            sh(["systemctl", "stop", UNIT], check=False)
            RUN["b1_log"], RUN["b3_log"] = b1_log(RUN["started"]), checkpoints()
            e1.node5("systemctl stop b3-scheduler rv-ceph@rbd-mirror.node5", check=False)
        e1.save()
    RUN["sample_errors"], RUN["min_osds_up"] = smp.errors, smp.min_up
    check_placement(pools, acting)
    RUN["crashes"] = sh([CEPH, "crash", "ls", "-f", "json"], check=False).stdout[-4000:]
    if not rv:                                     # a deep fsck reads every snapshot's clones (E2: 25 h)
        for p in b3:
            sh([e1.RBD, "mirror", "image", "disable", p + "/" + IMG], check=False)
        for p in b1:
            sh([e1.RBD, "snap", "purge", p + "/" + IMG])
        time.sleep(30)
        t = time.time()
        while any("snaptrim" in x["state"] for x in cj("pg", "dump", "pgs_brief")["pg_stats"]) and time.time() < t + 4 * 3600:
            time.sleep(30)
        ev("snapshots_removed", seconds=round(time.time() - t))
    RUN["final_fsck"] = e2.fsck_all(scan=(lambda osds: e3.vault_left(osds, ids["e4-rv"])) if rv else None)
    if rv:
        ev("vault_left", entries={o: x["entries"] for o, x in RUN["final_fsck"]["scan"].items()})
        e3.install_policy("policy-default.conf")
    RUN["valid"] = all(r["ok"] for r in RUN["traces"].values()) and smp.min_up == 8 and RUN["final_fsck"]["all_clean"]
    RUN["ended"] = time.time()
    ev("final_fsck", all_clean=RUN["final_fsck"]["all_clean"])
    print("E4 DONE %s valid=%s" % (a.run, RUN["valid"]), flush=True)


if __name__ == "__main__":
    main()
