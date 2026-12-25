#!/usr/bin/env python3
"""E2 (and E3's deployment) driver, config A: one leg = one system (notes/eval/e2-protocol.md).
Run on node0: sudo -E env PATH PYTHONPATH LD_LIBRARY_PATH python3 e2.py leg --system S --out DIR

  e2.py leg --system vanilla|rv-full|vanilla-nodefer|rv-noow|rv-nodefer --out DIR [--rounds 5]
            [--resume]     continue a leg on the cluster as it is (finished runs are skipped)
            [--tail-only]  only the many-directories CephFS phase and the final fsck, on that leg's cluster
            [--smoke]      1 round, 5 s runs, 2 GiB image: tests the driver, not a measurement
"""
import argparse
import json
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import e1  # noqa: E402  (helpers: sh, on, cj, ev, wait_clean, wait_balanced)
from e1 import RUN, CEPH, DEPLOY, BASE, ev, sh, cj, on  # noqa: E402

SYSTEMS = {"vanilla": ("vanilla", "vanilla"), "rv-full": ("rc-eval", "rv-full-wallep"),
           "vanilla-nodefer": ("vanilla", "vanilla-nodefer"), "rv-noow": ("rc-eval", "rv-noow"),
           "rv-nodefer": ("rc-eval", "rv-full-nodefer")}
ORDER = ["rbd-randwrite-4k", "rbd-randread-4k", "rbd-mix-4k", "rbd-seqwrite-64k", "rbd-seqread-64k",
         "rbd-seqwrite-1m", "rbd-seqread-1m", "rados-write", "rados-seq", "rados-rand", "rados-delete",
         "cephfs-create", "cephfs-stat", "cephfs-unlink", "rgw-put", "rgw-get", "rgw-delete"]
TAIL = ["cephfs-dirs-create", "cephfs-dirs-stat", "cephfs-dirs-unlink"]
SHARED_DIR = ("cephfs-create", "cephfs-stat", "cephfs-unlink")   # may fail twice: the MDS splits the directory
POOLS = (("bench-rbd", "rbd"), ("bench-rados", "rados"), ("bench-del", "rados"))
BENCH = os.path.join(HERE, "bench.py")
CREATE = os.path.join(DEPLOY, "create-cluster.sh")


def bench(*args, check=True, timeout=7200):
    return sh([sys.executable, BENCH] + [str(x) for x in args], check=check, timeout=timeout)


def pg_layout():
    """pool ids, and every PG's acting set (primary first), keyed by pool name"""
    ids = {p["pool_name"]: p["pool_id"] for p in cj("osd", "pool", "ls", "detail")}
    names = {str(i): n for n, i in ids.items()}
    pgs = {}
    for x in cj("pg", "dump", "pgs_brief")["pg_stats"]:
        i, ps = x["pgid"].split(".")
        pgs[names[i] + "." + ps] = x["acting"]
    return {"pool_ids": ids, "acting": pgs}


def layout_diff(ref, now):
    return {"pool_ids": {n: (i, now["pool_ids"].get(n)) for n, i in ref["pool_ids"].items() if now["pool_ids"].get(n) != i},
            "pgs": sum(now["acting"].get(k) != v for k, v in ref["acting"].items())}


def balance(layout):
    """The first deployment runs the balancer and saves the result; every later one gets the same PG
    placement, so that systems do not differ by which OSDs happen to be the busiest."""
    if layout and os.path.exists(layout):
        ref = json.load(open(layout))
        sh([CEPH, "balancer", "off"])
        for u in cj("osd", "dump")["pg_upmap_items"]:
            sh([CEPH, "osd", "rm-pg-upmap-items", u["pgid"]])
        for u in ref["upmap_items"]:
            sh([CEPH, "osd", "pg-upmap-items", u["pgid"]] + [str(m[k]) for m in u["mappings"] for k in ("from", "to")])
        time.sleep(10)
        e1.wait_clean()
        d = layout_diff(ref, pg_layout())
        ev("layout_applied", upmaps=len(ref["upmap_items"]), differ=d)
        if d["pool_ids"] or d["pgs"]:
            raise SystemExit("STOP: the PG layout is not that of " + layout)
        return
    sh([CEPH, "balancer", "on"])
    ev("balanced", **e1.wait_balanced())
    sh([CEPH, "balancer", "off"])
    if layout:
        with open(layout, "w") as f:
            json.dump(dict(pg_layout(), upmap_items=cj("osd", "dump")["pg_upmap_items"]), f, indent=1)


