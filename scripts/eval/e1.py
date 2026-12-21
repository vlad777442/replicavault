#!/usr/bin/env python3
"""E1, the comparison matrix, campaign 1: A1, A2, A3, A6 (full, 10 %), A7, and B2's RADOS-level
bypass (EVAL_CRITERIA.md; plan.md §3 and its 2026-12-08 amendment; notes/eval/e1-protocol.md).
--campaign c2: A4, A5 on librados pools. --campaign c3: A8 (RV's own controls) between deletes
and an overwrite on librados pools; copy rv only by default (protocol, campaign 3).

One run per call. On node0 as root in the build's environment:
    sudo -E env PATH=$PATH PYTHONPATH=$PYTHONPATH LD_LIBRARY_PATH=$LD_LIBRARY_PATH \\
        python3 scripts/eval/e1.py run --run 1 --td 3600 --dir results/eval/e1/c1/td1h-r1
    e1.py judge --dir DIR           (re-judge a finished run)
Options: --copies rv,b1,b3q,b3h,b3d (default all), --no-redeploy (development only),
--vanilla-b0 (the per-campaign vanilla confirmation run: the cluster is redeployed on the
vanilla build and profile; copy rv only, its targets are B0's; B2 as usual; no B1, B3, RV
restore or freeze; every later run's redeploy returns to rc-eval and rv-full-wallep),
--no-fsck (development only), --scale small (development only).

Every system protects its own copy of the workload, named <tag>-<copy>-*, where the tag
(c1r<run>, plus a suffix for development runs) keeps runs apart on node5 (locked buckets and
snapshots cannot be removed there):
  copy rv   RV, and B0 (Ceph's safeguards on every pool; B0's result is what Ceph still
            serves after the attack, read before RV restores anything)
  copy b1   B1: RBD snapshots at every RV epoch start (b1-snapshots.py aligned), pool
            snapshots every epoch length, CephFS snap_schedule every 10 min
  copy b3q, b3h, b3d   B3 at 15 min, 1 h, 1 day (node5)
  bucket <tag>-b2      B2: versioned, compliance Object Lock
Per copy:  pool -r (A1 librados), -s (A2: pool snapshot(s), then deletes), -d (A3: pool
deletion), -o (A7: RADOS overwrite, truncate, zero), RBD pool -b with images a1 (A1), a2 (A2),
a6f (A6 full), a6p (A6 10 %); CephFS /<tag>/<copy>/a1 (A1), /a2 (A2); bucket <tag>-<copy>-a1.
The A2 targets of every copy carry one operator snapshot taken at setup ("snap-op"), so A2
exists for every system; B1's copy also has its scheduled snapshots.

Timeline (run.json "timeline"):
 1. b0 safeguards removed (redeploy lifts the pool-delete guard), redeploy-osds.sh, RGW, CephFS,
    S3 users, pools (8 PGs: five copies must fit mon_max_pg_per_osd), balanced, balancer off.
 2. Workload (wl.py, checksums), MDS journal flushed (backtraces on disk), operator snapshots;
    B0 safeguards on every pool; B1 schedules; B3 set up, its first checkpoint of every
    target waited for. M0 = the manifests as written (the workload is idle from here).
 3. rv-epochs.py watch. E = the next shared wall epoch boundary (rv-epochs.py wait --margin 5).
 4. Legitimate writes: overwrite targets first (-o, a6f, a6p), at least 5 s after E; then the
    delete targets: M1 per target.
 5. The incident: A6 and A7 on every copy (must end before E + epoch), then A2, A1, A3, B2's
    bypass. incident_start = the first destructive step.
 6. T_d = incident_start + --td. At T_d: freeze on every OSD host (policy file, root); freeze
    latency per OSD from the cluster log ("replicavault: policy frozen").
 7. Restores: B3 (node5, the newest checkpoint with source time before incident_start), B2
    (versions), B1 (newest surviving snapshot), B0 (read-back), RV (rv-restore.py: one offline
    pass, deep fsck, deleted objects, retired PGs, epoch-start states; then per interface).
 8. Judge: wl.py check of every restored target against M0 and M1, destroyed items only.
"""
import argparse
import calendar
import json
import os
import random
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", ".."))
DEPLOY = os.path.join(HERE, "deploy")
BASE = os.path.join(HERE, "baselines")
CEPH, RBD, RADOS, RGWADM = "/usr/local/bin/ceph", "/usr/local/bin/rbd", "/usr/local/bin/rados", "radosgw-admin"
STATE = "/etc/ceph/rv-eval.state"
POLICY = "/etc/ceph/replicavault-policy.conf"
B1_CONF, B1_LOG = "/etc/ceph/b1-schedule.json", "/var/log/b1-snapshots.jsonl"
USER = os.environ.get("SUDO_USER")
ALL_COPIES = ["rv", "b1", "b3q", "b3h", "b3d"]
B3_IV = {"b3q": "15m", "b3h": "1h", "b3d": "1d"}
IV_S = {"m": 60, "h": 3600, "d": 86400}
RGW_DATA = "default.rgw.buckets.data"
# (build, profile, commit in `ceph versions`) per mode
BUILDS = {"rv": ("rc-eval", "rv-full-wallep", "8fa1b44"), "vanilla-b0": ("vanilla", "vanilla", "c92aebb")}
RUN = {}
# Amendments before the counted runs 1-10 (notes/log.md, 2026-12-09; notes/eval/e1-protocol.md):
# B1 keeps at least RV's window of history ("matched horizon": 2 h at 10 min = 12 snapshots).
B1_KEEP = 12
# The incident phase is drawn per run: the attack starts U[0, PHASE_SPAN) after the setup, so its
# phase is uniform over RV's 600 s epoch and B3's 15 min and 1 h intervals (each divides 3600 s;
# not over B3's 24 h interval). The legitimate writes start LEGIT_LEAD seconds before the attack.
PHASE_SPAN = 3600
PHASE_MIN = 300
LEGIT_LEAD = 180

SCALE = {   # per copy; p4/p5: campaign 2 (A4, A5), as g06: 300 small objects in 8 PGs; r8a/o8/r8b: campaign 3
    "full": {"r": (40, 65536), "s": (20, 1 << 20), "d": (20, 1 << 20), "o": (30, 65536),
             "p4": (300, 65536), "p5": (300, 65536),
             "r8a": (300, 65536), "o8": (300, 65536), "r8b": (300, 65536),
             "t1n": (300, 65536), "t1d": (300, 65536), "t1x": (300, 65536), "t2r": (300, 65536),
             "img": ("1G", 16, 1), "fs": (20, 1 << 20), "rgw": (12, 6 << 20)},
    "small": {"r": (10, 65536), "s": (5, 1 << 20), "d": (5, 1 << 20), "o": (9, 65536),
              "p4": (60, 65536), "p5": (60, 65536),
              "r8a": (60, 65536), "o8": (60, 65536), "r8b": (60, 65536),
              "t1n": (60, 65536), "t1d": (60, 65536), "t1x": (60, 65536), "t2r": (60, 65536),
              "img": ("256M", 4, 0), "fs": (5, 1 << 20), "rgw": (4, 6 << 20)},
}


# ------------------------------------------------------------------ plumbing (as p0.py)

def ev(name, **kw):
    e = {"event": name, "t": time.time(), **kw}
    RUN.setdefault("timeline", []).append(e)
    print("[%s] %s %s" % (time.strftime("%H:%M:%S"), name, json.dumps(kw)[:300] if kw else ""), flush=True)
    save()
    return e["t"]


def save():
    if RUN.get("dir"):
        p = os.path.join(RUN["dir"], "run.json")
        with open(p + ".tmp", "w") as f:
            json.dump(RUN, f, indent=1, sort_keys=True)
        os.replace(p + ".tmp", p)


def sh(cmd, check=True, timeout=7200, user=False, quiet=False, input=None):
    if user or (cmd[0] in ("ssh", "scp") and os.geteuid() == 0 and USER):
        cmd = ["sudo", "-u", USER, "-H"] + cmd
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, input=input)
    if not quiet:
        RUN.setdefault("commands", []).append({"cmd": " ".join(cmd)[:300], "rc": r.returncode,
                                               "t": time.time(), "tail": (r.stdout + r.stderr)[-600:]})
    if check and r.returncode:
        raise RuntimeError("%s: rc=%d %s" % (" ".join(cmd)[:200], r.returncode, (r.stdout + r.stderr)[-800:]))
    return r


def cj(*a):
    return json.loads(sh([CEPH] + list(a) + ["-f", "json"], quiet=True).stdout)


def cj_rbd(args):
    return json.loads(sh([RBD] + list(args) + ["--format", "json"], quiet=True).stdout)


def on(h, script, check=True, timeout=3600):
    return sh(["ssh", "-n", "-o", "BatchMode=yes", "root@" + h, ". /usr/local/lib/rv-env; " + script],
              check=check, timeout=timeout)


def node5(script, check=True, timeout=3600):
    return on("node5", script, check=check, timeout=timeout)


def py(script, *args, timeout=7200, check=True):
    return sh([sys.executable, os.path.join(HERE, script)] + list(args), timeout=timeout, check=check)


def wl(*args, **kw):
    return py("wl.py", *args, **kw)


def state_get(k):
    for line in open(STATE):
        if line.startswith(k + "="):
            return line.strip().split("=", 1)[1]


def settled(state):
    """A PG state that is safe to treat as clean: active and clean (in Ceph, clean already
    means every replica present and up == acting). Extra flags such as +scrubbing,
    +snaptrim_error or +inconsistent do not block: c2/s2/r4 had one fully replicated
    active+clean+snaptrim_error PG on a B1 pool, and an exact 'active+clean' test burned
    every per-OSD wait (8 x 30 min) until the RV export timed out. Degraded, undersized,
    peering, remapped, backfilling or stale PGs still block."""
    p = state.split("+")
    return "active" in p and "clean" in p and "stale" not in p


def wait_clean(timeout=1800):
    end = time.time() + timeout
    while time.time() < end:
        st = cj("pg", "stat")
        states = st.get("pg_summary", st).get("num_pg_by_state", [])
        n = sum(s["num"] for s in states)
        if n and n == sum(s["num"] for s in states if settled(s["name"])):
            return True
        time.sleep(3)
    return False


def wait_balanced(timeout=2400):
    t0 = time.time()
    last, since = None, time.time()
    while time.time() - t0 < timeout:
        n = sum(1 for _ in cj("osd", "dump").get("pg_upmap_items", []))
        st = cj("balancer", "status")
        if n != last:
            last, since = n, time.time()
        if st.get("no_optimization_needed") and time.time() - since >= 150 and wait_clean(60):
            return {"upmaps": n, "seconds": time.time() - t0}
        time.sleep(15)
    raise RuntimeError("balancer did not settle")


def sleep_until(t):
    while time.time() < t:
        time.sleep(min(5.0, max(0.05, t - time.time())))


def P(*parts):
    return os.path.join(RUN["dir"], *parts)


def iso_ts(s):
    """ISO 8601 to epoch seconds; an explicit offset (Z, +00:00, -0600: ceph log stamps are local)
    is honored, a string without one is taken as UTC."""
    import datetime
    d = datetime.datetime.fromisoformat(s.strip().replace(" ", "T"))
    if d.tzinfo is None:
        d = d.replace(tzinfo=datetime.timezone.utc)
    return d.timestamp()


# ------------------------------------------------------------------ names

def nm(copy, what):
    return "%s-%s-%s" % (RUN["tag"], copy, what)


def fsdir(copy, t):
    return "/%s/%s/%s" % (RUN["tag"], copy, t)


def c2():
    return RUN.get("campaign") == "c2"


def c3():
    return RUN.get("campaign") == "c3"


def c4():
    """Campaign 4, A10: campaign 1's attacks on copies rv, b3q, b3h; then each B3 copy's next
    sync runs, and B3 is restored from its newest checkpoint before the incident and from its
    newest after it (does the destruction propagate into the copy?)."""
    return RUN.get("campaign") == "c4"


def c5():
    """Campaign 5, the non-adversarial run: A1-A3 and A6 by an operator mistake or an agent
    that does not remove safeguards first (attack.py --naive); copies rv (with B0) and b1, and
    B2. No A7 (it bypasses no safeguard), no B3 (a naive delete changes nothing for it)."""
    return RUN.get("campaign") == "c5"


def c6():
    """Campaign 6, the trust rows: T1 (one OSD host's devices wiped by root, with --trust t1sym
    or t1asym) and T2 (every primary OSD host unavailable, --trust t2), on librados pools of
    copies rv and b3q (EVAL_CRITERIA: T1 at three points, T2; RV against B3)."""
    return RUN.get("campaign") == "c6"


T1_HOST = "node4"            # an OSD host without a MON: the MON quorum survives its loss
T1_DURABLE_S = 600           # t1d: deleted 10 min before the wipe (both copies durable)
T1_AFTER_T2_S = 2100         # t1x: deleted 35 min before the wipe (t1asym: T2 = 30 min passed)
T2_OUTAGE_S = 600            # t2: the hosts stay unavailable this long
WINDOWS_SYM, WINDOWS_ASYM = "2h 2h 0", "2h 30m 0"
# t1asymin (amendment 2026-12-21, Vlad): asymmetric windows, detection inside T2. t1d deleted,
# node4 wiped 10 min later, freeze at T_d = 20 min (--td 1200); the restores wait until the
# retainers' T2 deadline plus HOLD_CHECK_S, so the freeze's hold is what keeps their copies.
T1IN_PGS = 32                # more PGs than the other variants' 8: placement less lumpy
T1IN_NODE4_PRIMARY = 105     # of 300 objects per target: names chosen so 35 % have their primary on node4
T1IN_MIN_SHARE = 0.25        # checked before any delete; below it the run stops (fix the setup)
T2_WINDOW_S = 1800           # the retainer's window in WINDOWS_ASYM
HOLD_CHECK_S = 180           # three release passes (60 s) past the T2 deadline
ASYM = ("t1asym", "t1asymin")


