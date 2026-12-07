#!/usr/bin/env python3
"""AB1, the causal test for two retainers (EVAL_CRITERIA_P0.md, AB1; plan.md §5).

Run on node0 as root in the build's environment (sudo -E, rv-env). One deployment per
(policy, stray retention): ab1-batch.sh redeploys the OSDs with profile
ab1-<policy>-stray<on|off> (rv-full-wallep + rv_retain_policy + rv_stray_retention) and
installs policy-ab1.conf (48 h windows) on the OSD hosts.

  ab1.py setup      --dir D                     pools ab1 (32 PGs, size 3) and ab1sz1 (8 PGs)
  ab1.py calibrate  --dir D [--bursts 10]       delete bursts without a kill: when acks land
  ab1.py trials     --dir D --seq kill-replica|kill-primary [--max 100] [--straddling 20]
  ab1.py special    --dir D                     size 1 (3 runs) and primary-temp (4 runs)
  ab1.py scan       --dir D [--tag T] [--skip-osd N]
                                                every OSD stopped in turn, its vault scanned
                                                offline (vault-scan.py), restarted
  ab1.py judge      --dir D                     lost deletes per trial, from the scan
  ab1.py wipe       --dir D --run K             permanent device loss: 16 deletes in one PG,
                                                then one retaining OSD destroyed (purged, its
                                                devices wiped), recovery, a scan of the rest

A trial (plan.md §5, the correctness study's c03/c04 sequence on this cluster):
 1. 16 objects (4 KiB-8 MiB, seeded) written into one PG of pool ab1 (the PG rotates), their
    sha256 recorded by the client.
 2. Every delete issued at once (librados aio) at wall time t; the target OSD (the PG's
    designated replica, acting rank 1, or its primary) SIGKILLed on its own host at
    t + delay, delay ~ U(0, D) with D from the calibration (the median time until the last
    ack of a burst without a kill). Clocks: chrony (offsets recorded by the batch).
 3. All acks awaited (180 s). The killed OSD's PG log of that PG read offline
    (ceph-objectstore-tool --op log): which deletes it committed.
 4. The target marked out; PGs active+clean without it. Then restarted (still out): its
    PG copies are strays, which the primaries purge; wait until it holds no PG. Marked in;
    active+clean.
A trial straddles the boundary if at least one delete was acknowledged after the kill and is
absent from the killed OSD's PG log. Lost delete: an acknowledged delete with no intact vault
entry, on any OSD, whose bytes match the client's sha256 (judge, from the disk scan).
"""
import argparse
import hashlib
import json
import os
import random
import statistics
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(REPO, "scripts"))
import pgmap  # noqa: E402

CEPH = "/usr/local/bin/ceph"
CONF = "/etc/ceph/ceph.conf"
STATE = "/etc/ceph/rv-eval.state"
POOL, POOL1 = "ab1", "ab1sz1"
SIZES = [4096, 65536, 1048576, 4194304, 8388608]
NOBJ = 16
USER = os.environ.get("SUDO_USER")
REMOTE = "/usr/local/lib/rv-scan"


def sh(cmd, check=True, timeout=3600, text=True):
    if cmd[0] in ("ssh", "scp") and os.geteuid() == 0 and USER:
        cmd = ["sudo", "-u", USER, "-H"] + cmd
    r = subprocess.run(cmd, capture_output=True, text=text, timeout=timeout)
    if check and r.returncode:
        raise RuntimeError("%s: rc=%d %s" % (" ".join(cmd)[:200], r.returncode, str(r.stdout + r.stderr)[-600:]))
    return r


def deploy_sh(script, timeout=3600):
    """A bash snippet with the deploy helpers (env.sh, lib-osd.sh), as the eval user."""
    cmd = ["bash", "-c", ". %s/deploy/env.sh; . %s/deploy/lib-osd.sh; %s" % (HERE, HERE, script)]
    if os.geteuid() == 0 and USER:
        cmd = ["sudo", "-u", USER, "-H"] + cmd
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if r.returncode:
        raise RuntimeError("deploy_sh %s: rc=%d %s" % (script[:100], r.returncode, r.stderr[-600:]))
    return r


def on(h, script, **kw):
    return sh(["ssh", "-n", "root@" + h, ". /usr/local/lib/rv-env; " + script], **kw)


