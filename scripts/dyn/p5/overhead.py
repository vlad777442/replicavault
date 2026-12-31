#!/usr/bin/env python3
"""Phase 5, client overhead on config B (notes/dyn/phase5-protocol.md). On node0, through run.sh:
  run.sh overhead.py legs --out DIR      the six legs: rc dynF dynD, then dynD dynF rc
  run.sh overhead.py leg --system S --leg N --out DIR [--smoke]
  run.sh overhead.py legsrp --setting S --limit N --out DIR    RP_CRITERIA.md: off on on off, idle then releasing
Systems: rc (8fa1b44), dynF (dyn build, pools fixed), dynD (dyn build, pools dynamic).
One leg: a new cluster (E2's way: OSD_SERIAL=1, the first leg's PG layout), a 100 GiB image, five
rounds of the three workloads with E2's bench.py, then a deep fsck of every OSD."""
import argparse, json, os, re, sys, time
HERE = os.path.dirname(os.path.abspath(__file__))
EV = os.path.abspath(os.path.join(HERE, "..", "..", "eval"))
assert open("/var/emulab/boot/nickname").read().strip() == "node0.vlad777-332410.scidm-PG0"
sys.path[:0] = [EV, EV + "/bench"]
import e1, e2  # noqa: E402
from e1 import RUN, CEPH, DEPLOY, ev, sh, cj, on  # noqa: E402
HOSTS = ["node1", "node2", "node3", "node4"]
BUILD = {"rc": "rc-eval", "dynF": "dyn", "dynD": "dyn", "rcNP": "rc-eval", "dynDNP": "dyn",
         "rpOffIdle": "rp", "rpOnIdle": "rp", "rpOffRel": "rp", "rpOnRel": "rp"}
# three pools of 128 PGs exceed mon_max_pg_per_osd on config B's four OSDs; no workload here uses
# bench-rados, but bench.py insists that it exists: idle, 32 PGs
POOLS = (("bench-rbd", "rbd"), ("bench-del", "rados"), ("bench-rados", "rados"))
PGS = {"bench-rados": "32"}
WL = ["rbd-randwrite-4k", "rbd-mix-4k", "rados-delete"]
PROFILE = "rv-full-wallep"
# NP, added after the six legs: no periodic reclaimer pass within a leg (rv_reclaim_interval 1 day; a
# pass still runs at start, on a policy change and when an entry falls due, 2 h after it is made)
NP = "rv-full-wallep-np"
RPPROF = "rv-rp-legs"
# the rp build (RP_CRITERIA.md): what build_rp.sh made on this node
RP_COMMIT = next((l.split("=")[1].strip()[:12] for l in open("/opt/ceph-rp/BUILDINFO") if l.startswith("commit=")), None) if os.path.exists("/opt/ceph-rp/BUILDINFO") else None
DYN = "mode = dynamic\nw = 1h\nhistory = 3d\nk = 30\nfloor = 0.1%\nincident = 14d\ncap = 200G\n"


def policy(sections, default="2h 2h 0"):
    """install root:root on every OSD host; sections: {pool id: text}"""
    t = "[global]\nversion = 1\nfreeze = false\nvault_warn_ratio = 0.9\n\n[default]\nwindows = %s\n" % default
    t += "".join("\n[pool %d]\n%s" % x for x in sorted(sections.items()))
    for h in HOSTS:
        sh(["ssh", "-o", "BatchMode=yes", "root@" + h, "cat > /etc/ceph/.p.new && chown root:root /etc/ceph/.p.new && "
            "chmod 644 /etc/ceph/.p.new && mv /etc/ceph/.p.new /etc/ceph/replicavault-policy.conf"], input=t)
    RUN.setdefault("policies", []).append([time.time(), t])


def sampler(start, name="cpu"):
    f = "/root/p5-%s.jsonl" % name
    for h in HOSTS:
        on(h, "systemctl stop p5cpu 2>/dev/null; true")
        if start:
            sh(["scp", "-q", HERE + "/cpusample.py", "root@%s:/root/" % h])
            on(h, "rm -f %s; systemd-run -q --unit=p5cpu --collect python3 /root/cpusample.py %s" % (f, f))
        else:
            open(os.path.join(RUN["dir"], "%s-%s.jsonl" % (name, h)), "w").write(on(h, "cat " + f).stdout)


def osd_log(pat):
    """not the per-object lines: thousands a second would push everything else out of the tail"""
    return {h: on(h, "grep -ahvE 'replicavault: (vaulted|retained) pool=' /var/log/ceph/ceph-osd.*.log | grep -aE '%s' | tail -400" % pat, check=False).stdout.splitlines() for h in HOSTS}


def profile_np():
    d = DEPLOY + "/profiles/"
    t = open(d + PROFILE + ".conf").read()
    assert t.count("rv_reclaim_interval = 60\n") == 1
    open(d + NP + ".conf", "w").write(t.replace("rv_reclaim_interval = 60\n", "rv_reclaim_interval = 86400\n"))