def deploy(system, interfaces=True, fresh=False, layout=None):
    """fresh: tear the cluster down and create a new one (E2); otherwise redeploy its OSDs (E3)."""
    build, profile = SYSTEMS[system]
    if fresh and os.path.exists(e1.STATE):
        fsid = e1.state_get("fsid")
        if sh([CEPH, "fsid"], quiet=True).stdout.strip() != fsid:
            raise SystemExit("the running cluster is not " + fsid)
        sh(["bash", os.path.join(DEPLOY, "teardown.sh"), "--fsid", fsid], user=True, timeout=3600)
        ev("torn_down", fsid=fsid)
    if not os.path.exists(e1.STATE):
        sh(["env", "OSD_SERIAL=1", "bash", CREATE, "A", build, profile], user=True, timeout=3600)
        fsid = e1.state_get("fsid")
        ev("cluster_created", fsid=fsid)
    else:
        fsid = e1.state_get("fsid")
        if sh([CEPH, "fsid"], quiet=True).stdout.strip() != fsid or e1.state_get("config") != "A":
            raise SystemExit("the running cluster is not the primary on config A")
        for f in cj("fs", "ls"):
            sh([CEPH, "fs", "fail", f["name"]])
            sh([CEPH, "fs", "rm", f["name"], "--yes-i-really-mean-it"])
        for h in e1.state_get("osd_hosts").split():   # a running RGW recreates its pools
            on(h, "systemctl stop 'rv-ceph@rgw.*' || true", check=False)
        for f in ("noout", "noscrub", "nodeep-scrub"):
            sh([CEPH, "osd", "unset", f], check=False)
        sh(["bash", os.path.join(DEPLOY, "redeploy-osds.sh"), "--fsid", fsid, "--build", build,
            "--profile", profile], user=True, timeout=7200)
        ev("redeployed")
    if (e1.state_get("build"), e1.state_get("profile")) != (build, profile):
        raise SystemExit("state says %s/%s" % (e1.state_get("build"), e1.state_get("profile")))
    e1.wait_clean()
    # B3's daemons on node5 still poll the primary of the last E1 run; b3-install.sh starts them again
    e1.node5("systemctl stop b3-scheduler rv-ceph@rbd-mirror.node5", check=False)
    if interfaces:
        sh(["bash", os.path.join(DEPLOY, "add-rgw.sh"), "primary"], user=True, timeout=1800)
        sh(["bash", os.path.join(DEPLOY, "add-cephfs.sh"), "primary"], user=True, timeout=1800)
        sh(["bash", os.path.join(BASE, "rgw-users.sh")], user=True)
    for p, app in POOLS:
        sh([CEPH, "osd", "pool", "create", p, "128"])
        sh([CEPH, "osd", "pool", "set", p, "pg_autoscale_mode", "off"])
        sh([CEPH, "osd", "pool", "application", "enable", p, app])
    sh([e1.RBD, "pool", "init", "bench-rbd"])
    e1.wait_clean()
    balance(layout)
    for f in ("noscrub", "nodeep-scrub"):
        sh([CEPH, "osd", "set", f])
    for f in ("bench-rados-count", "bench-cephfs-files.json", "bench-rgw-keys.json"):   # an earlier leg's
        if os.path.exists("/var/tmp/" + f):
            os.unlink("/var/tmp/" + f)
    return fsid


def record():
    """What the numbers depend on: running versions and options, PG spread, clocks, policy."""
    hosts = e1.state_get("osd_hosts").split()
    prim, tot = {}, {}
    for x in cj("pg", "dump", "pgs_brief")["pg_stats"]:
        if len(x["acting"]) == 3:
            prim[x["acting"][0]] = prim.get(x["acting"][0], 0) + 1
            for o in x["acting"]:
                tot[o] = tot.get(o, 0) + 1
    RUN["cluster"] = {
        "state": dict(l.strip().split("=", 1) for l in open(e1.STATE) if "=" in l),
        "versions": cj("versions"), "config_dump": cj("config", "dump"),
        "osd_flags": cj("osd", "dump")["flags"], "pg_primary_per_osd": prim, "pg_per_osd": tot,
        "conf": {h: on(h, "cat /etc/ceph/ceph.conf").stdout for h in hosts[:1]},
        "conf_sha": {h: on(h, "sha256sum < /etc/ceph/ceph.conf").stdout.split()[0] for h in hosts},
        "policy": {h: on(h, "cat /etc/ceph/replicavault-policy.conf").stdout for h in hosts},
        "chrony": {h: on(h, "chronyc tracking | grep -E 'Reference|System time|Leap'", check=False).stdout for h in hosts}}
    e1.save()


