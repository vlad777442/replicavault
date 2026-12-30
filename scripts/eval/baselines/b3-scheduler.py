#!/usr/bin/env python3
"""B3 scheduler, on node5 (systemd unit b3-scheduler.service, installed by b3-install.sh).

Config /root/b3-schedule.json, for example:
  {"rbd":   [{"image": "p0/img", "interval": 900}],
   "rgw":   [{"bucket": "wlb", "interval": 900}],
   "rados": [{"pool": "wlr", "interval": 900}],
   "cephfs": [{"dir": "/wl", "interval": 900}]}

  RBD:   the sync interval is the primary's `rbd mirror snapshot schedule` (b3-rbd-setup.sh).
         Every POLL seconds the scheduler looks for a newer complete mirror snapshot on node5
         and checkpoints it with b3-rbd-checkpoint.py into node5's history pool.
         Optional per image: "keep" (snapshots kept, default all), "hist_pool" (default b3hist),
         "fine": true (write only changed 4 KiB blocks to the history). Since 2026-12-30 such
         images are copied by b3-rbd-snapcopy.py, from the complete mirror snapshot instead of the
         head, each image in its own thread, so a slow copy delays no other image.
  RGW:   b3-rgw-checkpoint.py sync <bucket>, every interval.
  RADOS: b3-rados-checkpoint.py sync <pool>, every interval. With "from_snap": true, instead
         one export of each new pool snapshot the primary takes (b1-<unix time>).
  CephFS: b3-cephfs-checkpoint.py sync <dir>, every interval (a pull; not cephfs-mirror).

Each RBD attempt is one JSON line in /root/b3-rbd-checkpoints.jsonl (RGW and RADOS log their
own). Commands:
    b3-scheduler.py run                  the loop (the service runs this)
    b3-scheduler.py status               per target: age of the newest good checkpoint;
                                         alert (exit 2) if older than 2 intervals
The config is reread every poll, so targets can be added without a restart.
"""
import json
import os
import subprocess
import sys
import threading
import time

CONF = "/root/b3-schedule.json"
RBD_LOG = "/root/b3-rbd-checkpoints.jsonl"
LOGS = {"rgw": "/root/b3-rgw-checkpoints.jsonl", "rados": "/root/b3-rados-checkpoints.jsonl",
        "cephfs": "/root/b3-cephfs-checkpoints.jsonl"}
TOOLS = {"rgw": "/root/b3-rgw-checkpoint.py", "rados": "/root/b3-rados-checkpoint.py",
         "cephfs": "/root/b3-cephfs-checkpoint.py"}
SYNC_TIMEOUT = 1800
KEY = {"rbd": "image", "rgw": "bucket", "rados": "pool", "cephfs": "dir"}
POLL = 10


def conf():
    try:
        return json.load(open(CONF))
    except (OSError, ValueError):
        return {}


def jsonl(path):
    if not os.path.exists(path):
        return []
    return [json.loads(l) for l in open(path) if l.strip()]


def append(path, rec):
    with open(path, "a") as f:
        f.write(json.dumps(rec) + "\n")
        f.flush()
        os.fsync(f.fileno())


def newest_mirror_snap(spec, complete_only=False):
    import rados
    import rbd
    pool, name = spec.split("/")
    with rados.Rados(conffile="/etc/ceph/ceph.conf") as c, c.open_ioctx(pool) as io:
        try:
            with rbd.Image(io, name, read_only=True) as img:
                snaps = [s for s in img.list_snaps() if s["namespace"] == rbd.RBD_SNAP_NAMESPACE_TYPE_MIRROR]
                if not snaps:
                    return None
                if complete_only:
                    return max((s["id"] for s in snaps if s["mirror"].get("complete")), default=None)
                s = max(snaps, key=lambda x: x["id"])
                return s["id"] if s["mirror"].get("complete") else None
        except rbd.ImageNotFound:
            return None