def profile_rp(names, sleep, limit):
    """the setting the sweep selected, the same in both modes: only the option differs"""
    d = DEPLOY + "/profiles/"
    t = open(d + PROFILE + ".conf").read()
    for k, v in (("rv_reclaim_sleep", sleep), ("rv_reclaim_max_per_pass", limit)):
        t, n = re.subn(r"(?m)^%s = .*$" % k, "%s = %s" % (k, v), t)
        assert n == 1, k
    open(d + RPPROF + ".conf", "w").write(t + "rv_reclaim_names_first = %s\n" % ("true" if names else "false"))


def fresh(build, layout=None, pools=POOLS, pg="128", profile=PROFILE):
    """tear down what is there (its fsid checked), create config B, the pools, and the fixed layout"""
    if os.path.exists(e1.STATE):
        fsid = e1.state_get("fsid")
        got = sh([CEPH, "fsid"], quiet=True, check=False, timeout=60).stdout.strip()
        if got not in ("", fsid):
            raise SystemExit("the running cluster is not " + fsid)
        sh(["bash", DEPLOY + "/teardown.sh", "--fsid", fsid], user=True, timeout=3600)
        for h in HOSTS:
            on(h, "mkdir -p /var/log/ceph/old; cd /var/log/ceph; for f in *.log; do [ -e $f ] && mv $f old/%s-$f; done; true" % fsid)
        ev("torn_down", fsid=fsid)
    if profile == NP:
        profile_np()
    sh(["env", "OSD_SERIAL=1", "bash", DEPLOY + "/create-cluster.sh", "B", build, profile], user=True, timeout=3600)
    ev("cluster_created", fsid=e1.state_get("fsid"), build=build, profile=profile)
    want = {"rc-eval": "8fa1b4498c1d", "dyn": "3b5dd4b7aeea", "rp": RP_COMMIT}[build]
    got = {h: on(h, "grep ^commit= /opt/ceph/BUILDINFO").stdout.strip() for h in HOSTS}
    if any(want not in v for v in got.values()):
        raise SystemExit("wrong build: %s" % got)
    ids = {}
    for p, app in pools:
        sh([CEPH, "osd", "pool", "create", p, PGS.get(p, pg)])
        sh([CEPH, "osd", "pool", "set", p, "pg_autoscale_mode", "off"])
        sh([CEPH, "osd", "pool", "application", "enable", p, app])
        if app == "rbd":
            sh([e1.RBD, "pool", "init", p])
    e1.wait_clean()
    if layout:
        e2.balance(layout)
    for f in ("noscrub", "nodeep-scrub"):
        sh([CEPH, "osd", "set", f])
    for p in cj("osd", "pool", "ls", "detail"):
        ids[p["pool_name"]] = p["pool_id"]
    return ids


def one(a, w, k):
    path = os.path.join(RUN["dir"], "%s-%s-run%d.json" % (a.system, w, k))
    extra = ["--warmup", 1, "--runtime", 5, "--settle-max", 20] if a.smoke else []
    n = 5000 if a.smoke else 300000
    for attempt in (1, 2):
        if w == "rados-delete":
            e2.bench("prep", "--workload", w, "--count", n)
        r = e2.bench("run", "--workload", w, "--system", a.system, "--run", k, "--out", RUN["dir"], *extra,
                     *(["--count", n] if w == "rados-delete" else []), check=False)
        j = json.load(open(path)) if os.path.exists(path) else {}
        x = j.get("result") or {}
        ok = r.returncode == 0 and x.get("ops_per_s", 0) > 0 and (x.get("errors") or 0) <= x.get("ops", 1e9) / 1000 \
            and j["meta"]["osds_up"] == 4
        ev("run", workload=w, k=k, ok=ok, ops_s=round(x.get("ops_per_s", 0), 1), p50=(x.get("lat_ms") or {}).get("p50"),
           p99=(x.get("lat_ms") or {}).get("p99"), health=j.get("health_after"),
           settle=(j.get("meta", {}).get("settle") or {}).get("waited_s"))
        if ok:
            return
        if os.path.exists(path):
            os.replace(path, path[:-5] + "-failed%d.json" % attempt)
    raise RuntimeError("%s run %d failed twice: %s" % (w, k, (r.stdout + r.stderr)[-500:]))