def fsck_all(scan=None):
    """Deep fsck of all OSDs at once, the cluster stopped (one per disk). scan(osds): called while
    they are still stopped (E3's vault scan); its result is stored under "scan"."""
    osds = {str(o): cj("osd", "find", str(o))["host"] for o in cj("osd", "ls")}
    sh([CEPH, "osd", "set", "noout"])
    for h in sorted(set(osds.values())):
        on(h, "systemctl stop 'rv-ceph@rgw.*' 'rv-ceph@mds.*'", check=False)
    for o, h in osds.items():
        on(h, "systemctl stop rv-ceph@osd.%s" % o, timeout=900)
    user = ["sudo", "-u", e1.USER, "-H"] if os.geteuid() == 0 and e1.USER else []
    ps = {o: subprocess.Popen(user + ["ssh", "-n", "-o", "BatchMode=yes", "root@" + h,
          ". /usr/local/lib/rv-env; set -o pipefail; ceph-bluestore-tool fsck --deep true "
          "--path /var/lib/ceph/osd/ceph-%s 2>&1 | tail -5" % o],
          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True) for o, h in osds.items()}
    t0, res = time.time(), {}
    for o, p in ps.items():
        out = p.communicate()[0]
        res[o] = {"host": osds[o], "rc": p.returncode, "out": out[-400:], "seconds": time.time() - t0}
    scanned = scan(osds) if scan else None
    for o, h in osds.items():
        on(h, "systemctl reset-failed rv-ceph@osd.%s 2>/dev/null; systemctl start rv-ceph@osd.%s" % (o, o), timeout=900)
    sh([CEPH, "osd", "unset", "noout"])
    return {"scan": scanned, "osds": res, "all_clean": all(r["rc"] == 0 for r in res.values()), "clean_after": e1.wait_clean()}


def run_one(a, w, k):
    path = os.path.join(a.out, "%s-%s-run%d.json" % (a.system, w, k))
    if a.resume and os.path.exists(path) and not json.load(open(path)).get("error"):
        return
    extra = ["--warmup", 1, "--runtime", 5, "--settle-max", 20] if a.smoke else []
    count = 5000 if a.smoke else 300000
    for attempt in (1, 2):
        if w == "rados-delete":
            bench("prep", "--workload", w, "--count", count)
            extra_w = extra + ["--count", count]
        else:
            extra_w = extra
        r = bench("run", "--workload", w, "--system", a.system, "--run", k, "--out", a.out, *extra_w, check=False)
        j = json.load(open(path)) if os.path.exists(path) else {}
        res = j.get("result") or {}
        ok = r.returncode == 0 and res.get("ops_per_s", 0) > 0 \
            and (res.get("errors") or 0) <= res.get("ops", 1e9) / 1000 and j["meta"]["osds_up"] == 8
        ev("run", workload=w, k=k, ok=ok, ops_s=round(res.get("ops_per_s", 0), 1),
           mb_s=round(res.get("bytes_per_s", 0) / 1e6, 1), p99=(res.get("lat_ms") or {}).get("p99"),
           dev_mb=round(j.get("device_bytes_written_total", 0) / 1e6), errors=res.get("errors"),
           settle=(j.get("meta", {}).get("settle") or {}).get("waited_s"), health=j.get("health_after"))
        if ok:
            return
        if os.path.exists(path):
            n = 1
            while os.path.exists(path[:-5] + "-failed%d.json" % n):
                n += 1
            os.replace(path, path[:-5] + "-failed%d.json" % n)
        if attempt == 2 and w in SHARED_DIR:
            ev("given_up", workload=w, k=k)
            return
        if attempt == 2:
            raise RuntimeError("%s run %d failed twice: %s" % (w, k, (r.stdout + r.stderr)[-500:]))