def cj(*a):
    return json.loads(sh([CEPH] + list(a) + ["-f", "json"]).stdout)


def state_get(k):
    for line in open(STATE):
        if line.startswith(k + "="):
            return line.split("=", 1)[1].strip()
    return None


def log(d, **kw):
    kw["t"] = time.time()
    with open(os.path.join(d, "events.jsonl"), "a") as f:
        f.write(json.dumps(kw) + "\n")
    print(json.dumps(kw)[:400], flush=True)


def pg_counts_clean():
    st = cj("pg", "stat")
    s = st.get("pg_summary", st)
    states = s.get("num_pg_by_state", [])
    n = sum(x["num"] for x in states)
    return n and all(x["name"] == "active+clean" for x in states)


def wait_clean(timeout=1800, streak=3):
    end, k = time.time() + timeout, 0
    while time.time() < end:
        k = k + 1 if pg_counts_clean() else 0
        if k >= streak:
            return True
        time.sleep(2)
    return False


def osd_host(o):
    return cj("osd", "find", str(o))["host"]


def osd_up(o):
    return any(x["osd"] == o and x["up"] for x in cj("osd", "dump")["osds"])


def osd_num_pgs(o):
    r = sh([CEPH, "tell", "osd.%d" % o, "status", "-f", "json"], check=False, timeout=60)
    if r.returncode:
        return None
    return json.loads(r.stdout).get("num_pgs")


def start_osd(o, h):
    on(h, "systemctl reset-failed rv-ceph@osd.%d 2>/dev/null; systemctl start rv-ceph@osd.%d" % (o, o))
    for _ in range(200):
        if osd_up(o):
            return True
        time.sleep(3)
    return False


def pool_info(name):
    p = [x for x in cj("osd", "pool", "ls", "detail") if x["pool_name"] == name][0]
    return p["pool_id"], p["pg_num"]


def config_of(d):
    # Every OSD's running values, which must agree. A just-recreated OSD (ab1 wipe) has no
    # config state until it reports in; wait for it rather than fail (2026-12-07: replica-
    # strayoff wipe 2 asked osd.0 1 s after wipe 1 had recreated it).
    keys = ("rv_retain_policy", "rv_stray_retention", "rv_epoch_clock", "rv_overwrite_retention")
    c = {}
    for o in sorted(int(x) for x in cj("osd", "ls")):
        for i in range(25):
            r = sh([CEPH, "config", "show", "osd.%d" % o, keys[0]], check=False)
            if r.returncode == 0:
                break
            time.sleep(5)
        v = {k: sh([CEPH, "config", "show", "osd.%d" % o, k]).stdout.strip() for k in keys}
        if c and v != c:
            raise RuntimeError("osd.%d config %s differs from %s" % (o, v, c))
        c = v
    c["versions"] = cj("versions")["osd"]
    c["fsid"] = sh([CEPH, "fsid"]).stdout.strip()
    c["build"], c["profile"], c["config"] = state_get("build"), state_get("profile"), state_get("config")
    return c


# ------------------------------------------------------------------ objects and deletes

def rados_io(pool):
    import rados
    c = rados.Rados(conffile=CONF)
    c.connect(timeout=60)
    return c, c.open_ioctx(pool)


def write_objects(io, names, rng):
    out = {}
    for n in names:
        sz = rng.choice(SIZES)
        data = rng.randbytes(sz)
        io.write_full(n, data)
        out[n] = {"size": sz, "sha256": hashlib.sha256(data).hexdigest()}
    return out


def delete_burst(io, names, t_issue, timeout=180):
    """aio_remove for every name at wall time t_issue; per name rc and ack wall time."""
    res = {n: {"rc": None, "ack": None} for n in names}
    lock = threading.Lock()

    def cb(n):
        def f(comp):
            with lock:
                res[n]["ack"] = time.time()
                res[n]["rc"] = comp.get_return_value()
        return f
    while time.time() < t_issue - 0.002:
        time.sleep(max(0.0, min(0.2, t_issue - time.time() - 0.002)))
    while time.time() < t_issue:
        pass
    issued = time.time()
    comps = [io.aio_remove(n, oncomplete=cb(n)) for n in names]
    issued_end = time.time()
    end = time.time() + timeout
    for c in comps:
        while not c.is_complete() and time.time() < end:
            time.sleep(0.02)
    return issued, issued_end, res


