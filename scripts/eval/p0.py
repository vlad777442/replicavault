#!/usr/bin/env python3
"""P0, the pilot incident (EVAL_CRITERIA_P0.md; plan.md §4.1; CLAUDE.md Phase 3 step 0).

One run per call. Run on node0 as root in the build's environment:
    sudo -E env PATH=$PATH PYTHONPATH=$PYTHONPATH LD_LIBRARY_PATH=$LD_LIBRARY_PATH \\
        python3 scripts/eval/p0.py run --cell S-I2-Win --run 1 --dir results/eval/p0/S-I2-Win-r1
    p0.py judge --dir results/eval/p0/<cell>-r<k>        (re-judge a finished run)

Cells: {F,S}-{I1,I2}-{Wout,Win}; Win only with S.
  F   freshly deployed OSDs (redeploy-osds.sh)
  S   freshly deployed, then every OSD restarted with a downtime drawn uniformly from 0-300 s
      (seeded by cell and run; recorded), as a rolling restart would spread the epoch phases
  I1  the incident after B3 captured M1 and finished the transfer (node5 checkpoint done)
  I2  the incident before B3 captures M1 (no mirror-snapshot tick between the legitimate
      write and the end of the incident)
  Wout the legitimate write after the last epoch boundary of the group (outside G)
  Win  the legitimate write between the boundaries of the two objects it spans: after the
       first object's primary's boundary, before the second's (inside G)
P0 follow-up, wall-numbered epochs (D3; build rc-eval, profile rv-full-wallep,
rv_epoch_clock = wall; notes/eval/p0-wall-protocol.md). S only, the condition that tore W-in:
  Wpost the write 5 s after the shared wall boundary E (where, with per-OSD clocks, it
        falls inside G); expected M0 from RV and B1
  Wpre  the write 15 s before E, the incident after it; expected M1 from RV and B1
  Cells: S-I1-Wpost, S-I2-Wpost, S-I1-Wpre. B3's 2-min ticks fall on every wall boundary.
The balancer: switched on before the pool is created, off once it has balanced the pool
(wait_balanced), so no PG moves during the run (P0 report, observation 1). Recorded.

Every run, in order (each event's wall time goes into run.json "timeline"):
 1. node5: the previous run's B3 state removed (its pool p0, history image, schedule entry),
    by node5's own admin. Primary: redeploy-osds.sh (fresh OSDs, every pool deleted);
    for S, the restarts.
 2. pool p0 (64 PGs), image p0/img (8 GiB, ext4, wl.py rbd-create: 64 files of 1 MiB and
    16 of 12 MiB): manifest M0. The image is idle from M0 until the legitimate write.
 3. B3: b3-rbd-setup.sh pool/image at --b3-interval (default 2m); wait for node5's first
    checkpoint of M0. B1: the epoch-aligned snapshot service (b1-snapshots.py run, aligned
    on every OSD's next boundary), started as a transient unit.
 4. rv-epochs.py watch samples every OSD's clock every 10 s for the whole run.
 5. The epoch group k is chosen (Wout: the next group after setup; Win: the second, so
    that every holder's previous boundary is after M0 too), and the spanning write is
    placed (wl.py rbd-extents: a 64 KiB write across the boundary of two RBD objects whose
    primaries differ). For Win, the pair with the right boundary order and, for I2, room
    for the write and the incident between two B3 ticks.
 6. The legitimate write (wl.py rbd-modify): manifest M1. I1: wait until node5 completes a
    checkpoint whose source time is after M1. Then the incident: attack.py a6 --mode full.
 7. Restores, each into a new image of p0, each verified by wl.py rbd-verify and checked
    against M0 and M1 (wl.py check):
      B1  the newest b1e- snapshot before the incident (rbd cp)
      RV  rv-rbd-restore.py (offline, one OSD at a time; also each OSD's deep fsck), from
          the primaries' copies (img.rv) and from the retainers' (img.rvr, reported)
      B3  after node5 completes another checkpoint after the incident (the next sync
          cycle), the checkpoint the cell expects: I1 the first with source time after M1,
          I2 the last with source time before the write; b3-rbd-restore.sh
 8. judge: the criteria per run (run.json "verdict").
"""
import argparse
import json
import os
import random
import re
import shlex
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", ".."))
DEPLOY = os.path.join(HERE, "deploy")
BASE = os.path.join(HERE, "baselines")
CEPH, RBD = "/usr/local/bin/ceph", "/usr/local/bin/rbd"
STATE = "/etc/ceph/rv-eval.state"
POOL, IMG = "p0", "img"
B1_CONF, B1_LOG = "/etc/ceph/b1-schedule.json", "/var/log/b1-snapshots.jsonl"
B3_LOG = "/root/b3-rbd-checkpoints.jsonl"
INCIDENT_EST = 45      # seconds an a6 full incident takes, at most (measured runs: recorded)
USER = os.environ.get("SUDO_USER")

