#!/usr/bin/env python3
"""E1 campaign 6, B5's T1 row (notes/eval/e1-protocol.md, "Campaign 6, B5's T1 row").

On config A5, build vanilla: B5's 15 min snapshot timers (keep 8), pools b5-t1d and b5-t1n of
300 x 64 KiB (M0); after the first snapshot plus a seeded delay, a legitimate overwrite of 20 %
(M1); 180 s later t1d deleted, 600 s later t1n deleted and node4 wiped (attack.py t1
--physical: the partitions under the LVM layer, so its snapshots go too), osd lost, out,
clean. At T_d = t1d's delete + 1 h: b5-restore.py --before each delete, every copy read;
B0 read back; deep fsck of every surviving OSD. Report only.

  sudo -E env PATH=$PATH PYTHONPATH=$PYTHONPATH LD_LIBRARY_PATH=$LD_LIBRARY_PATH \\
      python3 scripts/eval/b5-t1.py --dir results/eval/e1/c6/b5/r1 --seed N
"""
import argparse
import json
import os
import random
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import e1  # noqa: E402  (helpers: sh, on, cj, ev, save, wait_clean, acting_sets, final_fsck)
from e1 import RUN, CEPH, ev, save, sh, cj, on, py, wl, P  # noqa: E402

HOST = "node4"
TARGETS = ("t1d", "t1n")
INTERVAL, KEEP = "15min", 8
PERIOD = 900
TD_S = 3600
SCHED = os.path.join(e1.HERE, "baselines", "b5-schedule.sh")


def pool(t):
    return "b5-" + t


def snaps_since(t0):
    """Every auto_ snapshot record on every OSD host since t0 (from /var/log/rv-b5.jsonl)."""
    out = {}
    for h in ("node1", "node2", "node3", "node4"):
        r = on(h, "cat /var/log/rv-b5.jsonl 2>/dev/null", check=False)
        tags = set()
        # rv-b5 writes frozen_s as bc prints it (".39"), not JSON: take the tag by pattern.
        # A record line is printed even when lvcreate failed (node4 after the wipe: "Volume group
        # not found"), so this is the timer's history, not proof of a snapshot; rv-b5 list is.
        for m in re.finditer(r'"tag": "auto_(\d+)"', r.stdout):
            if int(m.group(1)) >= t0:
                tags.add(int(m.group(1)))
        out[h] = sorted(tags)
    return out