KILLER = r'''
import os, sys, time
T = float(sys.argv[1]); pid = int(sys.argv[2])
while time.time() < T - 0.003:
    time.sleep(max(0.0, min(0.2, T - time.time() - 0.003)))
while time.time() < T:
    pass
os.kill(pid, 9)
print(repr(time.time()))
'''


def schedule_kill(h, o, t_kill):
    pid = on(h, "systemctl show -p MainPID --value rv-ceph@osd.%d" % o).stdout.strip()
    if not pid or pid == "0":
        raise RuntimeError("osd.%d has no MainPID" % o)
    cmd = ["ssh", "-n", "root@" + h, "python3 -c %s %r %s" % (shquote(KILLER), t_kill, pid)]
    if os.geteuid() == 0 and USER:
        cmd = ["sudo", "-u", USER, "-H"] + cmd
    return subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True), int(pid)


def shquote(s):
    return "'" + s.replace("'", "'\"'\"'") + "'"


def pglog_deletes(h, o, pgid, names):
    """Which of `names` have a delete entry in the PG log of osd o (stopped), read offline."""
    r = on(h, "ceph-objectstore-tool --data-path /var/lib/ceph/osd/ceph-%d --pgid %s --op log 2>/dev/null"
           % (o, pgid), check=False, timeout=600)
    if r.returncode:
        return None, r.stderr[-300:]
    try:
        j = json.loads(r.stdout)
    except ValueError:
        return None, "unparsable log output"
    ents = j.get("pg_log_t", j).get("log", [])
    found = set()
    for e in ents:
        if e.get("op") != "delete":
            continue
        soid = e.get("soid", "")
        for n in names:
            if (":::%s:" % n) in soid:
                found.add(n)
    return sorted(found), None


# ------------------------------------------------------------------ commands

def cmd_setup(a):
    d = a.dir
    os.makedirs(d, exist_ok=True)
    for p, n in ((POOL, 32), (POOL1, 8)):
        if not any(x["pool_name"] == p for x in cj("osd", "pool", "ls", "detail")):
            sh([CEPH, "osd", "pool", "create", p, str(n), str(n), "replicated", "--autoscale-mode=off"])
            sh([CEPH, "osd", "pool", "application", "enable", p, "rados"])
    sh([CEPH, "balancer", "on"])
    wait_clean()
    # balance, then freeze placement for the set (P0 report, observation 1)
    last, since = None, time.time()
    while time.time() - since < 120:
        n = len(cj("osd", "dump").get("pg_upmap_items", []))
        if n != last:
            last, since = n, time.time()
        time.sleep(10)
    sh([CEPH, "balancer", "off"])
    wait_clean()
    cfg = config_of(d)
    cfg["pools"] = {p: pool_info(p) for p in (POOL, POOL1)}
    cfg["chrony"] = {h: on(h, "chronyc tracking | grep -E 'System time'", check=False).stdout.strip()
                     for h in state_get("osd_hosts").split()}
    cfg["policy"] = {h: on(h, "sha256sum /etc/ceph/replicavault-policy.conf; cat /etc/ceph/replicavault-policy.conf",
                           check=False).stdout for h in state_get("osd_hosts").split()}
    json.dump(cfg, open(os.path.join(d, "setup.json"), "w"), indent=1)
    log(d, event="setup", **{k: cfg[k] for k in ("rv_retain_policy", "rv_stray_retention", "rv_epoch_clock")})


def names_in(pool_id, pg_num, pgid, prefix, count):
    out, i = [], 0
    while len(out) < count:
        n = "%s-%d" % (prefix, i)
        if pgmap.pg_of(pool_id, pg_num, n) == pgid:
            out.append(n)
        i += 1
    return out