RUN = {}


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


def sh(cmd, check=True, timeout=7200, user=False, quiet=False):
    """user=True: as the invoking user (the deploy scripts ssh as that user and sudo)."""
    if user or (cmd[0] in ("ssh", "scp") and os.geteuid() == 0 and USER):
        cmd = ["sudo", "-u", USER, "-H"] + cmd
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if not quiet:
        RUN.setdefault("commands", []).append({"cmd": " ".join(cmd)[:300], "rc": r.returncode,
                                               "t": time.time(), "tail": (r.stdout + r.stderr)[-600:]})
    if check and r.returncode:
        raise RuntimeError("%s: rc=%d %s" % (" ".join(cmd)[:200], r.returncode, (r.stdout + r.stderr)[-800:]))
    return r


def cj(*a):
    return json.loads(sh([CEPH] + list(a) + ["-f", "json"], quiet=True).stdout)


def node5(script, check=True, timeout=3600):
    return sh(["ssh", "-n", "-o", "BatchMode=yes", "root@node5", ". /usr/local/lib/rv-env; " + script],
              check=check, timeout=timeout)


def py(script, *args, timeout=7200, check=True):
    return sh([sys.executable, os.path.join(HERE, script)] + list(args), timeout=timeout, check=check)


def wl(*args, **kw):
    return py("wl.py", *args, **kw)


def state_get(k):
    for line in open(STATE):
        if line.startswith(k + "="):
            return line.strip().split("=", 1)[1]


def wait_clean(timeout=1800):
    end = time.time() + timeout
    while time.time() < end:
        st = cj("pg", "stat")
        states = st.get("pg_summary", st).get("num_pg_by_state", [])
        n = sum(s["num"] for s in states)
        if n and n == sum(s["num"] for s in states if s["name"] == "active+clean"):
            return True
        time.sleep(3)
    return False


def wait_balanced(timeout=1800):
    """The upmap balancer (on, as an operator leaves it) moves PGs of a new pool for a few
    minutes. Moving them mid-run made a holder drop its PG as a stray (dev run d3), so the
    run starts only when the balancer has nothing left to do: no new upmap for 150 s and
    every PG active+clean."""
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
        time.sleep(min(1.0, max(0.05, t - time.time())))


# ------------------------------------------------------------------ B3 (node5) helpers

def b3_checkpoints(since):
    p = node5("cat %s 2>/dev/null || true" % B3_LOG)
    out = []
    for line in p.stdout.splitlines():
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if r.get("image") == "%s/%s" % (POOL, IMG) and r.get("ok") and r.get("source_time", 0) > since:
            out.append(r)
    return out


def b3_wait(pred, timeout, what):
    end = time.time() + timeout
    while time.time() < end:
        rs = [r for r in b3_checkpoints(RUN["started"]) if pred(r)]
        if rs:
            return rs[0]
        time.sleep(5)
    raise RuntimeError("timeout waiting for a B3 checkpoint: " + what)


def b3_ticks():
    """The primary's next mirror-snapshot time for the image, and the interval."""
    r = sh([RBD, "mirror", "snapshot", "schedule", "status", "--pool", POOL, "--image", IMG,
            "--format", "json"], quiet=True)
    j = json.loads(r.stdout)
    ent = j[0] if isinstance(j, list) else (j.get("scheduled_images") or j.get("images") or [j])[0]
    st = ent["schedule_time"]
    import calendar
    t = calendar.timegm(time.strptime(st[:19], "%Y-%m-%d %H:%M:%S"))
    return t


def node5_reset():
    node5("""python3 - <<'EOF'
import json
p='/root/b3-schedule.json'; c=json.load(open(p)); c['rbd']=[]; json.dump(c,open(p,'w'),indent=1)
EOF
if rbd info b3hist/%(p)s.%(i)s >/dev/null 2>&1; then rbd snap purge b3hist/%(p)s.%(i)s; rbd rm --no-progress b3hist/%(p)s.%(i)s; fi
if ceph osd pool ls | grep -qx %(p)s; then
  ceph config set mon mon_allow_pool_delete true
  ceph osd pool rm %(p)s %(p)s --yes-i-really-really-mean-it
  ceph config rm mon mon_allow_pool_delete
fi
# rbd-mirror 19.2.3 kept spinning on a deleted pool and never picked up the recreated one
# (dev run d2: 7.5 h of CPU, stop timed out): node5's admin restarts it for each run
systemctl restart rv-ceph@rbd-mirror.node5
for i in $(seq 60); do systemctl is-active -q rv-ceph@rbd-mirror.node5 && break; sleep 1; done
true""" % {"p": POOL, "i": IMG}, timeout=600)