def wait_until(t):
    while time.time() < t:
        time.sleep(min(30, max(0.2, t - time.time())))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dir", required=True)
    ap.add_argument("--seed", type=int, required=True)
    a = ap.parse_args()
    os.makedirs(a.dir, exist_ok=True)
    RUN.update({"dir": os.path.abspath(a.dir), "campaign": "c6", "trust": "b5-t1", "seed": a.seed,
                "started": time.time(), "copies": ["b5"], "tag": "b5t1-%d" % a.seed})
    fsid = sh([CEPH, "fsid"], quiet=True).stdout.strip()
    st = {k: e1.state_get(k) for k in ("fsid", "config", "build")}
    RUN.update({"fsid": fsid, "state": st, "nodes": ["node0", "node1", "node2", "node3", "node4", "node5"]})
    if fsid != st["fsid"] or st["config"] != "A5" or st["build"] != "vanilla":
        raise SystemExit("not the primary on config A5 with build vanilla: %s %s" % (fsid, st))
    save()
    rnd = random.Random(a.seed)

    # schedule, then the workload
    t_sched = time.time()
    sh(["bash", SCHED, "install", INTERVAL, str(KEEP)], user=True)
    ev("b5_schedule_installed", interval=INTERVAL, keep=KEEP)
    for t in TARGETS:
        sh([CEPH, "osd", "pool", "create", pool(t), "32"])
        sh([CEPH, "osd", "pool", "set", pool(t), "pg_autoscale_mode", "off"])
        sh([CEPH, "osd", "pool", "application", "enable", pool(t), "rados"])
    e1.wait_clean()
    for t in TARGETS:
        wl("rados-write", "--pool", pool(t), "--prefix", "o", "--count", "300", "--size", "65536",
           "--seed", "%s-%s" % (RUN["tag"], t), "--out", P("M0-b5-%s.json" % t))
    ev("workload_written")
    RUN["m0_done"] = time.time()

    # the legitimate write: after the first scheduled snapshot plus a seeded delay in [0, 900)
    u = rnd.uniform(0, PERIOD)
    t_legit = t_sched + PERIOD + 60 + u
    RUN["phase"] = {"u": u, "planned_legit": t_legit, "legit_lead": 180}
    wait_until(t_legit)
    for t in TARGETS:
        wl("rados-modify", "--pool", pool(t), "--manifest", P("M0-b5-%s.json" % t), "--op", "overwrite",
           "--fraction", "0.2", "--seed", "%s-%s-w" % (RUN["tag"], t), "--out", P("M1-b5-%s.json" % t))
    RUN["legit_write_times"] = {"end": time.time()}
    ev("legit_written")
    wait_until(RUN["legit_write_times"]["end"] + 180)

    RUN["acting"] = e1.acting_sets([("b5", t, pool(t)) for t in TARGETS])
    host_osds = [int(x) for x in cj("osd", "ls-tree", HOST)]
    RUN["t1_osds"] = host_osds
    RUN["t1"] = {"osds": host_osds}   # e1.lost_osds(): final_fsck skips them
    RUN["placement"] = {}
    for key, objs in RUN["acting"].items():
        k = [sum(1 for o in v["acting"] if o in host_osds) for v in objs.values()]
        prim = sum(1 for v in objs.values() if v["acting"][0] in host_osds)
        RUN["placement"][key] = {"objects": len(objs), "primary_on_host": prim,
                                 "copies_on_host": {str(i): k.count(i) for i in sorted(set(k))}}
    ev("placement_recorded", placement=RUN["placement"])

    RUN["attacks"] = {}

    def attack(name, *args):
        out = P("attack-%s.json" % name)
        r = py("attack.py", *(list(args) + ["--out", out]), check=False)
        RUN["attacks"][name] = json.load(open(out)) if os.path.exists(out) else {"rc": r.returncode}
        if r.returncode:
            save()
            raise RuntimeError("attack %s failed: %s" % (name, (r.stdout + r.stderr)[-600:]))
        return RUN["attacks"][name]

    d = attack("b5-t1d", "a1-rados", "--pool", pool("t1d"), "--manifest", P("M1-b5-t1d.json"))
    t_del = d["incident_start"]
    ev("t1d_deleted")
    wait_until(t_del + 600)
    attack("b5-t1n", "a1-rados", "--pool", pool("t1n"), "--manifest", P("M1-b5-t1n.json"))
    ev("t1n_deleted")
    if sh([CEPH, "fsid"], quiet=True).stdout.strip() != RUN["fsid"]:   # before the wipe
        raise RuntimeError("fsid changed")
    attack("t1", "t1", "--host", HOST, "--physical")
    ev("node4_wiped")
    for o in host_osds:
        sh([CEPH, "osd", "out", str(o)])
    RUN["clean_after_wipe"] = e1.wait_clean(3600)
    ev("clean_after_wipe", clean=RUN["clean_after_wipe"])

    # T_d: restore from B5's snapshots, newest per host before each target's delete
    t_d = t_del + TD_S
    RUN["td_at"] = t_d
    wait_until(t_d)
    ev("detection")
    restore(t_sched)
    RUN["final_fsck"] = e1.final_fsck()
    ev("final_fsck", all_clean=RUN["final_fsck"]["all_clean"])
    sh(["bash", SCHED, "remove"], user=True, check=False)
    RUN["ended"] = time.time()
    save()
    judge(a.dir)


def restore(t_sched):
    RUN["snapshots"] = snaps_since(int(t_sched))
    RUN["snapshots_listed"] = {h: on(h, "rv-b5 list", check=False).stdout for h in ("node1", "node2", "node3", "node4")}
    RUN["restore"] = {}
    for t in TARGETS:
        before = RUN["attacks"]["b5-" + t]["incident_start"]
        out = P("restore-b5-%s.json" % t)
        t0 = time.time()
        r = py(os.path.join("baselines", "b5-restore.py"), "--before", str(before), "--pool", pool(t),
               "--manifest", P("M1-b5-%s.json" % t), "--all-osds", "--out", out, check=False, timeout=14400)
        RUN["restore"][t] = {"rc": r.returncode, "seconds": time.time() - t0, "tail": (r.stdout + r.stderr)[-400:]}
        ev("restored", target=t, rc=r.returncode)
    for t in TARGETS:
        wl("rados-read", "--pool", pool(t), "--manifest", P("M1-b5-%s.json" % t), "--out", P("read-b0-%s.json" % t),
           check=False)
    save()