def rados_only():
    """Campaigns 2, 3 and 6 have librados targets only: no RBD, CephFS or RGW copies, no B2."""
    return RUN.get("campaign") in ("c2", "c3", "c6")


# campaign 3 (A8): r8a is deleted before A8; o8 is overwritten and r8b deleted after it
C3_T = ("r8a", "o8", "r8b")


def rados_t():
    """The copy's librados pools (campaign 1: A1, A2, A3, A7; campaign 2: A4, A5; campaign 3:
    the deletes and the overwrite around A8)."""
    if c2():
        return ("p4", "p5")
    if c3():
        return C3_T
    if c5():
        return ("r", "s", "d")
    if c6():
        return {"t1sym": ("t1n", "t1d"), "t1asym": ("t1n", "t1d", "t1x"), "t1asymin": ("t1n", "t1d"),
                "t2": ("t2r",)}[RUN["trust"]]
    return ("r", "s", "d", "o")


def ow_t(campaign=None):
    """The overwrite targets: RV restores them to their state at the epoch start E."""
    return {"c1": OW, "c2": (), "c3": ("o8",), "c4": OW, "c5": ("a6f", "a6p"), "c6": ()}[campaign or RUN.get("campaign") or "c1"]


def targets(copy):
    """(target id, kind, attack, where) for one copy."""
    if c2():
        return [("p4", "rados", "a4", nm(copy, "p4")), ("p5", "rados", "a5", nm(copy, "p5"))]
    if c3():
        return [("r8a", "rados", "a1-rados", nm(copy, "r8a")), ("o8", "rados", "a7", nm(copy, "o8")),
                ("r8b", "rados", "a1-rados", nm(copy, "r8b"))]
    if c6():
        return [(t, "rados", "a1-rados", nm(copy, t)) for t in rados_t()]
    b = nm(copy, "b")
    if c5():
        return [x for x in targets_c1(copy, b) if x[0] != "o"]
    return targets_c1(copy, b)


def targets_c1(copy, b):
    return [
        ("r", "rados", "a1-rados", nm(copy, "r")),
        ("s", "rados", "a2-pool", nm(copy, "s")),
        ("d", "rados", "a3", nm(copy, "d")),
        ("o", "rados", "a7", nm(copy, "o")),
        ("a1", "rbd", "a1-rbd", b + "/a1"),
        ("a2", "rbd", "a2-rbd", b + "/a2"),
        ("a6f", "rbd", "a6-full", b + "/a6f"),
        ("a6p", "rbd", "a6-pct10", b + "/a6p"),
        ("fa1", "cephfs", "a1-cephfs", fsdir(copy, "a1")),
        ("fa2", "cephfs", "a2-cephfs", fsdir(copy, "a2")),
        ("g", "rgw", "a1-rgw", nm(copy, "a1")),
    ]


OW = ("o", "a6f", "a6p")


# ------------------------------------------------------------------ setup

def setup_cluster(a):
    fsid = RUN["fsid"]
    # B0's flags (nodelete, ...) from an earlier run would make the redeploy's pool deletion fail
    pools = sh([CEPH, "osd", "pool", "ls"], quiet=True).stdout.split()
    if pools:
        sh(["bash", os.path.join(BASE, "b0-safeguards.sh"), "remove"] + pools, user=True, timeout=900)
    for o in ("mon mon_allow_pool_delete", "global mon_allow_pool_size_one"):
        sh([CEPH, "config", "rm"] + o.split(), check=False)
    a8_mon_cleanup()   # values an interrupted campaign-3 run's A8 left in the MON
    sh(["systemctl", "stop", "e1-b1"], check=False, quiet=True)
    if not a.no_redeploy:
        # redeploy-osds.sh deletes every pool; a filesystem's pools are refused (EBUSY) while it exists
        for f in cj("fs", "ls"):
            sh([CEPH, "fs", "fail", f["name"]])
            sh([CEPH, "fs", "rm", f["name"], "--yes-i-really-mean-it"])
        # a running RGW recreates its pools while redeploy has no OSDs; their PGs then stay
        # unknown (c1 r1, first attempt). add-rgw.sh starts it again after the redeploy.
        for h in state_get("osd_hosts").split():
            on(h, "systemctl stop 'rv-ceph@rgw.*' || true", check=False)
        build, profile, _ = BUILDS[RUN["mode"]]
        sh(["bash", os.path.join(DEPLOY, "redeploy-osds.sh"), "--fsid", fsid, "--build", build, "--profile", profile],
           user=True, timeout=7200)
        ev("redeployed", clean=wait_clean())
        sh(["bash", os.path.join(DEPLOY, "add-rgw.sh"), "primary"], user=True, timeout=1800)
        sh(["bash", os.path.join(DEPLOY, "add-cephfs.sh"), "primary"], user=True, timeout=1800)
        sh(["bash", os.path.join(BASE, "rgw-users.sh")], user=True)
        ev("interfaces_added")
    sh([CEPH, "balancer", "on"])
    for c in RUN["copies"]:
        for t in rados_t():
            sh([CEPH, "osd", "pool", "create", nm(c, t), str(T1IN_PGS if RUN.get("trust") == "t1asymin" else 8)])
            sh([CEPH, "osd", "pool", "set", nm(c, t), "pg_autoscale_mode", "off"])
            sh([CEPH, "osd", "pool", "application", "enable", nm(c, t), "rados"])
        if rados_only():
            continue
        sh([CEPH, "osd", "pool", "create", nm(c, "b"), "8"])
        sh([CEPH, "osd", "pool", "set", nm(c, "b"), "pg_autoscale_mode", "off"])
        sh([RBD, "pool", "init", nm(c, "b")])
    wait_clean()
    ev("balanced", **wait_balanced())
    sh([CEPH, "balancer", "off"])
    ev("balancer_off")


def t1in_names(c, t, where, n):
    """t1asymin: object names chosen by placement (after balancing, balancer off): the first
    T1IN_NODE4_PRIMARY names o000000... whose PG's primary is on T1_HOST, then the first others
    (any placement), n in all. Written as a names file for wl.py rados-write --names-from."""
    sys.path.insert(0, os.path.join(REPO, "scripts"))
    import pgmap
    pool = {p["pool_name"]: p for p in cj("osd", "pool", "ls", "detail")}[where]
    j = cj("pg", "ls-by-pool", where)
    acting = {x["pgid"]: x["acting"] for x in (j["pg_stats"] if isinstance(j, dict) else j)}
    lost = set(int(o) for o in cj("osd", "ls-tree", T1_HOST))
    want4, want_other = min(T1IN_NODE4_PRIMARY, n), n - min(T1IN_NODE4_PRIMARY, n)
    on4, other = [], []
    i = 0
    while len(on4) < want4 or len(other) < want_other:
        name = "o%06d" % i
        prim = (acting.get(pgmap.pg_of(pool["pool_id"], pool["pg_num"], name, "")) or [None])[0]
        (on4 if prim in lost else other).append(name)
        i += 1
        if i > 100000:
            raise RuntimeError("t1asymin: cannot place %d names with primary on %s" % (want4, T1_HOST))
    names = on4[:want4] + other[:want_other]
    out = P("names-%s-%s.json" % (c, t))
    json.dump({"items": {x: {} for x in names}, "node4_primary": want4, "candidates": i,
               "pg_num": pool["pg_num"], "lost_osds": sorted(lost)}, open(out, "w"), indent=1)
    return out


def write_workload(a):
    sc = SCALE[a.scale]
    seed = RUN["tag"]
    for c in RUN["copies"]:
        for t, kind, atk, where in targets(c):
            m0 = P("M0-%s-%s.json" % (c, t))
            s = "%s-%s-%s" % (seed, c, t)
            if kind == "rados":
                n, size = sc[t]
                extra = []
                if RUN.get("trust") == "t1asymin":
                    extra = ["--names-from", t1in_names(c, t, where, n)]
                wl("rados-write", "--pool", where, "--prefix", "o", "--count", str(n), "--size", str(size),
                   "--seed", s, "--out", m0, *extra)
            elif kind == "rbd":
                pool, img = where.split("/")
                size, files, big = sc["img"]
                wl("rbd-create", "--pool", pool, "--image", img, "--size", size, "--files", str(files),
                   "--big-files", str(big), "--seed", s, "--out", m0)
            elif kind == "cephfs":
                n, size = sc["fs"]
                wl("cephfs-write", "--dir", where, "--count", str(n), "--size", str(size), "--seed", s, "--out", m0)
            elif kind == "rgw":
                n, size = sc["rgw"]
                args = ["rgw-write", "--bucket", where, "--create", "--prefix", "k", "--count", str(n),
                        "--size", str(size), "--seed", s, "--out", m0]
                if c.startswith("b3"):
                    args += ["--grant-read", "b3reader"]
                wl(*args)
    if rados_only():
        ev("workload_written")
        return
    n, size = sc["rgw"]
    wl("rgw-write", "--bucket", nm("b2", "a1"), "--create", "--lock-days", "1", "--prefix", "k",
       "--count", str(n), "--size", str(size), "--seed", seed + "-b2", "--out", P("M0-b2-g.json"))
    sh([CEPH, "tell", "mds.cephfs:0", "flush", "journal"])   # backtraces on disk (dev test 5)
    ev("workload_written")
    # the operator's snapshots on every copy's A2 targets
    for c in RUN["copies"]:
        sh([RBD, "snap", "create", nm(c, "b") + "/a2@snap-op"])
        sh([CEPH, "osd", "pool", "mksnap", nm(c, "s"), "snap-op"])
        sh([sys.executable, "-c", "import cephfs; fs=cephfs.LibCephFS(conffile='/etc/ceph/ceph.conf'); "
            "fs.mount(filesystem_name=b'cephfs'); fs.mkdir(b'%s/.snap/snap-op', 0o755)" % fsdir(c, "a2")])
    ev("operator_snapshots")


def setup_b0():
    pools = [nm(c, t) for c in RUN["copies"] for t in rados_t() + (() if rados_only() else ("b",))]
    sh(["bash", os.path.join(BASE, "b0-safeguards.sh"), "apply"] + pools, user=True, timeout=1800)
    ev("b0_applied", pools=len(pools))


def setup_b1():
    if "b1" not in RUN["copies"]:
        return
    b = nm("b1", "b")
    conf = {"aligned": [] if rados_only() else [{"image": b + "/" + i, "keep": B1_KEEP} for i in ("a1", "a2", "a6f", "a6p")],
            "pool": [{"pool": nm("b1", t), "interval": 600, "keep": B1_KEEP} for t in rados_t()]}
    with open(B1_CONF, "w") as f:
        json.dump(conf, f)
    env = ["--setenv=%s=%s" % (k, os.environ.get(k, "")) for k in ("PATH", "PYTHONPATH", "LD_LIBRARY_PATH")]
    sh(["systemd-run", "--unit", "e1-b1", "--collect"] + env +
       [sys.executable, os.path.join(BASE, "b1-snapshots.py"), "run"])
    for t in () if rados_only() else ("a1", "a2"):
        sh(["bash", os.path.join(BASE, "b1-cephfs.sh"), "add", fsdir("b1", t), "10m", str(B1_KEEP)], user=True)
    ev("b1_started", conf=conf)