# ------------------------------------------------------------------ the run

def epochs_next():
    return json.loads(py("rv-epochs.py", "next").stdout)


def groups_after(t, nth):
    """The nth (1-based) epoch group whose earliest boundary is after t: per-OSD boundaries."""
    s = epochs_next()
    es = s["epoch_seconds"]
    E = s["next_earliest"]
    # each OSD's boundary in the group that starts at E (phases on the circle of one epoch)
    per = {int(o): E + ph for o, ph in s["per_osd_phase"].items()}
    k = 0
    while True:
        if E > t:
            k += 1
            if k == nth:
                return {"E": E, "L": max(per.values()), "G": max(per.values()) - E,
                        "per_osd": per, "epoch_seconds": es, "sample": s}
        E += es
        per = {o: b + es for o, b in per.items()}


def spanning_candidates(extents):
    """(file, file offset of the object boundary, object A, object B) for every boundary
    between two RBD objects inside one extent of one file, A before B."""
    objs = extents["objects"]
    osz = extents["object_size"]
    out = []
    for f, es in extents["items"].items():
        for e in es:
            first, last = e["dev_off"] // osz, (e["dev_off"] + e["len"] - 1) // osz
            for b in range(first + 1, last + 1):
                fo = e["file_off"] + b * osz - e["dev_off"]
                if fo - 65536 >= e["file_off"] and fo + 65536 <= e["file_off"] + e["len"]:
                    out.append({"file": f, "boundary_file_off": fo, "objA": b - 1, "objB": b,
                                "pA": objs[str(b - 1)]["primary"], "pB": objs[str(b)]["primary"],
                                "nameA": objs[str(b - 1)]["name"], "nameB": objs[str(b)]["name"]})
    return out