def cmd_calibrate(a):
    d = a.dir
    pid, pgn = pool_info(POOL)
    c, io = rados_io(POOL)
    rng = random.Random("ab1-cal")
    durs = []
    for b in range(a.bursts):
        pgid = "%d.%x" % (pid, b % pgn)
        names = names_in(pid, pgn, pgid, "cal%d" % b, NOBJ)
        write_objects(io, names, rng)
        t = time.time() + 0.5
        issued, _, res = delete_burst(io, names, t)
        acks = sorted(r["ack"] - issued for r in res.values() if r["ack"])
        durs.append({"first": acks[0], "median": statistics.median(acks), "last": acks[-1], "pg": pgid})
    io.close()
    c.shutdown()
    D = statistics.median(x["last"] for x in durs)
    out = {"bursts": durs, "max_delay": D,
           "rule": "kill delay ~ U(0, median over bursts of the time to the last ack); set on when the kill "
                   "lands relative to the acks, never on losses"}
    json.dump(out, open(os.path.join(d, "calibration.json"), "w"), indent=1)
    log(d, event="calibrated", max_delay=D, last_acks=[round(x["last"], 4) for x in durs])


def one_trial(d, seq, k, io, pid, pgn, max_delay, rng):
    pg = k % pgn
    pgid = "%d.%x" % (pid, pg)
    acting = [p["acting"] for p in cj("pg", "ls-by-pool", POOL)["pg_stats"] if p["pgid"] == pgid][0]
    target = acting[1] if seq == "kill-replica" else acting[0]
    h = osd_host(target)
    names = names_in(pid, pgn, pgid, "%s-t%d" % (seq, k), NOBJ)
    objs = write_objects(io, names, rng)
    delay = rng.uniform(0, max_delay)
    t_issue = time.time() + 2.5
    killer, kpid = schedule_kill(h, target, t_issue + delay)
    issued, issued_end, res = delete_burst(io, names, t_issue)
    kout, kerr = killer.communicate(timeout=60)
    try:
        t_kill = float(kout.strip())
    except ValueError:
        raise RuntimeError("kill failed: %s %s" % (kout, kerr))
    # the unit is down now (Restart=no); its PG log, offline
    for _ in range(60):
        if on(h, "systemctl is-active -q rv-ceph@osd.%d" % target, check=False).returncode:
            break
        time.sleep(0.5)
    logged, lerr = pglog_deletes(h, target, pgid, names)
    for n, r in res.items():
        r.update(objs[n])
        r["ack_after_kill"] = r["ack"] is not None and r["ack"] > t_kill
        r["in_killed_osd_log"] = None if logged is None else n in logged
    straddling = logged is not None and any(r["rc"] == 0 and r["ack_after_kill"] and not r["in_killed_osd_log"]
                                            for r in res.values())
    # out, recover without it, return as a stray, purge, in
    t0 = time.time()
    sh([CEPH, "osd", "out", str(target)])
    clean_out = wait_clean()
    t1 = time.time()
    up = start_osd(target, h)
    pgs_left = None
    for _ in range(300):
        pgs_left = osd_num_pgs(target)
        if pgs_left == 0:
            break
        time.sleep(2)
    t2 = time.time()
    sh([CEPH, "osd", "in", str(target)])
    clean_in = wait_clean()
    rec = {"trial": k, "seq": seq, "pg": pgid, "acting": acting, "target": target, "host": h,
           "delay": delay, "t_issue": issued, "issue_spread": issued_end - issued, "t_kill": t_kill,
           "kill_after_issue": t_kill - issued, "killed_pid": kpid, "objects": res,
           "pglog_error": lerr, "straddling": straddling,
           "acked": sum(r["rc"] == 0 for r in res.values()),
           "acked_after_kill": sum(r["rc"] == 0 and r["ack_after_kill"] for r in res.values()),
           "not_acked": sum(r["rc"] != 0 for r in res.values()),
           "clean_without_target": clean_out, "target_restarted": up, "target_pgs_after_purge": pgs_left,
           "clean_after_in": clean_in, "recover_s": t1 - t0, "stray_purge_s": t2 - t1, "in_s": time.time() - t2}
    with open(os.path.join(d, "trials.jsonl"), "a") as f:
        f.write(json.dumps(rec) + "\n")
    print("trial %s %d pg %s target osd.%d: kill %+.4f s, acked %d (after kill %d), straddling %s, "
          "recover %.0f s, purge %.0f s" % (seq, k, pgid, target, t_kill - issued, rec["acked"],
                                            rec["acked_after_kill"], straddling, rec["recover_s"],
                                            rec["stray_purge_s"]), flush=True)
    if not (clean_out and up and pgs_left == 0 and clean_in):
        raise RuntimeError("trial %d: cluster did not return to clean (%s)" % (k, rec))
    return rec