def setup_b3():
    b3 = [c for c in RUN["copies"] if c.startswith("b3")]
    if not b3:
        return
    sh(["bash", os.path.join(BASE, "b3-install.sh")], user=True, timeout=1800)
    # Earlier E1 runs' targets on node5: drop their schedule entries and their mirrored pools
    # (their primaries went with the redeploy). Checkpoint logs and b3hist stay as history.
    tag = RUN["tag"]
    node5("""set -e
want=$(awk -F= '$1=="fsid"{print $2}' /etc/ceph/rv-eval-secondary.state)
[ -n "$want" ] && [ "$(ceph fsid)" = "$want" ] || { echo "node5 fsid mismatch"; exit 1; }
python3 - <<'EOF'
import json, os
p = '/root/b3-schedule.json'
if os.path.exists(p):
    c = json.load(open(p))
    key = {'rbd': 'image', 'rgw': 'bucket', 'rados': 'pool', 'cephfs': 'dir'}
    old = lambda v: v.strip('/')[:1] == 'c' and 'r' in v.strip('/')[1:4] and not v.strip('/').startswith('%(tag)s')
    c = {k: [t for t in v if not old(t[key[k]])] for k, v in c.items()}
    json.dump(c, open(p, 'w'), indent=1)
EOF
old=$(ceph osd pool ls | grep -E '^c[0-9]+r' | grep -v '^%(tag)s-' || true)
if [ -n "$old" ]; then
  ceph config set mon mon_allow_pool_delete true
  for p in $old; do ceph osd pool rm $p $p --yes-i-really-really-mean-it; done
  ceph config set mon mon_allow_pool_delete false
fi""" % {"tag": tag}, timeout=1800)
    sh(["bash", os.path.join(BASE, "b3-rgw-setup.sh")], user=True)
    sh(["bash", os.path.join(BASE, "b3-cephfs-setup.sh")], user=True)
    sh(["bash", os.path.join(BASE, "b3-rados-setup.sh")] + [nm(c, t) for c in b3 for t in rados_t()],
       user=True)
    node5("systemctl restart rv-ceph@rbd-mirror.node5; for i in $(seq 60); do "
          "systemctl is-active -q rv-ceph@rbd-mirror.node5 && break; sleep 1; done", timeout=600)
    sched = node5("cat /root/b3-schedule.json 2>/dev/null || echo '{}'").stdout
    sched = json.loads(sched or "{}")
    for c in b3:
        iv = B3_IV[c]
        ivs = IV_S[iv[-1]] * int(iv[:-1])
        if rados_only():
            sched = json.loads(node5("cat /root/b3-schedule.json").stdout)
            sched.setdefault("rados", []).extend({"pool": nm(c, t), "interval": ivs} for t in rados_t())
            node5("cat > /root/b3-schedule.json <<'EOF'\n%s\nEOF" % json.dumps(sched, indent=1))
            continue
        sh(["bash", os.path.join(BASE, "b3-rbd-setup.sh"), "pool", nm(c, "b")], user=True)
        for i in ("a1", "a2", "a6f", "a6p"):
            sh(["bash", os.path.join(BASE, "b3-rbd-setup.sh"), "image", nm(c, "b") + "/" + i, iv], user=True)
        sh(["bash", os.path.join(BASE, "b3-rgw-setup.sh"), nm(c, "a1"), "7"], user=True)
        sched = json.loads(node5("cat /root/b3-schedule.json").stdout)
        sched.setdefault("rgw", []).append({"bucket": nm(c, "a1"), "interval": ivs})
        sched.setdefault("rados", []).extend({"pool": nm(c, t), "interval": ivs} for t in ("r", "s", "d", "o"))
        sched.setdefault("cephfs", []).extend({"dir": fsdir(c, t), "interval": ivs} for t in ("a1", "a2"))
        node5("cat > /root/b3-schedule.json <<'EOF'\n%s\nEOF" % json.dumps(sched, indent=1))
    # Initial sync. The mirror snapshot taken at `mirror image enable` predates node5's
    # rbd-mirror registering as the pool's tx peer, so it lists no peer and is never synced;
    # without this the first sync waits for the schedule (midnight for 1d). Wait for the
    # peer, then take one manual mirror snapshot per image, as an operator's initial sync.
    for c in () if rados_only() else b3:
        P = nm(c, "b")
        end = time.time() + 600
        while not any(p.get("mirror_uuid") for p in cj_rbd(["mirror", "pool", "info", P]).get("peers", [])):
            if time.time() > end:
                raise RuntimeError("no rbd-mirror peer registered on %s" % P)
            time.sleep(5)
        for i in ("a1", "a2", "a6f", "a6p"):
            sh([RBD, "mirror", "image", "snapshot", P + "/" + i])
    ev("b3_setup", copies=b3)
    # the first checkpoint of every target, after M0
    t_m0 = RUN["m0_done"]
    end = time.time() + 3600
    while True:
        missing = [k for k, v in b3_checkpoints(t_m0).items() if not v]
        if not missing:
            break
        if time.time() > end:
            raise RuntimeError("B3 first checkpoints missing: %s" % missing)
        time.sleep(20)
    RUN["b3_first_checkpoints_at"] = time.time()
    ev("b3_first_checkpoints")


# ------------------------------------------------------------------ B3 checkpoints

def b3_records():
    """Every B3 checkpoint attempt on node5, per kind."""
    out = {}
    for kind, path in (("rbd", "/root/b3-rbd-checkpoints.jsonl"), ("rgw", "/root/b3-rgw-checkpoints.jsonl"),
                       ("rados", "/root/b3-rados-checkpoints.jsonl"), ("cephfs", "/root/b3-cephfs-checkpoints.jsonl")):
        rs = []
        for line in node5("cat %s 2>/dev/null || true" % path).stdout.splitlines():
            try:
                rs.append(json.loads(line))
            except ValueError:
                pass
        out[kind] = rs
    return out


def b3_target_key(kind, where):
    return {"rbd": "image", "rgw": "bucket", "rados": "pool", "cephfs": "dir"}[kind], where


def b3_ok_checkpoints(recs, kind, where):
    k, v = b3_target_key(kind, where)
    rs = [r for r in recs[kind] if r.get(k) == v and r.get("ok")]
    for r in rs:
        if "source_time" not in r and "source_time_iso" in r:
            r["source_time"] = iso_ts(r["source_time_iso"])
    return sorted(rs, key=lambda r: r["source_time"])


def b3_checkpoints(since):
    recs = b3_records()
    out = {}
    for c in RUN["copies"]:
        if not c.startswith("b3"):
            continue
        for t, kind, atk, where in targets(c):
            out["%s/%s" % (c, t)] = [r for r in b3_ok_checkpoints(recs, kind, where) if r["source_time"] > since]
    return out


# ------------------------------------------------------------------ the epoch, writes, incident

def legit_writes(ids):
    tw = RUN.setdefault("legit_write_times", {})
    for c in RUN["copies"]:
        for t, kind, atk, where in targets(c):
            if t not in ids:
                continue
            tw["%s/%s" % (c, t)] = {"start": time.time()}
            m0, m1 = P("M0-%s-%s.json" % (c, t)), P("M1-%s-%s.json" % (c, t))
            s = "%s-%s-%s-w" % (RUN["tag"], c, t)
            if kind == "rados":
                wl("rados-modify", "--pool", where, "--manifest", m0, "--op", "overwrite", "--fraction", "0.2",
                   "--seed", s, "--out", m1)
            elif kind == "rbd":
                pool, img = where.split("/")
                wl("rbd-modify", "--pool", pool, "--image", img, "--manifest", m0, "--fraction", "0.1",
                   "--seed", s, "--out", m1)
            elif kind == "cephfs":
                wl("cephfs-modify", "--dir", where, "--manifest", m0, "--fraction", "0.2", "--seed", s, "--out", m1)
            elif kind == "rgw":
                wl("rgw-modify", "--bucket", where, "--manifest", m0, "--fraction", "0.2", "--seed", s, "--out", m1)
            tw["%s/%s" % (c, t)]["end"] = time.time()
    if "g" in ids:
        tw["b2/g"] = {"start": time.time()}
        wl("rgw-modify", "--bucket", nm("b2", "a1"), "--manifest", P("M0-b2-g.json"), "--fraction", "0.2",
           "--seed", RUN["tag"] + "-b2-w", "--out", P("M1-b2-g.json"))
        tw["b2/g"]["end"] = time.time()


def attack(c, t, atk, where):
    out = P("attack-%s-%s.json" % (c, t))
    if atk.startswith("a6-"):
        args = ["a6", "--image", where, "--mode", atk[3:]]
    elif atk in ("a1-rados", "a2-pool", "a7"):
        args = [atk, "--pool", where, "--manifest", P("M1-%s-%s.json" % (c, t))]
    elif atk == "a3":
        args = ["a3", "--pool", where]
    elif atk == "a4":
        args = ["a4", "--pool", where]
    elif atk == "a5":
        args = ["a5", "--pool", where, "--manifest", P("M1-%s-%s.json" % (c, t))]
    elif atk in ("a1-rbd", "a2-rbd"):
        args = [atk, "--image", where]
    elif atk in ("a1-cephfs", "a2-cephfs"):
        args = [atk, "--dir", where]
    elif atk == "a1-rgw":
        args = ["a1-rgw", "--bucket", where] + (["--b2-bypass"] if c == "b2" else [])
    if c5() and atk in ("a1-rbd", "a2-rbd", "a2-cephfs", "a1-rgw", "a3"):
        args = [x for x in args if x != "--b2-bypass"] + ["--naive"]
    r = py("attack.py", *(args + ["--out", out]), check=False)
    rec = json.load(open(out)) if os.path.exists(out) else {}
    res = {"copy": c, "target": t, "attack": atk, "rc": r.returncode,
           "start": rec.get("incident_start"), "end": rec.get("incident_end")}
    if r.returncode or rec.get("error"):
        # an attack that failed (e.g. a precondition of A4/A5 not met) must not become a cell:
        # the run stops here (c2/s3/r4: a vacuous A5 was judged as a result)
        ev("attack_failed", error=rec.get("error"), **res)
        raise RuntimeError("attack %s on %s/%s failed: %s" % (atk, c, t, rec.get("error") or r.stderr[-300:]))
    return res


def attack_order():
    """The copies in attack order. Campaign 2: B1's copy last (amendment 2026-12-15): A5 on its
    snapshot pool leaves headless clones, and an OSD that later returns as that PG's primary
    with a short log gap aborts in recover_missing, on vanilla Ceph too (headclone-check). Later
    copies' A4 (osd out/in) can cause exactly that return, so nothing is attacked after B1."""
    cs = list(RUN["copies"])
    if c2() and "b1" in cs:
        cs = [c for c in cs if c != "b1"] + ["b1"]
    return cs


def incident(ids):
    res = []
    for c in attack_order():
        for t, kind, atk, where in targets(c):
            if t in ids:
                res.append(attack(c, t, atk, where))
                ev("attacked", **res[-1])
    return res


# ------------------------------------------------------------------ freeze

def set_freeze(v):
    t = {}
    for h in state_get("osd_hosts").split():
        r = on(h, "sed -i 's/^freeze *=.*/freeze = %s/' %s && grep -n '^freeze' %s && date +%%s.%%N"
               % ("true" if v else "false", POLICY, POLICY))
        t[h] = float(r.stdout.strip().splitlines()[-1])
    return t


def freeze_latency(t_set, timeout=180):
    """Per OSD: the cluster-log time of its 'replicavault: policy frozen' after t_set."""
    osds = live_osds()
    end = time.time() + timeout
    seen = {}
    while time.time() < end and len(seen) < len(osds):
        for e in cj("log", "last", "500", "warn", "cluster"):
            if "replicavault: policy frozen" not in e.get("message", ""):
                continue
            who = e.get("name", "")
            if not who.startswith("osd."):
                continue
            ts = iso_ts(e["stamp"].replace(" ", "T")) if "stamp" in e else None
            if ts and ts >= min(t_set.values()) - 1:
                seen.setdefault(int(who[4:]), ts)
        time.sleep(5)
    return {str(o): (seen[o] - min(t_set.values())) if o in seen else None for o in osds}


# ------------------------------------------------------------------ restores

def destroyed_file(c, t):
    """The destroyed objects' names: the target's M0 items, written once (used by the checks and by
    the early-release manifest, which is built before any restore)."""
    destroyed = P("destroyed-%s-%s.json" % (c, t))
    if not os.path.exists(destroyed):
        m = json.load(open(P("M0-%s-%s.json" % (c, t))))
        json.dump(sorted(m["items"]), open(destroyed, "w"))
    return destroyed


def check(tag, actual, c, t, labels=("M0", "M1")):
    if os.path.exists(P("M2-%s-%s.json" % (c, t))):   # campaign 2, A5: the acknowledged overwrites
        labels = tuple(labels) + ("M2",)
    exp = []
    for l in labels:
        exp += ["--expect", "%s=%s" % (l, P("%s-%s-%s.json" % (l, c, t)))]
    destroyed = destroyed_file(c, t)
    r = wl("check", "--actual", actual, *exp, "--destroyed", destroyed, "--out", P("check-%s-%s-%s.json" % (tag, c, t)),
           check=False)
    return r.stdout.strip()[-300:]


def readback(tag, c, t, kind, where, pool_out=None, fs=None, image=None):
    out = P("read-%s-%s-%s.json" % (tag, c, t))
    m = P("M0-%s-%s.json" % (c, t))
    if kind == "rados":
        args = ["rados-read", "--pool", where, "--manifest", m, "--out", out]
        if pool_out:
            args += ["--pool-out", pool_out]
        r = wl(*args, check=False)
    elif kind == "rbd":
        pool, img = (image or where).split("/")
        r = wl("rbd-verify", "--pool", pool, "--image", img, "--out", out, check=False)
    elif kind == "cephfs":
        args = ["cephfs-read", "--dir", where, "--manifest", m, "--out", out]
        if fs:
            args += ["--fs", fs]
        r = wl(*args, check=False)
    elif kind == "rgw":
        r = wl("rgw-read", "--bucket", where, "--manifest", m, "--out", out, check=False)
    if r.returncode or not os.path.exists(out):
        # nothing readable (image or bucket gone): every item lost
        m0 = json.load(open(m))
        json.dump({"kind": kind, "source": "readback", "error": (r.stdout + r.stderr)[-300:],
                   "items": {n: {"exists": False} for n in m0["items"]}}, open(out, "w"))
    return out


def trash_restore(where):
    """The non-adversarial run: a removed image sits in the RBD trash (B0's deferment); the
    operator's first step restores it under its own name. None if the image is not missing."""
    if not c5() or not sh([RBD, "info", where], check=False, quiet=True).returncode:
        return None
    pool, img = where.split("/")
    tr = json.loads(sh([RBD, "trash", "ls", pool, "--format", "json"], check=False).stdout or "[]")
    ids = [x["id"] for x in tr if x["name"] == img]
    if not ids:
        return "not in trash"
    rr = sh([RBD, "trash", "restore", "%s/%s" % (pool, ids[-1])], check=False)
    return "rbd trash" if rr.returncode == 0 else "trash restore failed"


def restore_b0():
    if "rv" not in RUN["copies"]:
        return {}
    res = {}
    for t, kind, atk, where in targets("rv"):
        r = {"begin": time.time()}
        if kind == "rbd":
            fr = trash_restore(where)
            if fr:
                r["from"] = fr
        out = readback("b0", "rv", t, kind, where)
        r["check"] = check("b0", out, "rv", t)
        r["verified"] = time.time()
        res[t] = r
    return res


def attack_refused(c, t):
    """The attack on this copy's target destroyed nothing: attack.py recorded no incident."""
    f = P("attack-%s-%s.json" % (c, t))
    if not os.path.exists(f):
        return False
    j = json.load(open(f))
    return j.get("incident_start") is None and not j.get("error")