def leg(a):
    d = os.path.join(os.path.abspath(a.out), "leg%d-%s" % (a.leg, a.system))
    if os.path.exists(d + "/run.json") and json.load(open(d + "/run.json")).get("ended"):
        return print("leg %d done already" % a.leg)
    if os.path.exists(d):
        os.rename(d, d + "-aborted-%d" % time.time())
    os.makedirs(d)
    RUN.clear()
    RUN.update(dir=d, experiment="P5-overhead", system=a.system, leg=a.leg, smoke=a.smoke, started=time.time())
    rp = a.system.startswith("rp")
    if rp:
        profile_rp(a.system.startswith("rpOn"), a.setting, a.limit)
        RUN["setting"] = {"sleep": a.setting, "limit": a.limit}
    ids = fresh(BUILD[a.system], a.out + "/layout.json", profile=RPPROF if rp else NP if a.system.endswith("NP") else PROFILE)
    sec = {}
    if a.system.startswith("dynD"):
        sec = {ids["bench-rbd"]: "windows = 2h 2h 0\ngroup = rbd\n" + DYN, ids["bench-del"]: "windows = 2h 2h 0\ngroup = pool\n" + DYN}
    # idle: nothing falls due within a leg. Releasing: windows of 20 min, a leg is about 48
    policy(sec, *(["20m 20m 0"] if a.system.endswith("Rel") else []))
    time.sleep(45)
    if rp:
        for i in range(4):
            for k, v in (("rv_reclaim_names_first", "true" if a.system.startswith("rpOn") else "false"), ("rv_reclaim_sleep", a.setting), ("rv_reclaim_max_per_pass", a.limit)):
                got = json.loads(sh([CEPH, "tell", "osd.%d" % i, "config", "get", k, "-f", "json"], quiet=True).stdout)[k]
                assert got == v if isinstance(v, str) else abs(float(got) - v) < 1e-9, (i, k, got, v)
    sampler(True)
    e2.bench("prep", "--workload", "rbd-randwrite-4k", "--image-size", "2G" if a.smoke else "100G")
    ev("image_filled")
    e2.record()
    for k in range(1, (1 if a.smoke else 5) + 1):
        for w in WL:
            one(a, w, k)
        RUN.setdefault("df", {})[str(k)] = {"df": cj("df"), "osd_df": cj("osd", "df")}
        ev("round_done", k=k, health=sh([CEPH, "health"], quiet=True).stdout.strip(),
           used=[round(o["utilization"], 1) for o in RUN["df"][str(k)]["osd_df"]["nodes"]])
    sampler(False)
    RUN["counters"] = {str(o): sh([CEPH, "tell", "osd.%d" % o, "rv", "counters", "dump"], check=False, quiet=True).stdout for o in cj("osd", "ls")}
    RUN["rv_log"] = osd_log("replicavault|census")
    if rp:
        # one log line per item released; shows that the leg was idle, or releasing, as intended. No check rests on it
        RUN["released_lines"] = {h: sum(map(int, on(h, "grep -ahc 'released path=release_' /var/log/ceph/ceph-osd.*.log", check=False).stdout.split())) for h in HOSTS}
    n = sum("census of pool" in l for v in RUN["rv_log"].values() for l in v)
    if (n > 0) != a.system.startswith("dynD"):
        raise RuntimeError("%d census lines on %s: not the mode intended" % (n, a.system))
    RUN["cluster_warnings"] = [l for l in sh([CEPH, "log", "last", "10000", "warn", "cluster"], check=False, quiet=True).stdout.splitlines() if "replicavault" in l]
    RUN["crashes"] = sh([CEPH, "crash", "ls", "-f", "json"], check=False).stdout[-2000:]
    RUN["final_fsck"] = e2.fsck_all()
    if not RUN["final_fsck"]["all_clean"]:
        raise RuntimeError("fsck")
    RUN["ended"] = time.time()
    ev("leg_done", system=a.system, leg=a.leg, minutes=round((RUN["ended"] - RUN["started"]) / 60))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["legs", "legsnp", "legsrp", "leg"])
    ap.add_argument("--out", required=True)
    ap.add_argument("--system", choices=sorted(BUILD))
    ap.add_argument("--leg", type=int, default=0)
    ap.add_argument("--smoke", action="store_true")
    ap.add_argument("--setting", type=float, default=1.0)
    ap.add_argument("--limit", type=int, default=10000)
    ap.add_argument("--only", choices=["idle", "rel"], help="legsrp: half of the legs")
    a = ap.parse_args()
    a.out = os.path.abspath(a.out)
    os.makedirs(a.out, exist_ok=True)
    if a.cmd == "leg":
        return leg(a)
    if a.cmd == "legsrp":
        for a.leg, a.system in enumerate(["rpOffIdle", "rpOnIdle", "rpOnIdle", "rpOffIdle", "rpOffRel", "rpOnRel", "rpOnRel", "rpOffRel"], 1):
            if a.only and not a.system.lower().endswith(a.only):
                continue
            leg(a)
        return print("RPLEGSDONE", flush=True)
    six = ["rc", "dynF", "dynD", "dynD", "dynF", "rc"]
    for a.leg, a.system in (enumerate(six, 1) if a.cmd == "legs" else enumerate(["rcNP", "dynDNP", "dynDNP", "rcNP"], 7)):
        leg(a)
    print("LEGSDONE" if a.cmd == "legs" else "NPLEGSDONE", flush=True)


if __name__ == "__main__":
    main()