def cmd_trials(a):
    d = a.dir
    cal = json.load(open(os.path.join(d, "calibration.json")))
    pid, pgn = pool_info(POOL)
    p = os.path.join(d, "trials.jsonl")
    done = [json.loads(l) for l in open(p)] if os.path.exists(p) else []
    done = [r for r in done if r["seq"] == a.seq]
    c, io = rados_io(POOL)
    rng = random.Random("ab1-%s-%s-%d" % (config_of(d)["rv_retain_policy"], a.seq, len(done)))
    try:
        while len(done) < a.max and sum(r["straddling"] for r in done) < a.straddling:
            done.append(one_trial(d, a.seq, len(done), io, pid, pgn, cal["max_delay"], rng))
    finally:
        io.close()
        c.shutdown()
    log(d, event="trials_done", seq=a.seq, trials=len(done), straddling=sum(r["straddling"] for r in done))


def cmd_special(a):
    """size 1 (3 runs, 8 deletes each) and primary-temp (4 runs, slots 1, 2, 1, 2; 5 deletes)."""
    d = a.dir
    out = []
    rng = random.Random("ab1-special")
    allow = sh([CEPH, "config", "get", "mon", "mon_allow_pool_size_one"]).stdout.strip()
    pid1, pgn1 = pool_info(POOL1)
    c, io = rados_io(POOL1)
    sh([CEPH, "config", "set", "mon", "mon_allow_pool_size_one", "true"])
    try:
        for run in range(3):
            names = ["sz1-r%d-o%d" % (run, i) for i in range(16)]
            objs = write_objects(io, names, rng)
            sh([CEPH, "osd", "pool", "set", POOL1, "min_size", "1"])
            sh([CEPH, "osd", "pool", "set", POOL1, "size", "1", "--yes-i-really-mean-it"])
            wait_clean()
            dels = names[::2]
            acting = {n: cj("osd", "map", POOL1, n)["acting"] for n in dels}
            rc = {}
            for n in dels:
                rc[n] = sh(["/usr/local/bin/rados", "-p", POOL1, "rm", n], check=False).returncode
            sh([CEPH, "osd", "pool", "set", POOL1, "size", "3"])
            sh([CEPH, "osd", "pool", "set", POOL1, "min_size", "2"])
            wait_clean()
            out.append({"kind": "size1", "run": run, "pool": POOL1,
                        "objects": {n: dict(objs[n], rc=rc[n], acting=acting[n]) for n in dels}})
    finally:
        sh([CEPH, "osd", "pool", "set", POOL1, "size", "3"], check=False)
        sh([CEPH, "osd", "pool", "set", POOL1, "min_size", "2"], check=False)
        sh([CEPH, "config", "set", "mon", "mon_allow_pool_size_one", allow or "false"], check=False)
        io.close()
        c.shutdown()
    pid, pgn = pool_info(POOL)
    c, io = rados_io(POOL)
    try:
        for run in range(4):
            slot = 1 if run % 2 == 0 else 2
            pgid = "%d.%x" % (pid, (7 * run + 3) % pgn)
            acting = [p["acting"] for p in cj("pg", "ls-by-pool", POOL)["pg_stats"] if p["pgid"] == pgid][0]
            names = names_in(pid, pgn, pgid, "pt-r%d" % run, 8)
            objs = write_objects(io, names, rng)
            sh([CEPH, "osd", "primary-temp", pgid, str(acting[slot])])
            for _ in range(60):
                q = [p for p in cj("pg", "ls-by-pool", POOL)["pg_stats"] if p["pgid"] == pgid][0]
                if q["acting_primary"] == acting[slot] and q["state"].startswith("active"):
                    break
                time.sleep(1)
            at = {"acting": q["acting"], "primary": q["acting_primary"], "state": q["state"]}
            rc = {n: sh(["/usr/local/bin/rados", "-p", POOL, "rm", n], check=False).returncode for n in names[:5]}
            sh([CEPH, "osd", "rm-primary-temp", pgid])
            wait_clean()
            out.append({"kind": "primary-temp", "run": run, "pool": POOL, "pg": pgid, "slot": slot,
                        "acting_before": acting, "at_delete": at,
                        "objects": {n: dict(objs[n], rc=rc[n]) for n in names[:5]}})
    finally:
        io.close()
        c.shutdown()
    with open(os.path.join(d, "special.jsonl"), "a") as f:
        for r in out:
            f.write(json.dumps(r) + "\n")
    log(d, event="special_done", runs=len(out))