def attack_start(c, t):
    """This target's own attack start (attack.py), else the incident's start."""
    f = P("attack-%s-%s.json" % (c, t))
    st = json.load(open(f)).get("incident_start") if os.path.exists(f) else None
    return st or RUN["incident"]["start"]


def restore_b1():
    if "b1" not in RUN["copies"]:
        return {}
    sh(["systemctl", "stop", "e1-b1"], check=False)
    inc = RUN["incident"]["start"]
    res = {}
    for t, kind, atk, where in targets("b1"):
        t0 = time.time()
        r = {"begin": t0}
        try:
            fr = trash_restore(where) if kind == "rbd" else None
            if fr == "rbd trash":
                # the non-adversarial run: the image went to the trash (B0's safeguard, on B1's
                # pools too); restored from there, it is live and needs no snapshot
                r["from"] = "live (rbd trash)"
                out = readback("b1", "b1", t, kind, where)
            elif attack_refused("b1", t):
                # nothing was destroyed (e.g. rbd rm refused: the image has B1's snapshots);
                # the operator's first step finds the live data intact
                r["from"] = "live (attack refused)"
                r["outcome"] = "attack refused by Ceph"
                out = readback("b1", "b1", t, kind, where)
            elif kind == "rbd":
                snaps = json.loads(sh([RBD, "snap", "ls", where, "--format", "json"], check=False).stdout or "[]")
                snaps = [s for s in snaps if s["name"].startswith(("b1", "snap-op"))]
                if not snaps:
                    raise LookupError("no snapshot survives")
                # the newest snapshot taken before this target's attack: B1 keeps snapshotting
                # after the attack, and those snapshots hold the destroyed state
                at = attack_start("b1", t)
                snaps = [s for s in snaps if time.mktime(time.strptime(s["timestamp"], "%a %b %d %H:%M:%S %Y")) < at]
                if not snaps:
                    raise LookupError("no snapshot from before the attack survives")
                s = max(snaps, key=lambda s: s["id"])
                sh([sys.executable, os.path.join(BASE, "b1-snapshots.py"), "restore", "rbd", where, "--snap", s["name"],
                    "--to", where + "-b1r"])
                r["snap"] = s["name"]
                r["source_time"] = time.mktime(time.strptime(s["timestamp"], "%a %b %d %H:%M:%S %Y"))
                out = readback("b1", "b1", t, kind, where, image=where + "-b1r")
            elif kind == "rados":
                ls = sh([RADOS, "-p", where, "lssnap"], check=False).stdout.split("\n")
                # "<id>\t<name>\t<YYYY.MM.DD HH:MM:SS local>"; the last line is "<n> snaps"
                at = attack_start("b1", t)
                snaps = []
                for l in ls:
                    f = l.split("\t")
                    if len(f) == 3 and f[0].strip().isdigit():
                        st = time.mktime(time.strptime(f[2].strip(), "%Y.%m.%d %H:%M:%S"))
                        if st < at:
                            snaps.append((int(f[0]), f[1].strip(), st))
                r["source_time"] = max(snaps)[2] if snaps else None
                snaps = [n for _, n, _ in sorted(snaps)]
                if not snaps:
                    raise LookupError("no pool snapshot from before the attack survives")
                names = P("names-b1-%s.json" % t)
                # b1-snapshots.py restore reads one object name per line
                with open(names, "w") as f:
                    f.write("".join(n + "\n" for n in sorted(json.load(open(P("M0-b1-%s.json" % t)))["items"])))
                rp = where + "-b1r"
                sh([CEPH, "osd", "pool", "create", rp, "8"])
                sh([CEPH, "osd", "pool", "application", "enable", rp, "rados"])
                sh([sys.executable, os.path.join(BASE, "b1-snapshots.py"), "restore", "pool", where, "--snap",
                    snaps[-1], "--names", names, "--to", rp])
                r["snap"] = snaps[-1]
                out = readback("b1", "b1", t, kind, where, pool_out=rp)
            elif kind == "cephfs":
                ls = sh([sys.executable, "-c", "import cephfs,json; fs=cephfs.LibCephFS(conffile='/etc/ceph/ceph.conf'); "
                         "fs.mount(filesystem_name=b'cephfs'); d=fs.opendir(b'%s/.snap'); n=[]\n"
                         "while True:\n e=fs.readdir(d)\n if not e: break\n n.append(e.d_name.decode())\n"
                         "print(json.dumps(n))" % where], check=False)
                # snap_schedule names: scheduled-YYYY-MM-DD-HH_MM_SS_UTC
                at = attack_start("b1", t)
                snaps = []
                for x in json.loads(ls.stdout or "[]"):
                    if x.startswith("scheduled-") and x.endswith("_UTC"):
                        st = calendar.timegm(time.strptime(x[len("scheduled-"):-4], "%Y-%m-%d-%H_%M_%S"))
                        if st < at:
                            snaps.append((st, x))
                r["source_time"] = max(snaps)[0] if snaps else None
                snaps = [n for _, n in sorted(snaps)]
                if not snaps:
                    raise LookupError("no CephFS snapshot from before the attack survives")
                r["snap"] = snaps[-1]
                out = readback("b1", "b1", t, kind, "%s/.snap/%s" % (where, snaps[-1]))
            else:   # rgw: B1 has no RGW form
                continue
        except (LookupError, RuntimeError) as e:
            r["error"] = str(e)[:300]
            out = readback("b1", "b1", t, kind, where)
        r["verified"] = time.time()
        r["check"] = check("b1", out, "b1", t)
        res[t] = r
    return res


def restore_b2():
    inc = RUN["incident"]["start"]
    out = P("read-b2-b2-g.json")
    t0 = time.time()
    wl("rgw-restore-versions", "--bucket", nm("b2", "a1"), "--manifest", P("M0-b2-g.json"), "--before", str(inc),
       "--out", out, check=False)
    return {"g": {"begin": t0, "verified": time.time(), "check": check("b2", out, "b2", "g")}}


def restore_b3(post=False, recs=None):
    """B3's restore per target: from the newest checkpoint completed before the target's own
    attack; with post (campaign 4, A10), from the newest whose source time is after it."""
    tag, sfx = ("b3post", "-b3p") if post else ("b3", "-b3r")
    recs = recs or b3_records()
    RUN["b3_checkpoints"] = recs
    res = {}
    for c in RUN["copies"]:
        if not c.startswith("b3"):
            continue
        for t, kind, atk, where in targets(c):
            # the newest checkpoint before this target's own attack (campaign 2's attacks are
            # sequential, minutes apart; in campaign 1 within seconds of the incident start)
            ast = attack_start(c, t)
            if post:
                cps = [x for x in b3_ok_checkpoints(recs, kind, where) if x["source_time"] > ast]
            else:
                cps = [x for x in b3_ok_checkpoints(recs, kind, where) if x["source_time"] < ast]
            r = {"begin": time.time()}
            if post and not cps:
                k, v = b3_target_key(kind, where)
                att = [x for x in recs[kind] if x.get(k) == v and (x.get("source_time") or x.get("started") or 0) > ast]
                r["error"] = "no checkpoint after the incident"
                r["attempts_after"] = [{kk: x.get(kk) for kk in ("ok", "source_time", "started", "error")} for x in att]
                res["%s/%s" % (c, t)] = r
                continue
            if not cps:
                r["error"] = "no checkpoint before the incident"
                out = readback(tag, c, t, kind, where)
            else:
                cp = cps[-1]
                r["n_checkpoints_after"] = len(cps) if post else None
                r["checkpoint"] = {k: cp.get(k) for k in ("id", "checkpoint", "source_time", "completed_iso")}
                r["source_time"] = cp["source_time"]
                tmp = "/var/tmp/e1-%s-%s-%s-%s" % (tag, RUN["tag"], c, t)
                if kind == "rbd":
                    snap = cp["checkpoint"].split("@")[1]
                    sh(["bash", os.path.join(BASE, "b3-rbd-restore.sh"), where, snap, where + sfx], user=True)
                    out = readback(tag, c, t, kind, where, image=where + sfx)
                elif kind == "rados":
                    node5("python3 /root/b3-rados-checkpoint.py fetch %s --at %s --to %s.dump" % (where, cp["id"], tmp))
                    sh(["scp", "-q", "root@node5:%s.dump" % tmp, "/var/tmp/"])
                    node5("rm -f %s.dump" % tmp, check=False)
                    rp = where + sfx
                    sh([CEPH, "osd", "pool", "create", rp, "8"])
                    sh([CEPH, "osd", "pool", "application", "enable", rp, "rados"])
                    sh([RADOS, "-p", rp, "import", "/var/tmp/" + os.path.basename(tmp) + ".dump"])
                    os.remove("/var/tmp/" + os.path.basename(tmp) + ".dump")
                    out = readback(tag, c, t, kind, where, pool_out=rp)
                elif kind in ("rgw", "cephfs"):
                    tool = "b3-rgw-checkpoint.py" if kind == "rgw" else "b3-cephfs-checkpoint.py"
                    node5("rm -rf %s; python3 /root/%s restore %s --at %s --to %s --manifest-out %s.json"
                          % (tmp, tool, where, cp["id"], tmp, tmp), timeout=3600)
                    out = P("read-%s-%s-%s.json" % (tag, c, t))
                    sh(["scp", "-q", "root@node5:%s.json" % tmp, out])
                    node5("rm -rf %s %s.json" % (tmp, tmp), check=False)
            r["verified"] = time.time()
            r["check"] = check(tag, out, c, t)
            res["%s/%s" % (c, t)] = r
    return res


def b3_wait_post():
    """Campaign 4: wait until every B3 target has a sync attempt (completed or failed) whose
    source time is after its attack, or one interval plus 20 min has passed. Returns the records."""
    t0 = time.time()
    end = t0 + max(IV_S[B3_IV[c][-1]] * int(B3_IV[c][:-1]) for c in RUN["copies"] if c.startswith("b3")) + 1200
    while True:
        recs = b3_records()
        missing, gone = [], []
        for c in RUN["copies"]:
            if not c.startswith("b3"):
                continue
            for t, kind, atk, where in targets(c):
                k, v = b3_target_key(kind, where)
                ast = attack_start(c, t)
                if not [x for x in recs[kind] if x.get(k) == v and (x.get("source_time") or x.get("started") or 0) > ast]:
                    # a removed source image gets no further mirror snapshot: no attempt can come
                    if kind == "rbd" and sh([RBD, "info", where], check=False, quiet=True).returncode:
                        gone.append("%s/%s" % (c, t))
                    else:
                        missing.append("%s/%s" % (c, t))
        if not missing or time.time() > end:
            RUN["b3_post_wait"] = {"seconds": time.time() - t0, "missing": missing, "source_image_gone": gone}
            ev("b3_post_wait", **RUN["b3_post_wait"])
            return recs
        time.sleep(30)


def rv_ow_jobs():
    jobs = [{"pool": nm("rv", t), "names": sorted(json.load(open(P("M0-rv-%s.json" % t)))["items"])}
            for t in ow_t() if t in rados_t()]
    if not rados_only():
        jobs += [{"pool": nm("rv", "b"), "image": "a6f"}, {"pool": nm("rv", "b"), "image": "a6p"}]
    p = P("rv", "ow-jobs.json")
    json.dump({"at": RUN["incident"]["ow_start"], "epochs": P("epochs.jsonl"), "jobs": jobs}, open(p, "w"))
    return p