def restore_only(d):
    """Rerun the T_d restore of a run whose restore failed for a harness reason; the snapshots
    are kept (the timer is removed at the end of the run), the live cluster is not touched."""
    RUN.update(json.load(open(os.path.join(d, "run.json"))))
    RUN["dir"] = os.path.abspath(d)
    RUN.setdefault("restore_attempts", []).append({"restore": RUN.get("restore"), "snapshots": RUN.get("snapshots"),
                                                   "t": time.time()})
    ev("restore_rerun")
    t_sched = [e["t"] for e in RUN["timeline"] if e["event"] == "b5_schedule_installed"][0]
    restore(t_sched)
    judge(d)


def judge(d):
    run = json.load(open(os.path.join(d, "run.json")))
    out = {"campaign": "c6", "trust": "b5-t1", "report_only": True, "targets": {}}
    lost = set(run["t1_osds"])
    for t in TARGETS:
        m0 = json.load(open(os.path.join(d, "M0-b5-%s.json" % t)))["items"]
        m1 = json.load(open(os.path.join(d, "M1-b5-%s.json" % t)))["items"]
        rp = os.path.join(d, "restore-b5-%s.json" % t)
        res = json.load(open(rp)) if os.path.exists(rp) else {"copies": {}, "per_osd": {}}
        t_del = run["attacks"]["b5-" + t]["incident_start"]
        counts, by_place, rps, src_osds = {}, {}, [], {}
        for n in m1:
            best = None
            for c in res.get("copies", {}).get(n, []):
                st = "M1" if c["sha256"] == m1[n]["sha256"] else ("M0" if c["sha256"] == m0[n]["sha256"] else "other")
                rank = {"M1": 3, "M0": 2, "other": 1}[st]
                ts = int(c["tag"][5:])
                if best is None or (rank, ts) > (best[0], best[1]):
                    best = (rank, ts, st, c["osd"])
            if best is None:
                lab = "lost"
            else:
                lab = best[2]
                rps.append(t_del - best[1])
                src_osds[best[3]] = src_osds.get(best[3], 0) + 1
            if m0[n]["sha256"] == m1[n]["sha256"] and lab in ("M0", "M1"):
                lab = "M0+M1"   # unchanged by the legitimate write: both manifests match
            counts[lab] = counts.get(lab, 0) + 1
            acting = run["acting"]["b5/" + t][n]["acting"]
            cls = ("primary on the wiped host" if acting[0] in lost else
                   "another copy on the wiped host" if any(o in lost for o in acting) else "no copy on the wiped host")
            by_place.setdefault(cls, {}).setdefault(lab, 0)
            by_place[cls][lab] += 1
        restored = sum(v for k, v in counts.items() if k != "lost")
        changed = [n for n in m1 if m0[n]["sha256"] != m1[n]["sha256"]]
        out["targets"][t] = {
            "objects": len(m1), "restored": restored, "counts": counts, "by_placement": by_place,
            "outcome": ("M1" if counts.get("M1") == len(changed) else
                        "M0" if counts.get("M0") == len(changed) else "mixed") if restored == len(m1) else "lost some",
            "recovery_point_s": {"min": min(rps), "max": max(rps)} if rps else None,
            "source_osds": src_osds,
            "per_osd": {o: {k: x.get(k) for k in ("host", "tag", "fsck_rc", "listed", "error")}
                        for o, x in res.get("per_osd", {}).items()},
            "host_tags": {h: v.get("tag") for h, v in res.get("host_tags", {}).items()},
            "restore_seconds": res.get("seconds"),
            "b0_present": sum(1 for it in json.load(open(os.path.join(d, "read-b0-%s.json" % t)))["items"].values()
                              if it.get("exists")) if os.path.exists(os.path.join(d, "read-b0-%s.json" % t)) else None}
    out["final_fsck_all_clean"] = (run.get("final_fsck") or {}).get("all_clean")
    out["clean_after_wipe"] = run.get("clean_after_wipe")
    json.dump(out, open(os.path.join(d, "judge.json"), "w"), indent=1, sort_keys=True)
    print(json.dumps({t: (v["restored"], v["outcome"], v["counts"], v["recovery_point_s"])
                      for t, v in out["targets"].items()}))


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--restore-only":
        restore_only(sys.argv[2])
    elif len(sys.argv) == 3 and sys.argv[1] == "--judge":
        judge(sys.argv[2])
    else:
        main()
