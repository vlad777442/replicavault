#!/usr/bin/env python3
"""B1: scheduled in-cluster snapshots, as an operator runs them (same authority as the attacker).

Ceph 19.2.3 schedules only mirror snapshots and trash purges for RBD (rbd_support), and has no
scheduler for pool snapshots, so an operator uses a timer: this service, on node0 with the
primary's admin keyring (b1-snapshots.service). CephFS uses the mgr's snap_schedule module
instead (b1-cephfs.sh).

Config /etc/ceph/b1-schedule.json:
  {"rbd":  [{"image": "p0/img", "interval": 900, "keep": 4}],
   "pool": [{"pool": "wlr", "interval": 900, "keep": 4}],
   "aligned": [{"image": "p0/img", "keep": 4, "osds": "0,1,2"}]}
  rbd / pool : a snapshot every `interval` seconds of wall time, named b1-<unix time>.
  aligned    : the epoch-aligned variant (plan.md §2): a snapshot at every RV epoch boundary,
               timed by the EARLIEST next boundary among `osds` (default all; P0 passes the
               OSDs holding the image), named b1e-<unix time>. Writes made between the
               earliest and the latest boundary (the gap G) are a known source of mismatch.
  keep       : older b1-/b1e- snapshots are removed after each new one (trimming).

    b1-snapshots.py run                         the loop (the service)
    b1-snapshots.py snap  rbd <pool/image> | pool <pool> [--prefix b1]   one snapshot now
    b1-snapshots.py list  rbd <pool/image> | pool <pool>
    b1-snapshots.py restore rbd <pool/image> --snap S --to <pool/image>  copy the snapshot
                                                                          into a new image
    b1-snapshots.py restore pool <pool> --snap S --names FILE --to <pool> copy objects from
                                                                          the pool snapshot
                                                                          (data only: xattrs and
                                                                          omap are not copied)
Every snapshot and trim is one JSON line in /var/log/b1-snapshots.jsonl: source_time is the
snapshot's creation time.
"""
import json
import os
import subprocess
import sys
import time

CONF = "/etc/ceph/b1-schedule.json"
LOG = "/var/log/b1-snapshots.jsonl"
RBD = "/usr/local/bin/rbd"
CEPH = "/usr/local/bin/ceph"
RADOS = "/usr/local/bin/rados"
HERE = os.path.dirname(os.path.abspath(__file__))


def sh(cmd):
    p = subprocess.run(cmd, capture_output=True, text=True)
    return p.returncode, (p.stdout + p.stderr).strip()


def log(rec):
    rec["t"] = time.time()
    with open(LOG, "a") as f:
        f.write(json.dumps(rec) + "\n")
    print(json.dumps(rec), flush=True)


def list_snaps(kind, target):
    if kind == "rbd":
        rc, out = sh([RBD, "snap", "ls", target, "--format", "json"])
        return [s["name"] for s in json.loads(out)] if rc == 0 else []
    rc, out = sh([RADOS, "-p", target, "lssnap"])
    names = []
    for line in out.splitlines():
        f = line.split()
        if len(f) >= 3 and f[0].isdigit():  # "<id> <name> <date> <time>"; not the "<n> snaps" total
            names.append(f[1])
    return names


def snap(kind, target, prefix="b1", keep=0):
    t = time.time()
    name = "%s-%d" % (prefix, int(t))
    cmd = [RBD, "snap", "create", target + "@" + name] if kind == "rbd" else [CEPH, "osd", "pool", "mksnap", target, name]
    rc, out = sh(cmd)
    log({"op": "snap", "kind": kind, "target": target, "snap": name, "source_time": t,
         "ok": rc == 0, "out": out[-200:], "seconds": time.time() - t})
    if keep and rc == 0:
        mine = sorted((s for s in list_snaps(kind, target) if s.startswith(prefix + "-")),
                      key=lambda s: int(s.split("-")[-1]))
        for old in mine[:-keep]:
            cmd = [RBD, "snap", "rm", target + "@" + old] if kind == "rbd" else [CEPH, "osd", "pool", "rmsnap", target, old]
            rc2, out2 = sh(cmd)
            log({"op": "trim", "kind": kind, "target": target, "snap": old, "ok": rc2 == 0, "out": out2[-200:]})
    return rc == 0


def next_aligned(osds):
    p = subprocess.run([sys.executable, os.path.join(HERE, "..", "rv-epochs.py"), "next"] +
                       (["--osds", osds] if osds else []), capture_output=True, text=True)
    return json.loads(p.stdout)


def run():
    last = {}
    aligned_due = {}
    while True:
        try:
            c = json.load(open(CONF))
        except (OSError, ValueError):
            c = {}
        now = time.time()
        for kind, key in (("rbd", "image"), ("pool", "pool")):
            for t in c.get(kind, []):
                k = (kind, t[key])
                if now - last.get(k, 0) >= t["interval"]:
                    last[k] = now
                    snap(kind, t[key], "b1", t.get("keep", 0))
        for t in c.get("aligned", []):
            k = t["image"]
            due = aligned_due.get(k)
            if due is None:
                s = next_aligned(t.get("osds"))
                aligned_due[k] = s["next_earliest"]
                log({"op": "aligned-plan", "target": k, "due": s["next_earliest"], "G": s["G"],
                     "per_osd_next": s["per_osd_next"]})
            elif now >= due:
                snap("rbd", k, "b1e", t.get("keep", 0))
                aligned_due[k] = None
        time.sleep(0.5 if any(v is not None and v - time.time() < 2 for v in aligned_due.values()) else 2)


def restore(argv):
    kind, target = argv[0], argv[1]
    opts = dict(zip(argv[2::2], argv[3::2]))
    t0 = time.time()
    if kind == "rbd":
        rc, out = sh([RBD, "cp", "--no-progress", "%s@%s" % (target, opts["--snap"]), opts["--to"]])
        n = None
    else:
        names = [l.strip() for l in open(opts["--names"]) if l.strip()]
        rc, n = 0, 0
        tmp = "/tmp/b1-restore.%d" % os.getpid()
        for o in names:
            r1, _ = sh([RADOS, "-p", target, "-s", opts["--snap"], "get", o, tmp])
            if r1 == 0 and sh([RADOS, "-p", opts["--to"], "put", o, tmp])[0] == 0:
                n += 1
        if os.path.exists(tmp):
            os.unlink(tmp)
        out = "%d of %d objects restored" % (n, len(names))
    print(json.dumps({"kind": kind, "target": target, "snap": opts["--snap"], "to": opts["--to"],
                      "ok": rc == 0, "restored": n, "out": out[-200:], "restore_seconds": time.time() - t0}))
    return 0 if rc == 0 else 1


def main():
    a = sys.argv[1:]
    if not a:
        sys.exit(__doc__)
    if a[0] == "run":
        run()
    elif a[0] == "snap":
        pre = a[a.index("--prefix") + 1] if "--prefix" in a else "b1"
        return 0 if snap(a[1], a[2], pre) else 1
    elif a[0] == "list":
        print("\n".join(list_snaps(a[1], a[2])))
    elif a[0] == "restore":
        return restore(a[1:])
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    sys.exit(main())