def rbd_tick(t):
    spec = t["image"]
    done = [r for r in jsonl(RBD_LOG) if r.get("image") == spec and r.get("ok")]
    fine = bool(t.get("fine"))
    snap = newest_mirror_snap(spec, fine)
    if snap is None or (done and done[-1].get("mirror_snap") == snap):
        return
    t0 = time.time()
    opt = (["--keep", str(t["keep"])] if t.get("keep") else []) + (["--hist-pool", t["hist_pool"]] if t.get("hist_pool") else [])
    tool = "/root/b3-rbd-snapcopy.py" if fine else "/root/b3-rbd-checkpoint.py"
    p = subprocess.run(["python3", "-W", "ignore", tool, spec] + opt,
                       capture_output=True, text=True)
    try:
        rec = json.loads(p.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        rec = {"image": spec, "error": (p.stdout + p.stderr)[-300:]}
    rec.update({"ok": p.returncode == 0 and "error" not in rec, "mirror_snap": rec.get("copied_snap", snap),
                "started": t0, "seconds": time.time() - t0})
    append(RBD_LOG, rec)


def timed_tick(kind, t, state):
    key = t[KEY[kind]]
    last = state.get((kind, key))
    if last is None:
        rs = [r for r in jsonl(LOGS[kind]) if r.get(KEY[kind]) == key]
        last = rs[-1]["source_time"] if rs else 0
    if time.time() - last < t["interval"]:
        state[(kind, key)] = last
        return
    state[(kind, key)] = time.time()
    # one hung sync must not stop every other copy's schedule (c1 r1, attempt 5: a sync blocked
    # on a stale ceph-fuse mount); the attempt is retried after its interval
    try:
        subprocess.run(["python3", TOOLS[kind], "sync", key], capture_output=True, text=True,
                       timeout=SYNC_TIMEOUT)
    except subprocess.TimeoutExpired:
        print("%s %s: sync timed out after %d s" % (kind, key, SYNC_TIMEOUT), file=sys.stderr, flush=True)


def rados_snap_tick(t, state):
    pool = t["pool"]
    p = subprocess.run(["rados", "-c", "/etc/ceph/primary/ceph.conf", "--id", "b3export", "-p", pool, "lssnap"],
                       capture_output=True, text=True, timeout=60)
    snaps = [f[1] for f in map(str.split, p.stdout.splitlines()) if len(f) >= 3 and f[0].isdigit() and f[1].startswith("b1-")]
    new = max(snaps, key=lambda s: int(s[3:]), default=None)
    if new is None or state.get(("rados-snap", pool)) == new:
        return
    state[("rados-snap", pool)] = new
    try:
        subprocess.run(["python3", TOOLS["rados"], "sync", pool, "--snap", new], capture_output=True, text=True,
                       timeout=SYNC_TIMEOUT)
    except subprocess.TimeoutExpired:
        append(LOGS["rados"], {"pool": pool, "snap": new, "ok": False, "source_time": float(new[3:]),
                               "started": time.time() - SYNC_TIMEOUT, "completed": time.time(), "seconds": SYNC_TIMEOUT,
                               "error": "timed out"})


def rbd_safe(t):
    try:
        rbd_tick(t)
    except Exception as e:  # keep going; the next poll retries
        append(RBD_LOG, {"image": t["image"], "ok": False, "error": str(e)[:300], "started": time.time()})


def run():
    state, workers = {}, {}
    while True:
        c = conf()
        for t in c.get("rbd", []):
            if not t.get("fine"):
                rbd_safe(t)
            elif t["image"] not in workers or not workers[t["image"]].is_alive():
                workers[t["image"]] = threading.Thread(target=rbd_safe, args=(t,), daemon=True)
                workers[t["image"]].start()
        for kind in ("rgw", "rados", "cephfs"):
            for t in c.get(kind, []):
                try:
                    if kind == "rados" and t.get("from_snap"):
                        rados_snap_tick(t, state)
                    else:
                        timed_tick(kind, t, state)
                except Exception as e:
                    print("%s %s: %s" % (kind, t, e), file=sys.stderr, flush=True)
        time.sleep(POLL)


def status():
    c = conf()
    now = time.time()
    out, alert = [], False
    for kind in ("rbd", "rgw", "rados", "cephfs"):
        for t in c.get(kind, []):
            key = KEY[kind]
            rs = [r for r in jsonl(RBD_LOG if kind == "rbd" else LOGS[kind]) if r.get(key) == t[key]]
            ok = [r for r in rs if r.get("ok")]
            # age of the newest state held: from its source time (the primary's snapshot time
            # for RBD, the start of the sync otherwise)
            age = now - ok[-1]["source_time"] if ok else None
            a = age is None or age > 2 * t["interval"]
            alert |= a
            out.append({"kind": kind, key: t[key], "interval": t["interval"], "checkpoints": len(ok),
                        "newest_source_age_s": age, "failed_since": len(rs) - (rs.index(ok[-1]) + 1) if ok else len(rs),
                        "alert": a})
    for o in out:
        print(json.dumps(o))
    return 2 if alert else 0


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "run":
        run()
    elif len(sys.argv) > 1 and sys.argv[1] == "status":
        sys.exit(status())
    else:
        sys.exit(__doc__)