def scan_osd(d, o, tag, pools):
    h = osd_host(o)
    files = [os.path.join(REPO, "scripts", f) for f in ("vault-scan.py", "rvdigest.py")]
    sh(["scp", "-q"] + files + ["root@%s:/tmp/" % h])
    on(h, "install -d %s && install -m 0644 /tmp/vault-scan.py /tmp/rvdigest.py %s/" % (REMOTE, REMOTE))
    sh([CEPH, "osd", "set", "noout"])
    t0 = time.time()
    try:
        on(h, "systemctl stop rv-ceph@osd.%d" % o, timeout=600)
        r = on(h, "python3 %s/vault-scan.py $(command -v ceph-objectstore-tool) /var/lib/ceph/osd/ceph-%d %d "
                  "/var/tmp/ab1-mnt-%d --pools %s" % (REMOTE, o, o, o, ",".join(map(str, pools))),
               check=False, timeout=7200)
    finally:
        start_osd(o, h)
        sh([CEPH, "osd", "unset", "noout"], check=False)
    os.makedirs(os.path.join(d, "scan-" + tag), exist_ok=True)
    with open(os.path.join(d, "scan-" + tag, "osd%d.jsonl" % o), "w") as f:
        f.write(r.stdout)
    wait_clean()
    return {"osd": o, "rc": r.returncode, "err": r.stderr[-300:], "entries": r.stdout.count("\n"),
            "seconds": time.time() - t0}


def cmd_fsck(a):
    """AB1 criterion 3: a deep BlueStore fsck of every OSD, one at a time under noout (as
    rv-rbd-restore.py does in P0). Writes fsck-<tag>.json; fails if any fsck is not clean."""
    d, res = a.dir, []
    for o in sorted(int(x) for x in cj("osd", "ls")):
        h = osd_host(o)
        sh([CEPH, "osd", "set", "noout"])
        t0 = time.time()
        try:
            on(h, "systemctl stop rv-ceph@osd.%d" % o, timeout=600)
            r = on(h, "set -o pipefail; ceph-bluestore-tool fsck --deep true --path /var/lib/ceph/osd/ceph-%d "
                      "2>&1 | tail -3" % o, check=False, timeout=7200)
        finally:
            start_osd(o, h)
            sh([CEPH, "osd", "unset", "noout"], check=False)
        wait_clean()
        res.append({"osd": o, "host": h, "rc": r.returncode, "out": r.stdout[-300:],
                    "seconds": time.time() - t0})
        print("osd.%d fsck rc=%d %s" % (o, r.returncode, r.stdout.strip().splitlines()[-1:]), flush=True)
    with open(os.path.join(d, "fsck-%s.json" % a.tag), "w") as f:
        json.dump({"t": time.time(), "osds": res, "all_clean": all(x["rc"] == 0 for x in res)}, f, indent=1)
    if any(x["rc"] for x in res):
        raise RuntimeError("fsck not clean: %s" % [x["osd"] for x in res if x["rc"]])


def cmd_scan(a):
    d = a.dir
    pools = [pool_info(p)[0] for p in (POOL, POOL1)]
    osds = sorted(int(x) for x in cj("osd", "ls"))
    res = [scan_osd(d, o, a.tag, pools) for o in osds if o != a.skip_osd]
    log(d, event="scanned", tag=a.tag, osds=res)
    if any(r["rc"] for r in res):
        raise RuntimeError("scan failed: %s" % res)


def decode_vname(v):
    f = v.split("_")
    unhex = lambda x: bytes.fromhex(x).decode("utf-8", "surrogateescape")  # noqa: E731
    return {"pool": int(f[1]), "pgid": f[2], "oid": unhex(f[7])}