def tail(a):
    """CephFS metadata in many small directories, after the rounds: OSDs restarted, RGW stopped, node2's MDS active."""
    osds = {str(o): cj("osd", "find", str(o))["host"] for o in cj("osd", "ls")}
    for h in sorted(set(osds.values())):
        on(h, "systemctl stop 'rv-ceph@rgw.*' 'rv-ceph@mds.*'", check=False)
    sh([CEPH, "osd", "set", "noout"])
    for o, h in osds.items():
        on(h, "systemctl restart rv-ceph@osd.%s" % o, timeout=900)
    time.sleep(20)
    sh([CEPH, "osd", "unset", "noout"])
    e1.wait_clean()
    for h in ("node2", "node3"):
        on(h, "systemctl reset-failed rv-ceph@mds.%s 2>/dev/null; systemctl start rv-ceph@mds.%s" % (h, h))
        for _ in range(60):
            info = cj("fs", "dump")["filesystems"][0]["mdsmap"]["info"].values()
            if any(x["name"] == "node2" and x["state"] == "up:active" for x in info):
                break
            time.sleep(5)
        else:
            raise RuntimeError("node2's MDS is not active")
    ev("tail_started")
    for k in range(1, (1 if a.smoke else a.rounds) + 1):
        for w in TAIL:
            run_one(a, w, k)
    ev("tail_done", health=sh([CEPH, "health"], quiet=True).stdout.strip())


def cmd_leg(a):
    a.out = os.path.abspath(a.out)
    if not a.resume and os.path.exists(a.out) and os.listdir(a.out) and any(f.endswith(".json") for f in os.listdir(a.out)):
        raise SystemExit("%s has results: --resume, or another directory" % a.out)
    os.makedirs(a.out, exist_ok=True)
    if a.resume and os.path.exists(os.path.join(a.out, "run.json")):
        RUN.update(json.load(open(os.path.join(a.out, "run.json"))))
    if a.tail_only:
        if e1.state_get("fsid") != RUN["cluster"]["state"]["fsid"]:
            raise SystemExit("the running cluster is not this leg's")
        RUN["dir"] = a.out
        RUN["first_fsck"] = RUN.pop("final_fsck", None)
        RUN["tail_repo_commit"] = sh(["git", "-C", e1.REPO, "rev-parse", "HEAD"], check=False, user=True).stdout.strip()
        return finish(a)
    RUN.update({"dir": a.out, "experiment": "E2", "system": a.system, "smoke": a.smoke, "started": time.time(),
                "repo_commit": sh(["git", "-C", e1.REPO, "rev-parse", "HEAD"], check=False, user=True).stdout.strip()})
    if not a.resume:
        deploy(a.system, fresh=True, layout=os.path.join(os.path.dirname(a.out), "layout.json"))
        t0 = time.time()
        bench("prep", "--workload", "rbd-randwrite-4k", "--image-size", "2G" if a.smoke else "100G")
        ev("image_filled", seconds=time.time() - t0)
    elif (e1.state_get("build"), e1.state_get("profile")) != SYSTEMS[a.system]:
        raise SystemExit("the cluster does not run " + a.system)
    record()
    for k in range(1, (1 if a.smoke else a.rounds) + 1):
        for w in ORDER:
            run_one(a, w, k)
        RUN.setdefault("df", {})[str(k)] = {"df": cj("df"), "osd_df": cj("osd", "df")}
        ev("round_done", k=k, health=sh([CEPH, "health"], quiet=True).stdout.strip())
    finish(a)


def finish(a):
    tail(a)
    RUN["layout_at_end"] = pg_layout()       # with the pools RGW creates on first use
    RUN["crashes"] = sh([CEPH, "crash", "ls", "-f", "json"], check=False).stdout[-2000:]
    RUN["final_fsck"] = fsck_all()
    ev("final_fsck", all_clean=RUN["final_fsck"]["all_clean"])
    RUN["ended"] = time.time()
    e1.save()
    print("LEG DONE %s fsck_clean=%s" % (a.system, RUN["final_fsck"]["all_clean"]), flush=True)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="cmd", required=True)
    p = sp.add_parser("leg")
    p.add_argument("--system", required=True, choices=sorted(SYSTEMS))
    p.add_argument("--out", required=True)
    p.add_argument("--rounds", type=int, default=5)
    p.add_argument("--resume", action="store_true")
    p.add_argument("--tail-only", action="store_true")
    p.add_argument("--smoke", action="store_true")
    p.set_defaults(f=cmd_leg)
    a = ap.parse_args()
    a.resume = a.resume or a.tail_only
    a.f(a)


if __name__ == "__main__":
    main()