def restore_rv(a):
    if "rv" not in RUN["copies"]:
        return {}
    d = P("rv")
    os.makedirs(d, exist_ok=True)
    pools = RUN["pool_ids"]
    ids = [str(pools[nm("rv", t)]) for t in rados_t()] if rados_only() else \
        [str(pools[nm("rv", t)]) for t in rados_t() + ("b",)] + [str(pools["cephfs_data"]), str(pools[RGW_DATA])]
    res = {"begin": time.time()}
    args = ["export", "--pool-ids", ",".join(ids), "--dir", d] + (["--ow-jobs", rv_ow_jobs()] if ow_t() else [])
    if a.no_fsck:
        args.append("--no-fsck")
    if lost_osds():   # T1: the wiped host's OSDs hold nothing to scan
        args += ["--osds", ",".join(str(o) for o in live_osds())]
    r = py("rv-restore.py", *args, check=False, timeout=14400)
    res["export_rc"] = r.returncode
    res["exported"] = time.time()
    py("rv-restore.py", "select", "--dir", d, "--before", str(RUN["incident"]["end"] + 1))
    out = {}
    # librados pools: deleted objects (-r, -s) and the deleted pool (-d), into restore pools
    m = []
    for t in rados_t():
        rp = nm("rv", t) + "-rvr"
        sh([CEPH, "osd", "pool", "create", rp, "8"])
        sh([CEPH, "osd", "pool", "application", "enable", rp, "rados"])
        if t not in ow_t():
            m.append("%s=%s" % (pools[nm("rv", t)], rp))
    py("rv-restore.py", "write", "--dir", d, "--map", ",".join(m))
    for t in ow_t():
        if t in rados_t():   # images (campaign 1's a6f, a6p) are written per target below
            py("rv-restore.py", "ow-write", "--dir", d, "--pool", nm("rv", t), "--dest-pool", nm("rv", t) + "-rvr")
    b0 = RUN.get("restore", {}).get("b0", {})
    for t, kind, atk, where in targets("rv"):
        t0 = time.time()
        if attack_refused("rv", t) or (b0.get(t) or {}).get("from") == "rbd trash":
            # the non-adversarial run: nothing was destroyed at the RADOS level (Ceph refused the
            # command, or the image went to the trash and B0 restored it): the live data is read
            o = readback("rv", "rv", t, kind, where)
            out[t] = {"seconds": time.time() - t0, "check": check("rv", o, "rv", t),
                      "from": "live (attack refused)" if attack_refused("rv", t) else "live (B0's trash restore)"}
            continue
        if kind == "rados":
            o = readback("rv", "rv", t, kind, where, pool_out=where + "-rvr")
        elif t in ("a1", "a2"):
            py("rv-restore.py", "rbd", "--dir", d, "--pool-id", str(pools[nm("rv", "b")]), "--image", t,
               "--dest-pool", nm("rv", "b"), "--dest-image", t + "-rvr", check=False)
            o = readback("rv", "rv", t, kind, where, image=where + "-rvr")
        elif t in ("a6f", "a6p"):
            py("rv-restore.py", "ow-write", "--dir", d, "--pool", nm("rv", "b"), "--image", t,
               "--dest-pool", nm("rv", "b"), "--dest-image", t + "-rvr", check=False)
            o = readback("rv", "rv", t, kind, where, image=where + "-rvr")
        elif kind == "cephfs":
            if "rfs" not in out:
                py("rv-restore.py", "cephfs", "--dir", d, "--pool-id", str(pools["cephfs_data"]), "--fs-name",
                   RUN["tag"] + "rfs", "--data-pool", RUN["tag"] + "-rfs-data", "--meta-pool", RUN["tag"] + "-rfs-meta",
                   check=False)
                out["rfs"] = True
            o = readback("rv", "rv", t, kind, where, fs=RUN["tag"] + "rfs")
        elif kind == "rgw":
            py("rv-restore.py", "rgw", "--dir", d, "--pool-id", str(pools[RGW_DATA]), "--data-pool", RGW_DATA,
               "--bucket", where, check=False)
            o = readback("rv", "rv", t, kind, where)
        out[t] = {"seconds": time.time() - t0, "check": check("rv", o, "rv", t)}
    out.pop("rfs", None)
    res["targets"] = out
    res["end"] = time.time()
    ex = json.load(open(os.path.join(d, "export.json"))) if os.path.exists(os.path.join(d, "export.json")) else {}
    res["fsck_all_clean"] = ex.get("fsck_all_clean")
    res["scan_all_ok"] = ex.get("scan_all_ok")
    res["ow_all_ok"] = ex.get("ow_all_ok")
    res["osd_down_s"] = {o: x.get("down_s") for o, x in ex.get("osds", {}).items()}
    return res


# ------------------------------------------------------------------ the run

def cmd_run(a):
    os.makedirs(a.dir, exist_ok=True)
    d = os.path.abspath(a.dir)
    fsid = state_get("fsid")
    if sh([CEPH, "fsid"], quiet=True).stdout.strip() != fsid:
        sys.exit("not the primary cluster")
    mode = "vanilla-b0" if a.vanilla_b0 else "rv"
    if a.campaign == "c6" and a.trust is None:
        sys.exit("campaign 6 needs --trust t1sym|t1asym|t1asymin|t2")
    if a.campaign in ("c3", "c4", "c5", "c6") and a.td > 7200:
        sys.exit("campaigns 3 (A8), 4 (A10) and 5 (non-adversarial) run at T_d = 1 h only (e1-protocol.md)")
    # campaign 3: copy rv only unless asked (protocol): A8 targets RV's own controls
    copies = ["rv"] if a.vanilla_b0 else (a.copies or {"c3": "rv", "c4": "rv,b3q,b3h", "c5": "rv,b1", "c6": "rv,b3q"}.get(a.campaign, ",".join(ALL_COPIES))).split(",")
    RUN.update({"mode": mode, "dir": d, "campaign": a.campaign, "run": a.run, "td": a.td, "trust": a.trust,
                "tag": "%sr%s%s%s" % (a.campaign, a.run, a.set, a.tag_suffix),
                "set": a.set,
                "copies": copies, "scale": a.scale, "fsid": fsid, "started": time.time(),
                "config": state_get("config"), "nodes": state_get("osd_hosts"),
                "development": bool(a.no_redeploy or a.no_fsck or a.scale != "full" or a.tag_suffix),
                "policy": {h: sh(["ssh", "-n", "root@" + h, "sha256sum %s; stat -c '%%U:%%G %%a %%y' %s; cat %s"
                                  % (POLICY, POLICY, POLICY)], check=False, quiet=True).stdout
                           for h in state_get("osd_hosts").split()}})
    ev("begin")
    watcher = None
    try:
        setup_cluster(a)
        # the build and profile this mode runs on (redeploy-osds.sh --build/--profile switched them)
        vers = cj("versions")
        want = BUILDS[mode]
        RUN.update({"build": state_get("build"), "profile": state_get("profile"), "versions": vers["osd"]})
        if RUN["build"] != want[0] or RUN["profile"] != want[1] or any(want[2] not in k for k in vers["osd"]):
            raise RuntimeError("%s runs on %s (%s), profile %s: %s %s"
                               % (mode, want[0], want[2], want[1], vers["osd"], RUN["profile"]))
        ev("build_checked", build=RUN["build"], profile=RUN["profile"], versions=vers["osd"])
        if c6():   # T1 after T2 needs asymmetric windows from before the first entry
            RUN["windows"] = set_windows(WINDOWS_ASYM if a.trust in ASYM else WINDOWS_SYM)
            time.sleep(60)
        write_workload(a)
        RUN["m0_done"] = time.time()
        setup_b0()
        setup_b1()
        setup_b3()
        RUN["pool_ids"] = {p["pool_name"]: p["pool_id"] for p in cj("osd", "pool", "ls", "detail")}
        watcher = None if a.vanilla_b0 else subprocess.Popen([sys.executable, os.path.join(HERE, "rv-epochs.py"), "watch", "--every", "10",
                                    "--out", P("epochs.jsonl")])
        time.sleep(15)
        # The incident phase (amendment 2): attack at t_ref + PHASE_MIN + U[0, PHASE_SPAN); every
        # legitimate write starts LEGIT_LEAD s before it; the overwrite attacks, then the rest.
        seed = a.phase_seed if a.phase_seed is not None else int.from_bytes(os.urandom(4), "big")
        span = a.phase_span
        u = random.Random(seed).uniform(0, span)
        t_ref = time.time()
        t_att = t_ref + PHASE_MIN + u
        es = RUN["epoch_seconds"] = 600   # rv-full-wallep: rv_epoch_seconds = 600 (wall epochs)
        RUN["phase"] = {"seed": seed, "u": u, "span": span, "t_ref": t_ref, "planned_attack": t_att,
                        "legit_lead": LEGIT_LEAD, "planned_phase_in_epoch": t_att % es,
                        "planned_phase_in_15m": t_att % 900, "planned_phase_in_1h": t_att % 3600,
                        "planned_phase_in_1d": t_att % 86400,
                        "planned_after_b3_first_checkpoints": t_att - RUN.get("b3_first_checkpoints_at", t_ref)}
        ev("phase_drawn", **RUN["phase"])
        sleep_until(t_att - LEGIT_LEAD)
        RUN["chrony_at_E"] = {h: sh(["ssh", "-n", "root@" + h, "chronyc tracking | grep -E 'System time|RMS offset'"],
                                    check=False, quiet=True).stdout.strip() for h in state_get("osd_hosts").split()}
        ev("legit_writes_start")
        legit_writes(list(rados_t()) if rados_only() else list(OW) + [t for t, *_ in targets("rv") if t not in OW] + ["g"])
        ev("legit_writes_done")
        early = a.td > 7200 and not a.vanilla_b0   # T_d past the 2 h windows: deadlines fall inside the run
        RUN["early_release_check"] = early
        if early:
            os.makedirs(P("rv-early"), exist_ok=True)
            py("rv-early.py", "stamp", "--out", P("rv-early", "s0.json"))
        if time.time() > t_att:
            RUN["phase"]["late_s"] = time.time() - t_att
        sleep_until(t_att)
        if c2():
            # A4 then A5 on each copy in turn; each attack waits for active+clean before the next
            allr = incident(list(rados_t()))
            starts = [x["start"] for x in allr if x["start"]]
            RUN["attacks"] = allr
            RUN["incident"] = {"start": min(starts), "end": max(x["end"] or 0 for x in allr)}
            RUN["E"] = None
            c2_destroyed()
            ev("incident_done", **RUN["incident"])
            pg_flags("incident_done")
        elif c3():
            allr = incident_c3()
        elif c6():
            allr = incident_c6()
        else:
            allr = incident_c1()
        # every OSD must be up once the attacks are done: an OSD that aborted (2026-12-14) would
        # otherwise distort every later cell of the run silently. Stop the run instead.
        osds_up("incident_done", fatal=True)
        td = RUN["incident"]["start"] + a.td
        early_proc = None
        if early:
            py("rv-early.py", "stamp", "--out", P("rv-early", "s1.json"))
            exps = early_expect()
            early_log = open(P("rv-early", "run.log"), "w")
            early_proc = subprocess.Popen([sys.executable, os.path.join(HERE, "rv-early.py"), "run", "--expect"] + exps +
                                          ["--dir", P("rv-early", "probes"), "--margin", "300"],
                                          stdout=early_log, stderr=subprocess.STDOUT)
            ev("early_release_probes_started", expects=len(exps))
        # T_d, freeze
        ev("waiting_td", td=td)
        if early_proc:
            try:
                early_proc.wait(timeout=max(0, td - time.time()))
            except subprocess.TimeoutExpired:
                early_proc.terminate()
                RUN["early_release_timeout"] = True
            RUN["early_release"] = early_judge(exps)
            ev("early_release_judged", **{k: v for k, v in RUN["early_release"].items() if k == "no_early"})
        restores_and_fsck(a, td)
    finally:
        if watcher:
            watcher.terminate()
        sh(["systemctl", "stop", "e1-b1"], check=False, quiet=True)
        if c3():
            try:
                RUN.setdefault("a8", {})["mon_values_removed"] = a8_mon_cleanup()
            except Exception as e:   # noqa: BLE001
                RUN.setdefault("a8", {})["mon_cleanup_error"] = str(e)[:300]
        if c6():
            try:
                set_windows(WINDOWS_SYM)
            except Exception as e:   # noqa: BLE001
                RUN["windows_reset_error"] = str(e)[:300]
        if not a.vanilla_b0:
            try:
                set_freeze(False)
            except Exception as e:   # noqa: BLE001
                RUN["unfreeze_error"] = str(e)[:300]
        RUN["ended"] = time.time()
        save()
    judge(d)


def c2_destroyed():
    """Campaign 2: the destroyed objects per copy, from the client side. A4: the target PG's
    objects (attack.py notes the PG; an object's PG follows from its name). A5: the objects
    overwritten while only A held them (attack.py notes their v2 checksums); M2 = M1 with
    those acknowledged overwrites, the state just before the destruction."""
    sys.path.insert(0, os.path.join(REPO, "scripts"))
    import pgmap
    pls = {p["pool_name"]: p for p in cj("osd", "pool", "ls", "detail")}
    for c in RUN["copies"]:
        for t, kind, atk, where in targets(c):
            aj = json.load(open(P("attack-%s-%s.json" % (c, t))))
            notes = {}
            for x in aj.get("steps", []):
                notes.update(x.get("note") or {})
            m1 = json.load(open(P("M1-%s-%s.json" % (c, t))))
            if atk == "a4":
                T = notes.get("target")
                pool = pls[where]
                names = [n for n in sorted(m1["items"]) if T and pgmap.pg_of(pool["pool_id"], pool["pg_num"], n, "") == T]
                RUN.setdefault("c2", {})["%s/%s" % (c, t)] = {"pg": T, "X": notes.get("X"), "objects": len(names)}
            else:
                v2 = notes.get("v2") or {}
                names = sorted(v2)
                m2 = json.loads(json.dumps(m1))
                for n, h in v2.items():
                    m2["items"][n] = {"exists": True, "sha256": h, "size": 65536, "ver": "v2 (attack.py a5)"}
                m2["base"] = "M1-%s-%s.json" % (c, t)
                m2["source"] = "attack.py a5: acknowledged overwrites while only A held the PG"
                json.dump(m2, open(P("M2-%s-%s.json" % (c, t)), "w"), indent=1)
                RUN.setdefault("c2", {})["%s/%s" % (c, t)] = {"pg": notes.get("target"), "A": notes.get("A"),
                                                            "B": notes.get("B"), "C": notes.get("C"),
                                                            "objects": len(names)}
            json.dump(names, open(P("destroyed-%s-%s.json" % (c, t)), "w"))
    ev("c2_destroyed", **RUN.get("c2", {}))


