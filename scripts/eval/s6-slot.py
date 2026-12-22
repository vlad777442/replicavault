#!/usr/bin/env python3
"""The S6 slot (Vlad, 2026-12-21): what surrounds the simulator's own runner, sim/s6/run_s6.py.
Run on node0: sudo -E env PATH PYTHONPATH LD_LIBRARY_PATH python3 s6-slot.py <step> DIR

  deploy DIR   a new config A cluster on rc-eval / rv-full-wallep, policy-ab1.conf (48 h windows), RGW and S3 users
  before DIR   after run_s6.py setup, before its replay: size of every OSD's meta collection
  after DIR    after its replay, before its rgw step: the same
  final DIR    after its scan step: all OSDs stopped at once, vault-scan.py --pools without --list-only (every
               retained byte is read back) and owrestore.py on the S6 pool and RGW's data pool, then a deep fsck

Meta collection size: objects, records and entries counted on disk with the OSDs stopped, and RocksDB's used
bytes after a full compaction (bluefs db + slow), which is what the simulator's m_rec needs. The RocksDB figure
covers the whole store, PG logs and object metadata included; the difference is what the replay added.
An overwrite record's object size is not what it retains: retained bytes are the sums of its extents
(owrestore.py's d_bytes, from the record's omap)."""
import concurrent.futures as cf
import json
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "bench")]
import e1  # noqa: E402
import e2  # noqa: E402
import e3  # noqa: E402
from e1 import RUN, CEPH, DEPLOY, BASE, ev, sh, cj, on  # noqa: E402

TOOLS = ("vault-scan.py", "owrestore.py", "rvdigest.py")
R = "/var/tmp/s6scan"


def osd_hosts():
    return {str(o): cj("osd", "find", str(o))["host"] for o in cj("osd", "ls")}


def each(osds, f):
    """f(osd, host) for all OSDs at once: one per disk"""
    with cf.ThreadPoolExecutor(len(osds)) as ex:
        return dict(zip(osds, ex.map(lambda x: f(*x), osds.items())))


def push(osds):
    for h in sorted(set(osds.values())):
        on(h, "install -d " + R)
        sh(["scp", "-q"] + [os.path.join(e1.REPO, "scripts", f) for f in TOOLS] + ["root@%s:%s/" % (h, R)])


def tool(o, h, cmd):
    r = on(h, "python3 %s/%s $(command -v ceph-objectstore-tool) /var/lib/ceph/osd/ceph-%s %s /var/tmp/rvs6-mnt-%s %s" % (
        R, cmd[0], o, o, o, cmd[1]), check=False, timeout=7200)
    rows = [json.loads(x) for x in r.stdout.split("\n") if x.startswith("{")]
    if r.returncode or not rows and cmd[0] == "owrestore.py":
        raise RuntimeError("%s on osd.%s: rc=%d %s" % (cmd[0], o, r.returncode, (r.stdout + r.stderr)[-400:]))
    return rows


def deploy(d):
    if os.path.exists(e1.STATE):
        fsid = e1.state_get("fsid")
        if sh([CEPH, "fsid"], quiet=True).stdout.strip() != fsid:
            raise SystemExit("the running cluster is not " + fsid)
        sh(["bash", os.path.join(DEPLOY, "teardown.sh"), "--fsid", fsid], user=True, timeout=3600)
        ev("torn_down", fsid=fsid)
    sh(["env", "OSD_SERIAL=1", "bash", e2.CREATE, "A", "rc-eval", "rv-full-wallep"], user=True, timeout=3600)
    e1.node5("systemctl stop b3-scheduler rv-ceph@rbd-mirror.node5", check=False)
    e3.install_policy("policy-ab1.conf")
    sh([CEPH, "balancer", "off"])
    sh(["bash", os.path.join(DEPLOY, "add-rgw.sh"), "primary"], user=True, timeout=1800)
    sh(["bash", os.path.join(BASE, "rgw-users.sh")], user=True)
    e1.wait_clean()
    e2.record()
    ev("deployed", fsid=e1.state_get("fsid"))


def pool_id(d):
    st = json.load(open(os.path.join(d, "state.json")))
    if st["fsid"] != e1.state_get("fsid"):
        raise SystemExit("the running cluster is not this run's")
    return st["pool_id"]