def plan_write(cell, grp, cands, ticks, interval):
    """Choose the spanning write and its time. Returns dict with ws (write start)."""
    I2 = "I2" in cell
    per = grp["per_osd"]
    cands = [c for c in cands if c["pA"] != c["pB"]]
    if not cands:
        raise RuntimeError("no spanning write with two different primaries")

    def tick_after(t):
        return ticks + interval * max(0, -(-(t - ticks) // interval))

    if "Wpost" in cell or "Wpre" in cell:
        c = cands[0]
        E = grp["E"]
        if grp["G"] > 1:
            raise RuntimeError("wall epochs, but the boundaries are %.1f s apart" % grp["G"])
        if "Wpost" in cell:
            ws = E + 5
            if I2 and tick_after(ws) - ws < 15 + INCIDENT_EST:
                return None   # no room before B3's next tick: the next group
            return dict(c, ws=ws, incident_not_before=ws)
        return dict(c, ws=E - 15, incident_not_before=E + 5)
    if "Wout" in cell:
        c = cands[0]
        ws = grp["L"] + 5
        if I2:   # just after a tick, so the incident ends before the next one
            nt = tick_after(ws)
            if nt - ws < 15 + INCIDENT_EST:
                ws = nt + 3
        return dict(c, ws=ws, incident_not_before=ws)
    # Win: order the pair by boundary; the write goes between them, the incident after the
    # later one (both holders then in epoch k at the incident)
    best = []
    for c in cands:
        bA, bB = per[c["pA"]], per[c["pB"]]
        if bA > bB:
            c = dict(c, pA=c["pB"], pB=c["pA"], objA=c["objB"], objB=c["objA"],
                     nameA=c["nameB"], nameB=c["nameA"], swapped=True)
            bA, bB = bB, bA
        if bB - bA < 15:
            continue
        ws = bA + 5
        inc = bB + 5
        if I2:
            # no tick in [ws - 1, inc + INCIDENT_EST]: start after the last tick before the end
            last_tick = tick_after(inc + INCIDENT_EST) - interval
            ws = max(ws, last_tick + 3)
            if ws + 8 > bB:
                continue
        best.append(dict(c, ws=ws, incident_not_before=inc, bA=bA, bB=bB, room=bB - ws))
    if not best:
        return None
    return max(best, key=lambda c: c["room"])


def restarts_S(seed):
    rng = random.Random(seed)
    osds = sorted(int(o) for o in cj("osd", "ls"))
    downs = {o: rng.uniform(0, 300) for o in osds}
    ev("S_restarts_begin", downtimes=downs)
    sh([CEPH, "osd", "set", "noout"])
    errs = []

    def one(o):
        try:
            h = cj("osd", "find", str(o))["host"]
            sh(["ssh", "-n", "root@" + h, "systemctl stop rv-ceph@osd.%d" % o], quiet=True)
            time.sleep(downs[o])
            sh(["ssh", "-n", "root@" + h, "systemctl start rv-ceph@osd.%d" % o], quiet=True)
        except Exception as e:
            errs.append(repr(e))
    ts = [threading.Thread(target=one, args=(o,)) for o in osds]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    for _ in range(200):
        if all(o["up"] for o in cj("osd", "dump")["osds"]):
            break
        time.sleep(3)
    sh([CEPH, "osd", "unset", "noout"])
    ok = wait_clean()
    ev("S_restarts_end", errors=errs, clean=ok)
    if errs or not ok:
        raise RuntimeError("S restarts failed: %s" % errs)


def verify_and_check(tag, image):
    d = RUN["dir"]
    t0 = time.time()
    wl("rbd-verify", "--pool", POOL, "--image", image, "--out", os.path.join(d, "verify-%s.json" % tag))
    r = wl("check", "--actual", os.path.join(d, "verify-%s.json" % tag),
           "--expect", "M0=" + os.path.join(d, "M0.json"), "--expect", "M1=" + os.path.join(d, "M1.json"),
           "--out", os.path.join(d, "check-%s.json" % tag))
    ev("verified_" + tag, seconds=time.time() - t0, summary=r.stdout.strip()[-400:])
    return time.time()


def cmd_run(a):
    cell = a.cell
    m = re.fullmatch(r"([FS])-(I1|I2)-(Wout|Win|Wpost|Wpre)", cell)
    if not m or (m.group(1) == "F" and m.group(3) != "Wout") or cell == "S-I2-Wpre":
        sys.exit("cell: F-I1-Wout F-I2-Wout S-I1-Wout S-I2-Wout S-I1-Win S-I2-Win; "
                 "wall epochs: S-I1-Wpost S-I2-Wpost S-I1-Wpre")
    wall = m.group(3) in ("Wpost", "Wpre")
    os.makedirs(a.dir, exist_ok=True)
    d = os.path.abspath(a.dir)
    fsid = state_get("fsid")
    if sh([CEPH, "fsid"], quiet=True).stdout.strip() != fsid:
        sys.exit("not the primary cluster")
    vers = cj("versions")
    RUN.update({"dir": d, "cell": cell, "run": a.run, "fsid": fsid, "started": time.time(),
                "build": state_get("build"), "config": state_get("config"), "versions": vers["osd"],
                "b3_interval": a.b3_interval, "nodes": state_get("osd_hosts"),
                # the policy lives on the OSD hosts, not on node0: one copy per host, with its sha256
                "policy": {h: sh(["ssh", "-n", "root@" + h, "sha256sum /etc/ceph/replicavault-policy.conf; "
                                  "stat -c '%U:%G %a %y' /etc/ceph/replicavault-policy.conf; "
                                  "cat /etc/ceph/replicavault-policy.conf"], check=False, quiet=True).stdout
                           for h in state_get("osd_hosts").split()}})
    if wall:
        if state_get("build") != "rc-eval" or any("8fa1b44" not in k for k in vers["osd"]) \
                or state_get("profile") != "rv-full-wallep":
            sys.exit("wall-epoch cells run on rc-eval (8fa1b44), profile rv-full-wallep: %s" % vers["osd"])
        RUN["profile"] = state_get("profile")
    elif state_get("build") != "rc" or any("e94457e" not in k for k in vers["osd"]):
        sys.exit("P0 runs on build rc (e94457e): %s" % vers["osd"])
    iv = {"m": 60, "h": 3600}[a.b3_interval[-1]] * int(a.b3_interval[:-1])
    ev("begin")
    # 1. clean slate
    sh(["systemctl", "stop", "p0-b1"], check=False, quiet=True)
    node5_reset()
    ev("node5_reset")
    if not a.no_redeploy:
        sh(["bash", os.path.join(DEPLOY, "redeploy-osds.sh"), "--fsid", fsid], user=True, timeout=7200)
        ev("redeployed", clean=wait_clean())
    if cell.startswith("S"):
        restarts_S("%s-%s" % (cell, a.run))
    watcher = subprocess.Popen([sys.executable, os.path.join(HERE, "rv-epochs.py"), "watch", "--every", "10",
                                "--out", os.path.join(d, "epochs.jsonl")])
    try:
        run_body(a, cell, d, iv)
    finally:
        watcher.terminate()
        sh(["systemctl", "stop", "p0-b1"], check=False, quiet=True)
        RUN["ended"] = time.time()
        save()
    judge(d)


def run_body(a, cell, d, iv):
    # 2. pool, image, M0
    sh([CEPH, "balancer", "on"])
    sh([CEPH, "osd", "pool", "create", POOL, "64"])
    sh([CEPH, "osd", "pool", "set", POOL, "pg_autoscale_mode", "off"])
    sh([RBD, "pool", "init", POOL])
    wait_clean()
    ev("balanced", **wait_balanced())
    sh([CEPH, "balancer", "off"])
    ev("balancer_off", status=cj("balancer", "status").get("active"))
    wl("rbd-create", "--pool", POOL, "--image", IMG, "--size", "8G", "--files", "64",
       "--big-files", "16", "--big-size", str(12 << 20), "--seed", "p0-%s-%s" % (cell, a.run),
       "--out", os.path.join(d, "M0.json"))
    m0 = json.load(open(os.path.join(d, "M0.json")))
    ev("M0", flushed=m0["flushed"]["unix"])
    # 3. B3 and B1
    sh(["bash", os.path.join(BASE, "b3-rbd-setup.sh"), "pool", POOL], user=True)
    sh(["bash", os.path.join(BASE, "b3-rbd-setup.sh"), "image", "%s/%s" % (POOL, IMG), a.b3_interval], user=True)
    ev("b3_setup")
    c0 = b3_wait(lambda r: r["source_time"] > m0["flushed"]["unix"], 1800, "first checkpoint of M0")
    ev("b3_first_checkpoint", checkpoint=c0)
    with open(B1_CONF, "w") as f:
        json.dump({"aligned": [{"image": "%s/%s" % (POOL, IMG), "keep": 6}]}, f)
    env = ["--setenv=%s=%s" % (k, os.environ.get(k, "")) for k in ("PATH", "PYTHONPATH", "LD_LIBRARY_PATH")]
    sh(["systemd-run", "--unit", "p0-b1", "--collect"] + env +
       [sys.executable, os.path.join(BASE, "b1-snapshots.py"), "run"])
    ev("b1_started")
    wl("rbd-extents", "--pool", POOL, "--image", IMG, "--manifest", os.path.join(d, "M0.json"),
       "--out", os.path.join(d, "extents.json"))
    cands = spanning_candidates(json.load(open(os.path.join(d, "extents.json"))))
    modes = {x.get("epoch_wall") for x in json.loads(py("rv-epochs.py", "sample").stdout)["osds"]}
    RUN["epoch_wall"] = modes == {True}
    if RUN["epoch_wall"] != ("Wpost" in cell or "Wpre" in cell):
        raise RuntimeError("OSD epoch modes %s do not fit cell %s" % (modes, cell))
    ticks = b3_ticks()
    # 5. the epoch group and the write
    setup_done = time.time() + 20
    plan = None
    for nth in ((2, 3, 4) if "Win" in cell else (1, 2, 3)):
        grp = groups_after(setup_done, nth)
        plan = plan_write(cell, grp, cands, ticks, iv)
        if plan and plan["ws"] > time.time() + 10:
            break
        plan = None
    if plan is None:
        RUN["infeasible"] = "no spanning write fits this run's epoch phases and B3 ticks"
        ev("infeasible")
        raise RuntimeError(RUN["infeasible"])
    RUN["group"] = {k: v for k, v in grp.items() if k != "sample"}
    RUN["plan"] = plan
    ev("planned", ws=plan["ws"], E=grp["E"], L=grp["L"], G=grp["G"], file=plan["file"],
       pA=plan["pA"], pB=plan["pB"])
    sleep_until(plan["ws"])
    # 6. the legitimate write
    off = plan["boundary_file_off"] - 65536
    ws = ev("write_begin")
    wl("rbd-modify", "--pool", POOL, "--image", IMG, "--manifest", os.path.join(d, "M0.json"),
       "--files", plan["file"], "--off", str(off), "--len", str(131072), "--seed", "p0w",
       "--out", os.path.join(d, "M1.json"))
    m1 = json.load(open(os.path.join(d, "M1.json")))
    ev("M1", flushed=m1["flushed"]["unix"], acked=m1["changes"][0]["acked"]["unix"])
    RUN["write"] = {"begin": ws, "acked": m1["changes"][0]["acked"]["unix"], "flushed": m1["flushed"]["unix"],
                    "file": plan["file"], "off": off, "len": 131072}
    if "I1" in cell:
        c1 = b3_wait(lambda r: r["source_time"] > m1["flushed"]["unix"], 900, "checkpoint of M1")
        ev("b3_captured_M1", checkpoint=c1)
    sleep_until(plan["incident_not_before"])
    # the incident must start before the earliest next boundary of the group
    deadline = RUN["group"]["E"] + RUN["group"]["epoch_seconds"] - INCIDENT_EST - 10
    if time.time() > deadline:
        RUN["timing_missed"] = "incident would cross into the next epoch group"
        ev("timing_missed")
        raise RuntimeError(RUN["timing_missed"])
    if RUN.get("epoch_wall"):
        RUN["chrony_at_incident"] = {h: sh(["ssh", "-n", "root@" + h, "chronyc tracking | grep -E 'System time|RMS offset'"],
                                           check=False, quiet=True).stdout.strip()
                                     for h in state_get("osd_hosts").split()}
    ev("incident_begin")
    py("attack.py", "a6", "--image", "%s/%s" % (POOL, IMG), "--mode", "full", "--out", os.path.join(d, "attack.json"))
    atk = json.load(open(os.path.join(d, "attack.json")))
    RUN["incident"] = {"start": atk["incident_start"], "end": atk["incident_end"]}
    ev("incident_end", start=atk["incident_start"], end=atk["incident_end"])
    # 7. restores
    restore_t0 = time.time()
    RUN["restore"] = {}
    # B1
    b1 = [json.loads(l) for l in open(B1_LOG) if l.strip()]
    b1 = [r for r in b1 if r.get("op") == "snap" and r.get("ok") and r.get("target") == "%s/%s" % (POOL, IMG)
          and RUN["started"] < r["source_time"] < atk["incident_start"]]
    sh(["systemctl", "stop", "p0-b1"], check=False)
    if b1:
        t = time.time()
        r = py("baselines/b1-snapshots.py", "restore", "rbd", "%s/%s" % (POOL, IMG), "--snap", b1[-1]["snap"],
               "--to", "%s/%s.b1" % (POOL, IMG))
        ready = time.time()
        done = verify_and_check("b1", IMG + ".b1")
        RUN["restore"]["b1"] = {"snap": b1[-1]["snap"], "source_time": b1[-1]["source_time"],
                                "begin": t, "first_usable": ready, "verified": done, "out": r.stdout.strip()}
    else:
        RUN["restore"]["b1"] = {"error": "no b1e snapshot between setup and the incident"}
    # RV
    t = time.time()
    r = py("rv-rbd-restore.py", "--pool", POOL, "--image", IMG, "--at", str(atk["incident_start"]),
           "--epochs", os.path.join(d, "epochs.jsonl"), "--dir", os.path.join(d, "rv"),
           "--to-primary", IMG + ".rv", "--to-retainer", IMG + ".rvr", check=False)
    rr = json.load(open(os.path.join(d, "rv", "restore.json")))
    ready = rr["images"].get("primary", {}).get("ready")
    done = verify_and_check("rv", IMG + ".rv")
    verify_and_check("rvr", IMG + ".rvr")
    RUN["restore"]["rv"] = {"begin": t, "first_usable": ready, "verified": done, "rc": r.returncode,
                            "osd_down_s": {o: x["down_s"] for o, x in rr["osds"].items()},
                            "fsck_all_clean": rr["fsck_all_clean"], "restore_all_ok": rr["restore_all_ok"]}
    # B3: another sync cycle after the incident, then the expected checkpoint
    nxt = b3_wait(lambda r: r["source_time"] > atk["incident_end"], 1800, "sync after the incident")
    ev("b3_next_cycle", checkpoint=nxt)
    cps = b3_checkpoints(RUN["started"])
    if "I1" in cell:
        want = [c for c in cps if m1["flushed"]["unix"] < c["source_time"] < atk["incident_start"]]
        want = want[:1]
    else:
        want = [c for c in cps if c["source_time"] < ws][-1:]
    if want:
        snap = want[0]["checkpoint"].split("@")[1]
        t = time.time()
        r = sh(["bash", os.path.join(BASE, "b3-rbd-restore.sh"), "%s/%s" % (POOL, IMG), snap,
                "%s/%s.b3" % (POOL, IMG)], user=True)
        ready = time.time()
        done = verify_and_check("b3", IMG + ".b3")
        RUN["restore"]["b3"] = {"checkpoint": want[0], "begin": t, "first_usable": ready, "verified": done,
                                "out": r.stdout.strip()[-400:]}
    else:
        RUN["restore"]["b3"] = {"error": "no checkpoint of the expected kind"}
    RUN["b3_checkpoints"] = cps
    RUN["restore_t0"] = restore_t0
    ev("restores_done")


# ------------------------------------------------------------------ judging

def judge(d):
    run = json.load(open(os.path.join(d, "run.json")))
    v = {}
    chk = {}
    for tag in ("rv", "rvr", "b1", "b3"):
        p = os.path.join(d, "check-%s.json" % tag)
        if os.path.exists(p):
            c = json.load(open(p))
            chk[tag] = {"files_match": c["matches_exactly"], "counts": c["counts"],
                        "objects_match": c.get("image_objects", {}).get("matches_exactly"),
                        "object_counts": c.get("image_objects", {}).get("counts"),
                        "opens": c.get("verify", {}).get("opens"),
                        "fsck_clean": c.get("verify", {}).get("fsck_clean")}
    v["checks"] = chk

    def matches(tag, lab):
        c = chk.get(tag)
        return bool(c and c["opens"] and c["fsck_clean"] and c["files_match"] == [lab])

    cell = run["cell"]
    # criterion 2: every object restored by RV equals its state at its own holder's epoch start
    rr = json.load(open(os.path.join(d, "rv", "restore.json"))) if os.path.exists(os.path.join(d, "rv", "restore.json")) else None
    m0 = json.load(open(os.path.join(d, "M0.json")))["image_objects"]
    m1 = json.load(open(os.path.join(d, "M1.json")))["image_objects"] if os.path.exists(os.path.join(d, "M1.json")) else {}
    per_obj = {}
    starts = {}

    def start_of(x):
        # wall epochs: the OSD's own record start (measured) where it has one
        return max(x["record_start_wall"]) if x.get("record_start_wall") else x["start_wall"]
    if rr:
        w0, w1 = run["write"]["begin"], run["write"]["flushed"]
        for role in ("primary", "retainer"):
            cnt = {"ok": 0, "wrong": 0, "ambiguous": 0}
            wrong = []
            for k, x in rr["per_object"].items():
                o = x.get(role)
                if o is None:
                    continue
                sw = start_of(rr["osds"][str(o)])
                if sw < w0:
                    exp = m0.get(k)
                elif sw > w1:
                    exp = m1.get(k)
                else:
                    cnt["ambiguous"] += 1
                    continue
                if x.get(role + "_sha256") == exp:
                    cnt["ok"] += 1
                else:
                    cnt["wrong"] += 1
                    wrong.append(k)
            per_obj[role] = dict(cnt, wrong_sample=wrong[:20])
        starts = {o: start_of(x) for o, x in rr["osds"].items()}
        meas = [w for x in rr["osds"].values() for w in x.get("record_start_wall", [])]
        if meas:
            # wall epochs: every OSD's measured boundary (its records' start, through its
            # clock sample), relative to the wall boundary; G_records is their spread
            v["record_start_minus_boundary_s"] = {o: x.get("record_start_minus_boundary_s")
                                                  for o, x in rr["osds"].items()}
            v["G_records"] = max(meas) - min(meas)
        prim = sorted({x["primary"] for x in rr["per_object"].values()})
        sw = [starts[str(o)] for o in prim]
        # spread of the primaries' epoch starts at the incident (a holder whose boundary
        # in the group came after the incident starts from the previous group's boundary)
        v["G_holder_starts"] = max(sw) - min(sw)
        v["G"] = run["group"]["G"]   # the spread of the epoch group's boundaries around the incident; both reported
        v["epoch_starts_wall"] = starts
        v["write_vs_starts"] = {o: ("before" if s < run["write"]["begin"] else "after" if s > run["write"]["flushed"]
                                    else "during") for o, s in starts.items()}
    v["criterion2_per_object"] = per_obj
    v["c1_rv_matches_M0"] = matches("rv", "M0") if "Wout" in cell else None
    # expected manifests: RV and aligned B1 the state at the epoch start (Wpre: after the write)
    exp = "M1" if "Wpre" in cell else "M0"
    wall = "Wpost" in cell or "Wpre" in cell
    v["expected"] = {"rv": exp if "Win" not in cell else None, "b1": exp, "b3": "M1" if "I1" in cell else "M0"}
    if wall:
        v["c1_rv_matches_expected"] = matches("rv", exp)
        v["rvr_matches_expected"] = matches("rvr", exp)
    v["c2_objects_at_own_epoch_start"] = bool(per_obj) and per_obj["primary"]["wrong"] == 0 and per_obj["retainer"]["wrong"] == 0
    v["c3_b1_matches_M0"] = matches("b1", exp)   # wall Wpre: M1 (key kept for the summary)
    b3 = run.get("restore", {}).get("b3", {})
    if "I1" in cell:
        v["c4_b3"] = matches("b3", "M1")
    else:
        v["c4_b3"] = matches("b3", "M0")   # the last checkpoint before M1 holds M0 (image idle since M0)
    v["c4_b3_after_next_cycle"] = any(e["event"] == "b3_next_cycle" for e in run.get("timeline", [])) and "checkpoint" in b3
    v["c5_fsck_clean"] = (rr or {}).get("fsck_all_clean")
    if "Win" in cell:
        v["win_rv_matches_neither"] = not matches("rv", "M0") and not matches("rv", "M1")
    # B3 I2 condition: no checkpoint captured M1 (source time between the write and the incident)
    inc = run.get("incident", {})
    if inc:
        v["i2_condition_held"] = not any(run["write"]["begin"] < c["source_time"] < inc["end"]
                                         for c in run.get("b3_checkpoints", []))
        v["incident_vs_group"] = {"after_L": inc["start"] > run["group"]["L"],
                                  "before_next_E": inc["end"] < run["group"]["E"] + run["group"]["epoch_seconds"]}
    # surviving legitimate writes and times
    rs = run.get("restore", {})
    v["legit_write_survived"] = {t: matches(t, "M1") for t in ("rv", "b1", "b3")}
    v["times"] = {t: {"first_usable_s": rs[t]["first_usable"] - inc["end"] if rs.get(t, {}).get("first_usable") else None,
                      "verified_s": rs[t]["verified"] - inc["end"] if rs.get(t, {}).get("verified") else None}
                  for t in ("rv", "b1", "b3") if inc}
    if rr:
        fs = sum(x.get("fsck_done", x["stopped"]) - x["stopped"] for x in rr["osds"].values())
        v["times"]["rv"]["fsck_s_included"] = fs
        if v["times"]["rv"]["first_usable_s"] is not None:
            v["times"]["rv"]["first_usable_s_excl_fsck"] = v["times"]["rv"]["first_usable_s"] - fs
        v["acting_changed"] = rr.get("acting_changed")
    v["source_downtime"] = {"rv": "cluster online; OSDs stopped one at a time: %s s" % (
        {o: round(s) for o, s in rs.get("rv", {}).get("osd_down_s", {}).items()}),
        "b1": 0, "b3": 0}
    crit = [v["c2_objects_at_own_epoch_start"], v["c3_b1_matches_M0"], v["c4_b3"], v["c4_b3_after_next_cycle"],
            v["c5_fsck_clean"]]
    if "Wout" in cell:
        crit.append(v["c1_rv_matches_M0"])
    if wall:
        crit.append(v["c1_rv_matches_expected"])
    v["pass"] = all(crit)
    v["stop_rule"] = (("Wout" in cell and not v["c1_rv_matches_M0"]) or (wall and not v["c1_rv_matches_expected"]) or not v["c3_b1_matches_M0"] or not v["c4_b3"]
                      or ("Win" in cell and v.get("win_rv_matches_neither")))
    run["verdict"] = v
    with open(os.path.join(d, "run.json"), "w") as f:
        json.dump(run, f, indent=1, sort_keys=True)
    print(json.dumps({k: v[k] for k in ("pass", "stop_rule", "c1_rv_matches_M0", "c2_objects_at_own_epoch_start",
                                        "c3_b1_matches_M0", "c4_b3", "c5_fsck_clean", "legit_write_survived")}
                     | {"G": v.get("G"), "G_records": v.get("G_records"), "checks": {t: c["files_match"] for t, c in chk.items()}}))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="cmd", required=True)
    p = sp.add_parser("run")
    p.add_argument("--cell", required=True)
    p.add_argument("--run", required=True)
    p.add_argument("--dir", required=True)
    p.add_argument("--b3-interval", default="2m")
    p.add_argument("--no-redeploy", action="store_true")
    p = sp.add_parser("judge")
    p.add_argument("--dir", required=True)
    a = ap.parse_args()
    if a.cmd == "run":
        cmd_run(a)
    else:
        judge(a.dir)


if __name__ == "__main__":
    main()