def load_scan(d, tag):
    ent = {}
    sd = os.path.join(d, "scan-" + tag)
    for fn in sorted(os.listdir(sd)):
        for line in open(os.path.join(sd, fn)):
            if not line.startswith("{"):
                continue
            e = json.loads(line)
            if "vname" not in e or not e["vname"].startswith("rv1_"):
                continue
            v = decode_vname(e["vname"])
            ent.setdefault((v["pool"], v["oid"]), []).append(
                {"osd": e["osd"], "intact": e.get("intact"), "sha256": e.get("data_sha256")})
    return ent


def held(ent, pool, name, sha):
    return sorted({e["osd"] for e in ent.get((pool, name), []) if e["intact"] and e["sha256"] == sha})


def cmd_judge(a):
    d = a.dir
    setup = json.load(open(os.path.join(d, "setup.json")))
    pid, pid1 = setup["pools"][POOL][0], setup["pools"][POOL1][0]
    ent = load_scan(d, a.tag)
    out = {"policy": setup["rv_retain_policy"], "stray_retention": setup["rv_stray_retention"], "seqs": {}}
    p = os.path.join(d, "trials.jsonl")
    trials = [json.loads(l) for l in open(p)] if os.path.exists(p) else []
    for seq in ("kill-replica", "kill-primary"):
        tt = [t for t in trials if t["seq"] == seq]
        if not tt:
            continue
        per = []
        for t in tt:
            lost = []
            holders = {}
            for n, r in t["objects"].items():
                if r["rc"] != 0:
                    continue
                hs = held(ent, pid, n, r["sha256"])
                holders[n] = hs
                if not hs:
                    lost.append(n)
            per.append({"trial": t["trial"], "straddling": t["straddling"], "acked": t["acked"],
                        "acked_after_kill": t["acked_after_kill"], "lost": len(lost), "lost_names": lost,
                        "target": t["target"], "kill_after_issue": t["kill_after_issue"],
                        "lost_straddling_kind": sum(1 for n in lost if t["objects"][n]["ack_after_kill"]
                                                    and not t["objects"][n]["in_killed_osd_log"]),
                        "holders_hist": hist([len(v) for v in holders.values()])})
        s = [x for x in per if x["straddling"]]
        ns = [x for x in per if not x["straddling"]]
        out["seqs"][seq] = {
            "trials": len(per), "straddling_trials": len(s), "non_straddling_trials": len(ns),
            "acked": sum(x["acked"] for x in per), "acked_after_kill": sum(x["acked_after_kill"] for x in per),
            "lost": sum(x["lost"] for x in per),
            "lost_in_straddling_trials": sum(x["lost"] for x in s),
            "lost_in_non_straddling_trials": sum(x["lost"] for x in ns),
            "trials_with_loss": sum(1 for x in per if x["lost"]),
            "holders_hist": hist([h for x in per for h, c in x["holders_hist"].items() for _ in range(c)]),
            "per_trial": per}
    sp = os.path.join(d, "special.jsonl")
    if os.path.exists(sp):
        sres = {}
        for r in (json.loads(l) for l in open(sp)):
            pool = pid1 if r["pool"] == POOL1 else pid
            k = sres.setdefault(r["kind"], {"runs": 0, "deletes": 0, "unretained": 0, "holders_hist": {}})
            k["runs"] += 1
            for n, o in r["objects"].items():
                if o["rc"] != 0:
                    continue
                k["deletes"] += 1
                hs = held(ent, pool, n, o["sha256"])
                if not hs:
                    k["unretained"] += 1
                k["holders_hist"][str(len(hs))] = k["holders_hist"].get(str(len(hs)), 0) + 1
        out["special"] = sres
    json.dump(out, open(os.path.join(d, "judge-%s.json" % a.tag), "w"), indent=1)
    brief = {s: {k: v for k, v in x.items() if k not in ("per_trial",)} for s, x in out["seqs"].items()}
    print(json.dumps({"policy": out["policy"], "stray": out["stray_retention"], "seqs": brief,
                      "special": out.get("special")}))


def hist(xs):
    h = {}
    for x in xs:
        h[str(x)] = h.get(str(x), 0) + 1
    return h