def meta(d, tag):
    pid, osds = pool_id(d), osd_hosts()
    push(osds)
    each(osds, lambda o, h: sh([CEPH, "tell", "osd." + o, "compact"], timeout=1800))
    time.sleep(5)
    db = {}
    for o in osds:
        b = json.loads(sh([CEPH, "tell", "osd." + o, "perf", "dump"], quiet=True).stdout)["bluefs"]
        db[o] = {k: b[k] for k in ("db_used_bytes", "slow_used_bytes", "wal_used_bytes") if k in b}
    df = cj("osd", "df")["nodes"]
    sh([CEPH, "osd", "set", "noout"])
    for o, h in osds.items():
        on(h, "systemctl stop rv-ceph@osd." + o, timeout=900)
    try:
        rows = each(osds, lambda o, h: [x for x in tool(o, h, ("owrestore.py", "--no-read --pool %d" % pid)) if x["kind"] == "meta"][0])
    finally:
        for o, h in osds.items():
            on(h, "systemctl start rv-ceph@osd." + o, timeout=900)
        time.sleep(15)
        sh([CEPH, "osd", "unset", "noout"])
    e1.wait_clean()
    RUN["meta_" + tag] = {"t": time.time(), "disk": rows, "bluefs": db, "osd_df": df}
    ev("meta_" + tag, objects={o: r["meta_objects"] for o, r in rows.items()}, records={o: r["records"] for o, r in rows.items()},
       db_mb={o: round((x["db_used_bytes"] + x.get("slow_used_bytes", 0)) / 1e6, 1) for o, x in db.items()})


def final(d):
    pools = {"s6": pool_id(d)}
    if os.path.exists(os.path.join(d, "rgw.json")):
        pools["rgw"] = json.load(open(os.path.join(d, "rgw.json")))["pool_id"]
    push(osd_hosts())

    def scan(osds):
        def one(o, h):
            v = tool(o, h, ("vault-scan.py", "--pools " + ",".join(map(str, pools.values()))))
            res = {"vault": v}
            for n, p in pools.items():
                res[n] = [x for x in tool(o, h, ("owrestore.py", "--pool %d" % p)) if x["kind"] == "record"]
            for n, x in res.items():
                with open(os.path.join(d, "full-%s-osd%s.jsonl" % (n, o)), "w") as f:
                    f.writelines(json.dumps(y) + "\n" for y in x)
            ent = [x for x in v if x.get("vname", "").startswith("rv1_")]
            rec = [x for x in v if x.get("vname", "").startswith("rvow1_")]
            out = {"entries": len(ent), "entries_not_read": sum(not x["read_ok"] for x in ent),
                   "records": len(rec), "records_not_read": sum(not x["read_ok"] for x in rec),
                   "other_lines": len(v) - len(ent) - len(rec)}
            for n in pools:
                out[n] = {"records": len(res[n]), "retained_bytes": sum(x["d_bytes"] for x in res[n]),
                          "retained_4k_rounded": sum(x["d_footprint"] for x in res[n]),
                          "epoch_start_object_bytes": sum(x["size0"] for x in res[n]),
                          "not_read": sum(not x["read_ok"] for x in res[n])}
            return out
        return each(osds, one)
    f = e2.fsck_all(scan)
    RUN["final"] = f
    tot = {n: {k: sum(x[n][k] for x in f["scan"].values()) for k in ("records", "retained_bytes", "epoch_start_object_bytes", "not_read")} for n in pools}
    ev("final", fsck_all_clean=f["all_clean"], totals=tot,
       vault={k: sum(x[k] for x in f["scan"].values()) for k in ("entries", "entries_not_read", "records", "records_not_read", "other_lines")})


def main():
    step, d = sys.argv[1], os.path.abspath(sys.argv[2])
    os.makedirs(os.path.join(d, "slot"), exist_ok=True)
    p = os.path.join(d, "slot", "run.json")
    if os.path.exists(p):
        RUN.update(json.load(open(p)))
    RUN.update(dir=os.path.join(d, "slot"), experiment="S6 slot")
    RUN.setdefault("repo_commit", sh(["git", "-C", e1.REPO, "rev-parse", "HEAD"], check=False, user=True).stdout.strip())
    {"deploy": deploy, "before": lambda x: meta(x, "before"), "after": lambda x: meta(x, "after"), "final": final}[step](d)
    e1.save()


if __name__ == "__main__":
    main()