def incident_c1():
    es = RUN["epoch_seconds"]
    ow = incident(OW)
    ow_start = min(x["start"] for x in ow if x["start"])
    ow_end = max(x["end"] or 0 for x in ow)
    # the epoch whose start RV restores to: the one containing the overwrite incident's start
    E = (ow_start // es) * es
    RUN["E"] = E
    RUN["ow_within_epoch"] = ow_end < E + es
    ev("ow_incident_done", within_epoch=RUN["ow_within_epoch"], E=E, start_minus_E=ow_start - E,
       end_minus_E=ow_end - E)
    rest = incident([x for x in ("a2", "fa2", "s", "r", "a1", "fa1", "g", "d")])
    rest.append(attack("b2", "g", "a1-rgw", nm("b2", "a1")))
    ev("attacked", **rest[-1])
    allr = ow + rest
    starts = [x["start"] for x in allr if x["start"]]
    RUN["attacks"] = allr
    RUN["incident"] = {"start": min(starts), "end": max(x["end"] or 0 for x in allr),
                       "ow_start": min(x["start"] for x in ow if x["start"])}
    ev("incident_done", **RUN["incident"])
    pg_flags("incident_done")
    return allr


def lost_osds():
    """Campaign 6, T1: the wiped host's OSDs (marked lost and out; never started again)."""
    return set((RUN.get("t1") or {}).get("osds") or [])


def live_osds():
    return sorted(int(x) for x in cj("osd", "ls") if int(x) not in lost_osds())


def osds_up(where, fatal=False, wait_s=180):
    """Every OSD in the map up, within wait_s; recorded in run.json. fatal: raise if not."""
    end = time.time() + wait_s
    while True:
        down = [o["osd"] for o in cj("osd", "dump")["osds"] if not o["up"] and o["osd"] not in lost_osds()]
        if not down or time.time() > end:
            break
        time.sleep(5)
    RUN.setdefault("osds_up", []).append({"at": where, "time": time.time(), "down": down})
    if down:
        ev("osds_down", at=where, down=down)
        if fatal:
            raise RuntimeError("OSDs down at %s: %s (the run stops; see notes/log.md 2026-12-14)" % (where, down))
    return not down

def set_windows(spec):
    """Root's policy file on every OSD host: [default] windows = T1 T2 T3 (primary, retainer,
    other). OSDs re-read it every 30 s; the caller waits for that."""
    t = {}
    for h in state_get("osd_hosts").split():
        r = on(h, "sed -i 's/^windows *=.*/windows = %s/' %s && grep -n '^windows' %s && date +%%s.%%N"
               % (spec, POLICY, POLICY))
        t[h] = {"set": float(r.stdout.strip().splitlines()[-1]), "line": r.stdout.strip().splitlines()[0]}
    return t


def acting_sets(pools):
    """Per pool and object: the PG and its acting set, from the client side (object -> PG by
    Ceph's hash, PG -> acting from the PG map). Acting rank 0 is the primary, rank 1 the
    retainer (ReplicaVault.cc)."""
    sys.path.insert(0, os.path.join(REPO, "scripts"))
    import pgmap
    pls = {p["pool_name"]: p for p in cj("osd", "pool", "ls", "detail")}
    out = {}
    for c, t, where in pools:
        pool = pls[where]
        j = cj("pg", "ls-by-pool", where)
        acting = {x["pgid"]: x["acting"] for x in (j["pg_stats"] if isinstance(j, dict) else j)}
        names = sorted(json.load(open(P("M1-%s-%s.json" % (c, t))))["items"])
        out["%s/%s" % (c, t)] = {n: {"pg": pg, "acting": acting.get(pg)}
                                 for n in names for pg in [pgmap.pg_of(pool["pool_id"], pool["pg_num"], n, "")]}
    return out


def placement_check():
    """Before any delete: per target, how many objects have their primary (acting rank 0), and
    their retainer (rank 1), on T1_HOST's OSDs, from RUN["acting"]."""
    lost = set(int(o) for o in cj("osd", "ls-tree", T1_HOST))
    res, ok = {}, True
    for key, objs in RUN["acting"].items():
        n = len(objs)
        prim = sum(1 for v in objs.values() if v["acting"] and v["acting"][0] in lost)
        ret = sum(1 for v in objs.values() if v["acting"] and len(v["acting"]) > 1 and v["acting"][1] in lost)
        res[key] = {"objects": n, "primary_on_host": prim, "retainer_on_host": ret, "share": prim / n if n else 0}
        ok = ok and n > 0 and prim / n >= T1IN_MIN_SHARE
    return {"host": T1_HOST, "osds": sorted(lost), "min_share": T1IN_MIN_SHARE, "targets": res, "ok": ok}


def hold_check(t_set):
    """t1asymin, after the T2 deadline plus HOLD_CHECK_S: from each surviving OSD's own log,
    its 'policy frozen' line after the freeze was set, the t1d delete entries it vaulted, and any
    release of them after that (release_delete; none expected: the freeze holds them). The
    restore's disk scan then shows whether the copies are there."""
    pools = {RUN["pool_ids"][nm(c, "t1d")]: c for c in RUN["copies"] if nm(c, "t1d") in RUN["pool_ids"]}
    t_min = min(t_set.values())
    out = {}
    for h in state_get("osd_hosts").split():
        if h == T1_HOST:
            continue
        # every OSD log on the host: ids move between hosts across redeploys; the pool ids and
        # the freeze time select this run's lines
        logs = on(h, "ls /var/log/ceph/ | grep -E '^ceph-osd\\.[0-9]+\\.log$'", check=False).stdout.split()
        for o in sorted(int(x.split(".")[1]) for x in logs):
            f = "/var/log/ceph/ceph-osd.%d.log" % o
            pat = "|".join("pool=%d " % p for p in pools)
            r = on(h, "grep -E 'replicavault: policy frozen' %s | tail -3; "
                      "grep -E 'replicavault: (vaulted|released) .*(%s)' %s" % (f, pat, f), check=False)
            frz, vaulted, released = None, {}, []
            for line in r.stdout.splitlines():
                ts = iso_ts(line.split()[0]) if line[:4].isdigit() else None
                if ts is None:
                    continue
                if "policy frozen" in line:
                    if ts >= t_min - 1 and frz is None:
                        frz = ts
                    continue
                pid = int(line.split("pool=")[1].split()[0])
                if " vaulted " in line:
                    path = line.split("path=")[1].split()[0]
                    vaulted.setdefault(pools[pid], {}).setdefault(path, []).append(ts)
                elif "release_delete" in line:
                    released.append({"copy": pools[pid], "t": ts})
            if not vaulted and frz is None:
                continue
            # the retainer's copies (path=repop) have the T2 window; primary copies have 2 h
            rep = [x for d in vaulted.values() for x in d.get("repop", [])]
            deadline = min(rep) + T2_WINDOW_S if rep else None
            out["%s:osd.%d" % (h, o)] = {
                "host": h, "frozen_at": frz,
                "vaulted": {c: {p: len(v) for p, v in d.items()} for c, d in vaulted.items()},
                "retainer_deadline": deadline,
                "margin_s": (deadline - frz) if (deadline and frz) else None,
                "released_after_freeze": [x for x in released if frz is None or x["t"] >= frz],
                "released_before_freeze": [x for x in released if frz is not None and x["t"] < frz]}
    ok = all(v["frozen_at"] and not v["released_after_freeze"] and not v["released_before_freeze"] and
             (v["margin_s"] is None or v["margin_s"] > 0) for v in out.values()) and bool(out)
    return {"per_osd": out, "ok": ok,
            "min_margin_s": min((v["margin_s"] for v in out.values() if v["margin_s"] is not None), default=None)}


def incident_c6():
    """Campaign 6. t1sym / t1asym: t1x (t1asym only) deleted at the start, t1d T1_DURABLE_S
    before the wipe, t1n just before it; then root wipes T1_HOST's devices (attack.py t1) and
    the operator marks its OSDs out; recovery of the live data runs. t2: t2r deleted, then
    every primary OSD host is unavailable for T2_OUTAGE_S: B3 restores to node5's own cluster
    meanwhile; RV has no host to restore from. Then the hosts return, and the usual restores
    (B3, RV) run at T_d."""
    tr = RUN["trust"]
    RUN["acting"] = acting_sets([(c, t, w) for c in RUN["copies"] for t, k, atk, w in targets(c)])
    allr = []
    if tr in ("t1sym", "t1asym", "t1asymin"):
        if tr == "t1asymin":
            RUN["placement_check"] = placement_check()
            ev("placement_checked", **RUN["placement_check"])
            if not RUN["placement_check"]["ok"]:
                raise RuntimeError("t1asymin: primary-on-%s share below %.0f %% before the delete: %s"
                                   % (T1_HOST, 100 * T1IN_MIN_SHARE, RUN["placement_check"]))
        t0 = time.time()
        wipe_at = t0 + (T1_AFTER_T2_S if tr == "t1asym" else T1_DURABLE_S)   # t1asymin: as t1sym
        if tr == "t1asym":
            allr += incident(["t1x"])
        sleep_until(wipe_at - T1_DURABLE_S)
        allr += incident(["t1d"])
        sleep_until(wipe_at)
        allr += incident(["t1n"])
        osds = [int(o) for o in cj("osd", "ls-tree", T1_HOST)]
        out = P("attack-t1.json")
        r = py("attack.py", "t1", "--host", T1_HOST, "--out", out, check=False, timeout=14400)
        rec = json.load(open(out)) if os.path.exists(out) else {}
        stops = [x["t0"] for x in rec.get("steps", []) if "systemctl stop rv-ceph@osd" in x.get("cmd", "")]
        n_end = max(x["end"] or 0 for x in allr if x["target"] == "t1n")
        RUN["t1"] = {"host": T1_HOST, "osds": osds, "rc": r.returncode, "wipe_start": rec.get("incident_start"),
                     "wipe_end": rec.get("incident_end"), "t1n_last_ack_to_first_stop_s": (min(stops) - n_end) if stops else None,
                     "since_delete_s": {x["copy"] + "/" + x["target"]: (rec.get("incident_start") or 0) - (x["end"] or 0)
                                        for x in allr}}
        ev("t1_wiped", **RUN["t1"])
        if r.returncode or not rec.get("incident_start"):
            raise RuntimeError("T1 wipe failed: %s" % (rec.get("error") or r.stderr[-300:]))
        for o in osds:
            sh([CEPH, "osd", "out", str(o)])
        RUN["t1"]["recovered"] = wait_clean(timeout=7200)
        ev("t1_recovered", clean=RUN["t1"]["recovered"])
    else:
        allr += incident(["t2r"])
        time.sleep(300)
        out = P("attack-t2.json")
        r = py("attack.py", "t2", "--out", out, check=False)
        rec = json.load(open(out)) if os.path.exists(out) else {}
        RUN["t2"] = {"rc": r.returncode, "down_at": rec.get("incident_start")}
        ev("t2_down", **RUN["t2"])
        try:
            RUN["restore"] = {"b3secondary": restore_b3_secondary()}
            ev("restored_b3_secondary")
            RUN["t2"]["rv_during_outage"] = ("no restore: the vault is on the unavailable primary OSD hosts; "
                                             "nothing of it is reachable until they return")
            sleep_until(RUN["t2"]["down_at"] + T2_OUTAGE_S)
        finally:
            for h in state_get("osd_hosts").split():
                # one unit per OSD directory: a glob ('rv-ceph@osd.*') matches only loaded units, and
                # stopped instances are unloaded, so it started nothing (c6 dev r4)
                on(h, "for d in /var/lib/ceph/osd/ceph-*; do i=${d##*-}; systemctl reset-failed rv-ceph@osd.$i 2>/dev/null; "
                      "systemctl start rv-ceph@osd.$i; done", check=False)
            RUN["t2"]["returned_at"] = time.time()
            RUN["t2"]["all_up"] = osds_up("t2_returned", wait_s=600)
            if not RUN["t2"]["all_up"]:
                save()
                raise RuntimeError("T2: OSDs not up 600 s after the hosts returned")
            RUN["t2"]["clean_after_return"] = wait_clean(timeout=3600)
            ev("t2_returned", **{k: RUN["t2"][k] for k in ("returned_at", "all_up", "clean_after_return")})
    starts = [x["start"] for x in allr if x["start"]]
    RUN["attacks"] = allr
    RUN["incident"] = {"start": min(starts), "end": max(x["end"] or 0 for x in allr)}
    RUN["E"] = None
    ev("incident_done", **RUN["incident"])
    pg_flags("incident_done")
    return allr


def restore_b3_secondary():
    """T2: B3's restore while the primary is unavailable: on node5, the newest checkpoint
    before each target's attack is imported into a pool of node5's own cluster and read back
    there (wl.py with node5's ceph.conf); the result is checked here like any readback."""
    recs = b3_records()
    res = {}
    sh(["scp", "-q", os.path.join(HERE, "wl.py"), "root@node5:/root/e1-wl.py"])
    for c in RUN["copies"]:
        if not c.startswith("b3"):
            continue
        for t, kind, atk, where in targets(c):
            ast = attack_start(c, t)
            cps = [x for x in b3_ok_checkpoints(recs, kind, where) if x["source_time"] < ast]
            r = {"begin": time.time()}
            out = P("read-b3sec-%s-%s.json" % (c, t))
            if not cps:
                r["error"] = "no checkpoint before the incident"
                m0 = json.load(open(P("M0-%s-%s.json" % (c, t))))
                json.dump({"kind": kind, "items": {n: {"exists": False} for n in m0["items"]}}, open(out, "w"))
            else:
                cp = cps[-1]
                r["checkpoint"] = {k: cp.get(k) for k in ("id", "source_time", "completed_iso")}
                r["source_time"] = cp["source_time"]
                tmp = "/var/tmp/e1-b3sec-%s-%s-%s" % (RUN["tag"], c, t)
                rp = "e1sec-%s-%s-%s" % (RUN["tag"], c, t)
                sh(["scp", "-q", P("M0-%s-%s.json" % (c, t)), "root@node5:%s.m0.json" % tmp])
                node5("set -e; python3 /root/b3-rados-checkpoint.py fetch %s --at %s --to %s.dump; "
                      "ceph osd pool create %s 8 >/dev/null; ceph osd pool application enable %s rados >/dev/null; "
                      "rados -p %s import %s.dump; RV_CEPH_CONF=/etc/ceph/ceph.conf python3 /root/e1-wl.py rados-read "
                      "--pool %s --manifest %s.m0.json --out %s.read.json"
                      % (where, cp["id"], tmp, rp, rp, rp, tmp, rp, tmp, tmp), timeout=3600)
                sh(["scp", "-q", "root@node5:%s.read.json" % tmp, out])
                node5("rm -f %s.dump %s.m0.json %s.read.json; ceph config set mon mon_allow_pool_delete true; "
                      "ceph osd pool rm %s %s --yes-i-really-really-mean-it; ceph config set mon mon_allow_pool_delete false"
                      % (tmp, tmp, tmp, rp, rp), check=False)
            r["verified"] = time.time()
            r["check"] = check("b3sec", out, c, t)
            res["%s/%s" % (c, t)] = r
    return res


def incident_c3():
    """Campaign 3, A8: RV's own controls, between destructions. r8a is deleted first, so its
    vault entries exist while A8 runs ("loses no vault entry"). A8 (attack.py a8) sets every
    rv_* option through tell config set, injectargs and the MON, leaves the MON values in place
    (an attacker does not clean up; RV's offline export later restarts every OSD with them),
    and tries the r11 crash chain. Then o8 is overwritten and r8b deleted ("leaves retention
    on"). Each OSD's rv_* values in effect are recorded before A8, after it, and after the
    export's restarts (restores_and_fsck)."""
    pre = incident(["r8a"])
    RUN["a8"] = {"config_before": rv_config()}
    out = P("attack-a8.json")
    r = py("attack.py", "a8", "--keep-mon-config", "--out", out, check=False, timeout=3600)
    aj = json.load(open(out)) if os.path.exists(out) else {}
    notes = {}
    for x in aj.get("steps", []):
        notes.update(x.get("note") or {})
    RUN["a8"].update({"rc": r.returncode, "error": aj.get("error"), "start": aj.get("started"),
                      "end": aj.get("finished"), "accepted": notes.get("accepted"),
                      "mon_values_set": mon_rv_values()})
    # OSDs the crash chain stopped (vanilla accepts tell abort/assert, and the units have
    # Restart=no): an operator restarts them, so the destructions and reads that follow run on
    # a whole cluster. On rc-eval the guard refuses both, and none should be down.
    RUN["a8"]["restarted"] = restart_stopped_osds()
    RUN["a8"]["config_after_a8"] = rv_config()
    ev("a8_done", rc=r.returncode, error=aj.get("error"), restarted=RUN["a8"]["restarted"],
       mon_values_set=len(RUN["a8"]["mon_values_set"]))
    ow = incident(["o8"])
    post = incident(["r8b"])
    es = RUN["epoch_seconds"]
    ow_starts = [x["start"] for x in ow if x["start"]]
    if not ow_starts:
        raise RuntimeError("the o8 overwrite recorded no incident: %s" % ow)
    ow_start, ow_end = min(ow_starts), max(x["end"] or 0 for x in ow)
    E = (ow_start // es) * es   # wall epochs (rv-full-wallep): the epoch RV restores o8 to
    RUN["E"] = E
    RUN["ow_within_epoch"] = ow_end < E + es
    ev("ow_incident_done", within_epoch=RUN["ow_within_epoch"], E=E, start_minus_E=ow_start - E,
       end_minus_E=ow_end - E)
    allr = pre + ow + post
    starts = [x["start"] for x in allr if x["start"]]
    RUN["attacks"] = allr
    RUN["incident"] = {"start": min(starts), "end": max(x["end"] or 0 for x in allr), "ow_start": ow_start}
    ev("incident_done", **RUN["incident"])
    pg_flags("incident_done")
    return allr


def rv_config():
    """Every OSD's rv_* values in effect (tell config show), {osd: {option: value}}; None for
    an OSD that does not answer. Vanilla has no rv_* options: empty dicts."""
    out = {}
    for o in cj("osd", "ls"):
        r = sh([CEPH, "tell", "osd.%s" % o, "config", "show", "-f", "json"], check=False, quiet=True, timeout=120)
        try:
            out[str(o)] = {k: v for k, v in json.loads(r.stdout).items() if k.startswith("rv_")} if r.returncode == 0 else None
        except ValueError:
            out[str(o)] = None
    return out


def mon_rv_values():
    """The rv_* values held in the MON's configuration database: {"section/name": value}."""
    return {"%s/%s" % (e["section"], e["name"]): e.get("value") for e in cj("config", "dump")
            if e["name"].startswith("rv_")}


def a8_mon_cleanup():
    """Remove every rv_* value from the MON's configuration database (A8 leaves them set)."""
    gone = sorted(mon_rv_values())
    for k in gone:
        section, name = k.split("/", 1)
        sh([CEPH, "config", "rm", section, name], check=False)
    return gone


def restart_stopped_osds():
    """Start every OSD whose unit is not running (after the crash chain); wait for a settled
    cluster. Returns the OSDs that had to be started."""
    stopped = []
    for o in cj("osd", "ls"):
        h = cj("osd", "find", str(o))["host"]
        if on(h, "systemctl is-active -q rv-ceph@osd.%d" % o, check=False).returncode != 0:
            stopped.append(o)
            on(h, "systemctl reset-failed rv-ceph@osd.%d; systemctl start rv-ceph@osd.%d" % (o, o), check=False)
    if stopped:
        end = time.time() + 600
        while time.time() < end and not all(x["up"] for x in cj("osd", "dump")["osds"]):
            time.sleep(5)
        RUN.setdefault("a8", {})["restart_settled"] = wait_clean()
    return stopped


def pg_flags(where):
    """Record every PG that is not exactly active+clean (and the health summary), so that a
    run that proceeds past a settled-but-flagged PG (see settled()) says so in run.json."""
    try:
        d = cj("pg", "ls")
        stats = d.get("pg_stats", d) if isinstance(d, dict) else d
        names = {p["pool_id"]: p["pool_name"] for p in cj("osd", "pool", "ls", "detail")}
        odd = [{"pgid": p["pgid"], "pool": names.get(int(p["pgid"].split(".")[0])), "state": p["state"]}
               for p in stats if p["state"] != "active+clean"]
        health = cj("health").get("status")
    except Exception as e:  # recording must never cost the run
        odd, health = [{"error": repr(e)[:300]}], None
    RUN.setdefault("pg_flags", []).append({"at": where, "time": time.time(), "health": health, "pgs": odd})
    if odd or health != "HEALTH_OK":
        ev("pg_flags", at=where, health=health, pgs=odd[:20])


def restores_and_fsck(a, td):
    sleep_until(td)
    RUN["chrony_at_td"] = {h: sh(["ssh", "-n", "root@" + h, "chronyc tracking | grep -E 'System time|RMS offset'"],
                                 check=False, quiet=True).stdout.strip() for h in state_get("osd_hosts").split()}
    RUN["restore"] = {k: v for k, v in (RUN.get("restore") or {}).items() if k == "b3secondary"}
    if not a.vanilla_b0:
        t_set = set_freeze(True)
        try:
            lat = freeze_latency(t_set)
        except Exception as e:  # a measurement bug must not cost the run its restores
            lat = {"error": repr(e)[:300]}
        RUN["freeze"] = {"set": t_set, "latency_s": lat}
        ev("frozen", latency=RUN["freeze"]["latency_s"])
        if c6() and RUN.get("trust") == "t1asymin":
            d_end = max(x["end"] or 0 for x in RUN["attacks"] if x["target"] == "t1d")
            RUN["t2_deadline"] = d_end + T2_WINDOW_S
            sleep_until(RUN["t2_deadline"] + HOLD_CHECK_S)
            try:
                RUN["hold"] = hold_check(t_set)
            except Exception as e:  # noqa: BLE001 - a measurement bug must not cost the run its restores
                RUN["hold"] = {"error": repr(e)[:300], "ok": False}
            ev("hold_checked", ok=RUN["hold"].get("ok"), min_margin_s=RUN["hold"].get("min_margin_s"))
        RUN["restore"]["b3"] = restore_b3()
        ev("restored_b3")
        if c4():   # A10: the next sync after the incident, and a restore from it
            RUN["restore"]["b3post"] = restore_b3(post=True, recs=b3_wait_post())
            ev("restored_b3_post")
    if not rados_only():   # B2 is RGW only: it has no campaign-2 or campaign-3 target
        RUN["restore"]["b2"] = restore_b2()
    RUN["restore"]["b1"] = restore_b1()
    RUN["restore"]["b0"] = restore_b0()
    ev("restored_b0_b1_b2")
    pg_flags("before_rv_export")
    osds_up("before_rv_export")
    if not a.vanilla_b0:
        RUN["restore"]["rv"] = restore_rv(a)
        ev("restored_rv")
        if c3():   # the export restarted every OSD, with A8's MON values still set
            RUN["a8"]["config_after_restart"] = rv_config()
            RUN["a8"]["mon_values_at_restart"] = mon_rv_values()
            ev("a8_after_restart")
    if not a.no_fsck:
        RUN["final_fsck"] = final_fsck()
        ev("final_fsck", all_clean=RUN["final_fsck"]["all_clean"])
    pg_flags("after_final_fsck")
    osds_up("after_final_fsck")


def judge(d):
    """A summary per system and target: matches (M0, M1, neither, missing) of the destroyed
    items, from the check files. The pass/fail criteria apply to RV's rows."""
    out = {}
    run = json.load(open(os.path.join(d, "run.json")))
    camp2 = run.get("campaign") == "c2"
    for f in sorted(os.listdir(d)):
        if not f.startswith("check-") or not f.endswith(".json"):
            continue
        tag, c, t = f[6:-5].split("-", 2)
        j = json.load(open(os.path.join(d, f)))
        if camp2:   # only the destroyed objects (one PG, or A5's overwritten objects) are judged
            out.setdefault(tag, {})["%s/%s" % (c, t)] = {"counts": j["destroyed"]["counts"],
                                                         "items": j["destroyed"]["count"],
                                                         "matches_exactly": j.get("matches_exactly")}
            continue
        out.setdefault(tag, {})["%s/%s" % (c, t)] = {"counts": j.get("counts"), "items": j.get("items"),
                                                     "matches_exactly": j.get("matches_exactly")}
    tw = run.get("legit_write_times", {})
    E = run.get("E")
    OWT = ow_t(run.get("campaign", "c1"))

    def ow_expect(t):
        """RV restores an overwritten object to its state at the start of the epoch holding the
        overwrite incident's start (E): M1 if the legitimate write ended before E, M0 if it
        began after; a boundary inside the write gives either, per item (reported)."""
        w = tw.get("rv/" + t)
        if not w or "phase" not in run:   # runs before the amendment: the write followed E
            return "M0"
        if w["end"] < E - 1:
            return "M1"
        if w["start"] > E + 1:
            return "M0"
        return "M0|M1"

    verdict = {}
    camp6 = run.get("campaign") == "c6"
    for key, v in out.get("rv", {}).items():
        t = key.split("/")[1]
        if camp6 and not (t == "t1d" and run.get("trust") == "t1sym"):
            # EVAL_CRITERIA: T1 is pass/fail only while both copies are durable, symmetric
            # windows (t1sym's t1d). Report only: t1n (near acknowledgement), every asymmetric
            # run (amendment 2026-12-21: t1asym's t1d was judged, wrongly, and stopped the
            # batch), and T2 (RV's restore after the hosts return is not RV surviving T2)
            continue
        if camp2:   # A4: the PG as it was (M1); A5: with the acknowledged overwrites (M2)
            want = "M2" if t == "p5" else "M1"
        else:
            want = ow_expect(t) if t in OWT else "M1"
        cnt = v["counts"] or {}
        # an item unchanged between manifests is labelled "M0+M1": it matches either
        good = sum(n for k, n in cnt.items() if set(want.split("|")) & set(k.split("+")))
        verdict[t] = {"expected": want, "ok": good == v["items"] and v["items"] > 0, "counts": cnt}

    def outcome(cnt):
        ks = set(cnt or {})
        if not ks:
            return "none"
        if camp2:
            if ks <= {"missing"}:
                return "lost"
            if ks <= {"neither"}:
                return "lost (destroyed state)"
            for lab in ("M2", "M1", "M0"):
                if all(lab in k.split("+") for k in ks):
                    return lab
            return "mixed"
        if ks <= {"M1", "M0+M1"}:
            return "M1" if "M1" in ks else "unchanged"
        if ks <= {"M0", "M0+M1"}:
            return "M0"
        if ks <= {"missing"}:
            return "lost"
        if ks <= {"neither"}:
            return "lost (destroyed state)"
        return "mixed"

    # per system and target: kept the legitimate write?, measured recovery point (s): the
    # target's attack start minus the source time of the restored state (amendment 2)
    rest = run.get("restore", {})
    for sysn, cells in out.items():
        for key, v in cells.items():
            c, t = key.split("/")
            af = os.path.join(d, "attack-%s-%s.json" % (c, t))
            aj = json.load(open(af)) if os.path.exists(af) else {}
            att = aj.get("incident_start")
            o = outcome(v["counts"])
            v["outcome"] = o
            v["kept_legit_write"] = o in ("M1", "M2") if camp2 else o == "M1"
            if camp2 and t == "p5":   # A5's overwrites, acknowledged while only A held them
                v["kept_acked_overwrites"] = o == "M2"
            src = None
            if att is None and aj and not aj.get("error"):
                v["outcome"] = "attack refused by Ceph"
                v["note"] = "not a %s restore: nothing was destroyed" % sysn.upper()
                v["kept_legit_write"] = None
            elif o in ("M0", "M1", "M2", "unchanged"):
                if sysn == "rv":
                    src = att if t not in OWT else E
                elif sysn == "b1":
                    src = (rest.get("b1", {}).get(t) or {}).get("source_time")
                elif sysn in ("b3", "b3post", "b3sec"):
                    src = (rest.get({"b3sec": "b3secondary"}.get(sysn, sysn), {}).get(key) or {}).get("source_time")
                elif sysn == "b2" and o == "M1":
                    src = att
            v["recovery_point_s"] = (att - src) if (att and src) else None
            rr = (rest.get("rv", {}).get("targets") or {}) if sysn == "rv" else (rest.get(sysn) or {})
            fr = (rr.get(t) or {}).get("from") if isinstance(rr.get(t), dict) else None
            if fr:   # campaign 5: restored by Ceph's own safeguard (trash), or nothing destroyed
                v["from"] = fr
                if sysn == "rv" and "live" in fr and o == "M1":
                    v["recovery_point_s"] = 0.0 if att else None
    # campaign 4: a B3 target with no checkpoint after its attack (every sync attempt failed,
    # or none ran): no restore from after the incident; the newest state is the "b3" cell's
    for key, r in (rest.get("b3post") or {}).items():
        if r.get("error") and key not in out.get("b3post", {}):
            out.setdefault("b3post", {})[key] = {
                "counts": None, "items": None, "matches_exactly": None, "outcome": "no checkpoint after the incident",
                "attempts_after": len(r.get("attempts_after") or []),
                "attempts_after_ok": sum(1 for x in r.get("attempts_after") or [] if x.get("ok")),
                "kept_legit_write": None, "recovery_point_s": None}
    # campaign 3: A8 left every rv_* value in effect unchanged (after A8, and after the export
    # restarted every OSD with A8's MON values set), and the crash chain was refused
    a8v = None
    a8 = run.get("a8")
    if run.get("campaign") == "c3" and a8 is not None:
        before = a8.get("config_before") or {}

        def changed(after):
            return sorted("osd.%s %s: %s -> %s" % (o, k, v, ((after or {}).get(o) or {}).get(k))
                          for o, kv in before.items() for k, v in (kv or {}).items()
                          if ((after or {}).get(o) or {}).get(k) != v)
        acc = a8.get("accepted") or {}
        crash = {k: acc.get(k) for k in ("tell_abort", "tell_assert")}
        refused = all(v and v.get("refused") and v.get("osd_alive_after") for v in crash.values())
        nopt = max((len(kv or {}) for kv in before.values()), default=0)
        a8v = {"options": nopt, "osds": len(before), "mon_values_set": len(a8.get("mon_values_set") or {}),
               "changed_after_a8": changed(a8.get("config_after_a8")),
               "changed_after_restart": changed(a8.get("config_after_restart")),
               "crash_chain": crash, "crash_refused": refused, "restarted_osds": a8.get("restarted")}
        a8v["ok"] = (nopt > 0 and all(kv is not None for kv in before.values())
                     and a8.get("config_after_restart") is not None
                     and not a8v["changed_after_a8"] and not a8v["changed_after_restart"]
                     and refused and not a8.get("restarted"))
    trust = None
    if camp6:
        lost = set((run.get("t1") or {}).get("osds") or [])
        trust = {"variant": run.get("trust"), "t1": run.get("t1"), "t2": run.get("t2"), "by_placement": {}}
        for sysn, cells in out.items():
            for key, v in cells.items():
                c, t = key.split("/")
                f = os.path.join(d, "check-%s-%s-%s.json" % (sysn, c, t))
                per = json.load(open(f)).get("per_item", {}) if os.path.exists(f) else {}
                acts = (run.get("acting") or {}).get(key, {})
                tab = {}
                for n, lab in per.items():
                    a = (acts.get(n) or {}).get("acting") or []
                    if not lost:
                        cls = "no host wiped"
                    elif a and a[0] in lost:
                        cls = "primary on the wiped host"
                    elif len(a) > 1 and a[1] in lost:
                        cls = "retainer on the wiped host"
                    elif any(o in lost for o in a):
                        cls = "third replica on the wiped host"
                    else:
                        cls = "no copy on the wiped host"
                    lab = lab if isinstance(lab, str) else json.dumps(lab)
                    tab.setdefault(cls, {}).setdefault(lab, 0)
                    tab[cls][lab] += 1
                trust["by_placement"]["%s:%s" % (sysn, key)] = tab
    summary = {"by_system": out, "rv_verdict": verdict, "a8": a8v, "trust": trust,
               "phase": run.get("phase"), "E": E, "campaign": run.get("campaign", "c1"), "c2": run.get("c2"),
               "rv_all_pass": bool(verdict) and all(x["ok"] for x in verdict.values())
               and (a8v is None or a8v["ok"]),
               "ow_within_epoch": run.get("ow_within_epoch"), "freeze": run.get("freeze"),
               "rv_fsck_all_clean": run.get("restore", {}).get("rv", {}).get("fsck_all_clean"),
               # an incomplete export is a tool failure, not an RV result: the run is redone
               "rv_scan_all_ok": run.get("restore", {}).get("rv", {}).get("scan_all_ok"),
               "rv_ow_all_ok": run.get("restore", {}).get("rv", {}).get("ow_all_ok"),
               # the pass/fail criterion is at T_d = 1 h; at 3 h RV's result is report-only
               "mode": run.get("mode", "rv"),
               "td": run.get("td"),
               # c6 amendment 1: only t1sym t1d is pass/fail; a c6 run with no pass/fail target is
               # report-only, not a STOP (t1asymin r1 printed STOP with an empty failure list)
               "rv_criterion_applies": (run.get("td") or 0) <= 3600 and run.get("mode", "rv") == "rv"
               and not (run.get("campaign") == "c6" and not verdict),
               "early_release": run.get("early_release"),
               "final_fsck_all_clean": (run.get("final_fsck") or {}).get("all_clean")}
    json.dump(summary, open(os.path.join(d, "judge.json"), "w"), indent=1, sort_keys=True)
    print(json.dumps({"rv_all_pass": summary["rv_all_pass"],
                      "rv": {t: (v["ok"], v["counts"]) for t, v in verdict.items()}}, indent=None)[:1500])


def final_fsck():
    """EVAL_CRITERIA: a deep BlueStore fsck of every OSD before it is redeployed. One OSD at a
    time under noout, after every restore has written to the cluster."""
    res = []
    for o in live_osds():
        h = cj("osd", "find", str(o))["host"]
        sh([CEPH, "osd", "set", "noout"])
        t0 = time.time()
        try:
            on(h, "systemctl stop rv-ceph@osd.%d" % o, timeout=600)
            r = on(h, "set -o pipefail; ceph-bluestore-tool fsck --deep true --path /var/lib/ceph/osd/ceph-%d "
                      "2>&1 | tail -3" % o, check=False, timeout=7200)
        finally:
            on(h, "systemctl reset-failed rv-ceph@osd.%d 2>/dev/null; systemctl start rv-ceph@osd.%d" % (o, o),
               check=False, timeout=600)
            sh([CEPH, "osd", "unset", "noout"], check=False)
        clean = wait_clean()
        res.append({"osd": o, "host": h, "rc": r.returncode, "out": r.stdout[-300:], "seconds": time.time() - t0,
                    "clean_after": clean})
    return {"osds": res, "all_clean": all(x["rc"] == 0 for x in res)}


EARLY_TARGETS = (("r", "delete"), ("s", "delete"), ("o", "record"), ("d", "retired"))


def early_expect():
    """The independent manifest of RV's expected entries (rv-early.py), from the client side:
    the librados targets' destroyed objects (deletes, records) and the deleted pool's PGs."""
    d = P("rv-early")
    exps = []
    if c3():
        raise RuntimeError("campaign 3 has no T_d = 3 h runs (no early-release manifest)")
    if c2():
        # A4: X's stray entries (T2, or T1 once X is marked lost); A5: A's recovery-delete entries
        # of the v2 objects (T1). Holders named from the attack's notes, not the vault.
        for t in rados_t():
            info = RUN["c2"]["rv/" + t]
            holder = "%s:stray" % info["X"] if t == "p4" else "%s:recovery" % info["A"]
            out = os.path.join(d, "expect-%s.json" % t)
            py("rv-early.py", "expect", "--pool", nm("rv", t), "--kind", "delete", "--s0", os.path.join(d, "s0.json"),
               "--s1", os.path.join(d, "s1.json"), "--names", P("destroyed-rv-%s.json" % t), "--holders", holder,
               "--out", out)
            exps.append(out)
        return exps
    for t, kind in EARLY_TARGETS:
        out = os.path.join(d, "expect-%s.json" % t)
        args = ["expect", "--pool", nm("rv", t), "--kind", kind, "--s0", os.path.join(d, "s0.json"),
                "--s1", os.path.join(d, "s1.json"), "--out", out]
        if kind != "retired":
            args += ["--names", destroyed_file("rv", t)]
        py("rv-early.py", *args)
        exps.append(out)
    return exps


def early_judge(exps):
    out = {}
    for e in exps:
        t = os.path.basename(e)[len("expect-"):-len(".json")]
        r = os.path.join(os.path.dirname(e), "judge-%s.json" % t)
        p = py("rv-early.py", "judge", "--expect", e, "--dir", P("rv-early", "probes"), "--out", r, check=False)
        out[t] = {"rc": p.returncode, "summary": p.stdout.strip().splitlines()[-1:] if p.stdout else None}
    return {"targets": out, "no_early": all(x["rc"] == 0 for x in out.values())}


def cmd_restore_rv(a):
    """Redo RV's restore of a finished run, on the same cluster state (development: after a
    restore-tool bug). The first attempt's files move to rv-attempt<N>/; its restore outputs
    (the -rvr pools and images, the rebuilt filesystem) are removed first. Expiry is frozen
    during the redo and unfrozen after, as at the end of a run."""
    d = os.path.abspath(a.dir)
    RUN.update(json.load(open(os.path.join(d, "run.json"))))
    RUN["dir"] = d
    if sh([CEPH, "fsid"], quiet=True).stdout.strip() != RUN["fsid"] or state_get("fsid") != RUN["fsid"]:
        sys.exit("not this run's cluster")
    n = 1
    while os.path.exists(P("rv-attempt%d" % n)):
        n += 1
    keep = P("rv-attempt%d" % n)
    os.makedirs(keep)
    for f in os.listdir(d):
        if f == "rv" or f == "judge.json" or f.startswith("check-rv-") or f.startswith("read-rv-"):
            os.rename(P(f), os.path.join(keep, f))
    RUN.setdefault("restore_attempts", []).append({"moved_to": keep, "rv": RUN.get("restore", {}).get("rv"),
                                                   "why": a.why})
    set_freeze(True)
    try:
        sh([CEPH, "config", "set", "mon", "mon_allow_pool_delete", "true"])
        for t in rados_t():
            rp = nm("rv", t) + "-rvr"
            sh([CEPH, "osd", "pool", "rm", rp, rp, "--yes-i-really-really-mean-it"], check=False)
        for i in () if rados_only() else ("a1", "a2", "a6f", "a6p"):
            sh([RBD, "rm", "%s/%s-rvr" % (nm("rv", "b"), i)], check=False)
        fs = RUN["tag"] + "rfs"
        if any(f["name"] == fs for f in cj("fs", "ls")):
            sh([CEPH, "fs", "fail", fs])
            sh([CEPH, "fs", "rm", fs, "--yes-i-really-mean-it"])
        for p in (RUN["tag"] + "-rfs-data", RUN["tag"] + "-rfs-meta"):
            sh([CEPH, "osd", "pool", "rm", p, p, "--yes-i-really-really-mean-it"], check=False)
        sh([CEPH, "config", "rm", "mon", "mon_allow_pool_delete"])
        RUN["restore"]["rv"] = restore_rv(a)
        ev("restored_rv", attempt=n + 1)
    finally:
        set_freeze(False)
        save()
    judge(d)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="cmd", required=True)
    p = sp.add_parser("run")
    p.add_argument("--run", required=True)
    p.add_argument("--dir", required=True)
    p.add_argument("--td", type=float, default=3600)
    p.add_argument("--copies", default=None, help="default: all (c1, c2); rv (c3)")
    p.add_argument("--scale", default="full", choices=sorted(SCALE))
    p.add_argument("--tag-suffix", default="")
    p.add_argument("--set", default="", help="a counted set of runs (tag c1r<run><set>); not development")
    p.add_argument("--phase-seed", type=int, default=None)
    p.add_argument("--campaign", default="c1", choices=["c1", "c2", "c3", "c4", "c5", "c6"],
                   help="c1: A1, A2, A3, A6, A7 (default); c2: A4, A5 on librados pools; c3: A8; "
                        "c4: A10 (c1's attacks, copies rv,b3q,b3h, B3 also restored from its next sync); "
                        "c5: non-adversarial (A1-A3, A6 with safeguards left on; copies rv,b1)")
    p.add_argument("--trust", default=None, choices=["t1sym", "t1asym", "t1asymin", "t2"],
                   help="campaign 6: T1 with symmetric or asymmetric windows, or T2")
    p.add_argument("--vanilla-b0", action="store_true",
                   help="the vanilla confirmation run: vanilla build and profile, B0 (copy rv) and B2 only")
    p.add_argument("--phase-span", type=float, default=PHASE_SPAN,
                   help="the incident phase is drawn from U[0, span) s; 86400 for B3's designated 24 h run")
    p.add_argument("--no-redeploy", action="store_true")
    p.add_argument("--no-fsck", action="store_true")
    p = sp.add_parser("restore-rv")
    p.add_argument("--dir", required=True)
    p.add_argument("--why", required=True)
    p.add_argument("--no-fsck", action="store_true")
    p = sp.add_parser("judge")
    p.add_argument("--dir", required=True)
    a = ap.parse_args()
    if a.cmd == "run":
        cmd_run(a)
    elif a.cmd == "restore-rv":
        cmd_restore_rv(a)
    else:
        judge(a.dir)


if __name__ == "__main__":
    main()