def cmd_wipe(a):
    """Permanent device loss of one retaining OSD during the window (EVAL_CRITERIA_P0 AB1 2).
    16 deletes in one PG; then the OSD to wipe: run k alternates the PG's primary and its
    acting rank 1 (for `primary` always the primary, for `replica` always rank 1: the single
    retainer). It is stopped, purged from the cluster, its devices wiped (lib-osd.sh
    wipe_dev), recovery runs; then every remaining OSD is scanned. The OSD is recreated
    afterwards (ab1-batch.sh), outside the measurement."""
    d = a.dir
    pol = config_of(d)["rv_retain_policy"]
    pid, pgn = pool_info(POOL)
    pgid = "%d.%x" % (pid, (5 * a.run + 1) % pgn)
    acting = [p["acting"] for p in cj("pg", "ls-by-pool", POOL)["pg_stats"] if p["pgid"] == pgid][0]
    victim = {"primary": acting[0], "replica": acting[1]}.get(pol, acting[a.run % 2])
    c, io = rados_io(POOL)
    rng = random.Random("ab1-wipe-%s-%d" % (pol, a.run))
    names = names_in(pid, pgn, pgid, "wipe-r%d" % a.run, NOBJ)
    objs = write_objects(io, names, rng)
    _, _, res = delete_burst(io, names, time.time() + 0.5)
    io.close()
    c.shutdown()
    h = osd_host(victim)
    devs = on(h, "readlink /var/lib/ceph/osd/ceph-%d/block; readlink /var/lib/ceph/osd/ceph-%d/block.db || true"
              % (victim, victim)).stdout.split()
    t0 = time.time()
    on(h, "systemctl stop rv-ceph@osd.%d" % victim)
    sh([CEPH, "osd", "purge", str(victim), "--yes-i-really-mean-it"])
    deploy_sh("for x in %s; do wipe_dev %s $x; done" % (" ".join(devs), h))
    on(h, "rm -rf /var/lib/ceph/osd/ceph-%d" % victim)
    clean = wait_clean()
    rec = {"run": a.run, "policy": pol, "pg": pgid, "acting": acting, "victim": victim, "host": h,
           "devices_wiped": devs, "objects": {n: dict(objs[n], **res[n]) for n in names},
           "clean_after_loss": clean, "recover_s": time.time() - t0}
    tag = "wipe%d" % a.run
    pools = [pid, pool_info(POOL1)[0]]
    osds = sorted(int(x) for x in cj("osd", "ls"))
    rec["scan"] = [scan_osd(d, o, tag, pools) for o in osds]
    ent = load_scan(d, tag)
    acked = [n for n in names if res[n]["rc"] == 0]
    rec["acked"] = len(acked)
    rec["lost"] = [n for n in acked if not held(ent, pid, n, objs[n]["sha256"])]
    rec["holders_hist"] = hist([len(held(ent, pid, n, objs[n]["sha256"])) for n in acked])
    with open(os.path.join(d, "wipe.jsonl"), "a") as f:
        f.write(json.dumps(rec) + "\n")
    print(json.dumps({k: rec[k] for k in ("run", "policy", "victim", "acked", "holders_hist")} |
                     {"lost": len(rec["lost"])}), flush=True)
    # outside the measurement: the OSD comes back, fresh, on the same devices
    nid = deploy_sh("create_osd %s %s %s" % (h, devs[0], devs[1] if len(devs) > 1 else "-")).stdout.strip()
    wait_clean()
    log(d, event="wipe_recreated", run=a.run, old=victim, new=nid)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="cmd", required=True)
    for name in ("setup", "calibrate", "trials", "special", "scan", "judge", "wipe", "fsck"):
        p = sp.add_parser(name)
        p.add_argument("--dir", required=True)
        if name == "calibrate":
            p.add_argument("--bursts", type=int, default=10)
        if name == "trials":
            p.add_argument("--seq", required=True, choices=["kill-replica", "kill-primary"])
            p.add_argument("--max", type=int, default=100)
            p.add_argument("--straddling", type=int, default=20)
        if name in ("scan", "judge", "fsck"):
            p.add_argument("--tag", default="final")
        if name == "scan":
            p.add_argument("--skip-osd", type=int, default=-1)
        if name == "wipe":
            p.add_argument("--run", type=int, required=True)
    a = ap.parse_args()
    if sh([CEPH, "fsid"]).stdout.strip() != state_get("fsid"):
        sys.exit("not the primary cluster")
    globals()["cmd_" + a.cmd](a)


if __name__ == "__main__":
    main()
