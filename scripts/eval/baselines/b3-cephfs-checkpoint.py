#!/usr/bin/env python3
"""B3 for CephFS, on node5: a pull with node5-owned snapshots (not cephfs-mirror).

cephfs-mirror is push-based: the primary stores a key with rwps on node5's filesystem, and
the primary's admin can read it and delete node5's copies and snapshots
(notes/eval/b3-verification.md, V4). So node5 pulls instead:
  - it mounts the primary's filesystem read-only (ceph-fuse, client.b3fsread, cap `r` on /,
    from b3-cephfs-setup.sh; /etc/ceph/primary/);
  - it mounts its own filesystem (node5's admin);
  - it runs `rsync -a --delete <primary>/<dir>/ <node5>/b3/<dir>/`;
  - it snapshots node5's copy: mkdir <node5>/b3/<dir>/.snap/cp-<source time>.
The primary holds no credential for node5. A checkpoint is restored from its snapshot.

    b3-cephfs-checkpoint.py sync    <dir>          e.g. /data
    b3-cephfs-checkpoint.py list    <dir>
    b3-cephfs-checkpoint.py restore <dir> --at ID|latest --to DIR [--manifest-out R.json]
        Copies the snapshot to DIR on node5 (any filesystem), and optionally writes a
        read-back manifest in wl.py's format (path relative to <dir>).

Every attempt is one JSON line in /root/b3-cephfs-checkpoints.jsonl. source_time is when the
rsync started (no file written after it is in the checkpoint; files changed during the copy
may be in either state); completed is when node5's snapshot was taken.
"""
import argparse
import hashlib
import json
import os
import socket
import subprocess
import sys
import time

LOG = "/root/b3-cephfs-checkpoints.jsonl"
PRIM_MNT = "/mnt/b3-primary-fs"
OWN_MNT = "/mnt/b3-node5-fs"
ENV = dict(os.environ)


def iso(t):
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(t)) + ".%03dZ" % int((t % 1) * 1000)


def mounted(p):
    return subprocess.run(["mountpoint", "-q", p]).returncode == 0


def drop_primary():
    # The primary's filesystem is removed and recreated by E1 setup each run. A ceph-fuse mount
    # that outlives it either answers ENOTCONN or blocks every open, uninterruptibly, for good
    # (c1 r1, attempts 4 and 5); even a probe would hang. So the primary is mounted for one sync
    # only, and before mounting any leftover client is killed first (its pending requests then
    # fail) and its mount lazily detached, without ever touching the old mount.
    subprocess.run(["pkill", "-9", "-f", "^ceph-fuse .*%s$" % PRIM_MNT], capture_output=True)
    subprocess.run(["umount", "-l", PRIM_MNT], capture_output=True)


def ensure_mounts(primary=True):
    for p in (PRIM_MNT, OWN_MNT):
        os.makedirs(p, exist_ok=True)
    if primary:
        drop_primary()
        subprocess.run(["ceph-fuse", "-c", "/etc/ceph/primary/ceph.conf", "--id", "b3fsread",
                        "--client_fs", "cephfs", "-o", "ro", PRIM_MNT], check=True,
                       capture_output=True, env=ENV)
    if not mounted(OWN_MNT):   # node5's own filesystem is never recreated
        subprocess.run(["ceph-fuse", "--id", "admin", "--client_fs", "cephfs", OWN_MNT], check=True,
                       capture_output=True, env=ENV)


def records(d):
    if not os.path.exists(LOG):
        return []
    return [r for r in map(json.loads, open(LOG)) if r["dir"] == d]


def dst_of(d):
    return os.path.join(OWN_MNT, "b3", d.strip("/"))


def cmd_sync(a):
    try:
        sync(a)
    finally:
        drop_primary()


def sync(a):
    ensure_mounts()
    src = os.path.join(PRIM_MNT, a.dir.strip("/"))
    dst = dst_of(a.dir)
    os.makedirs(dst, exist_ok=True)
    t0 = time.time()
    rec = {"id": "%s-%d" % (a.dir.strip("/").replace("/", "_"), int(t0)), "dir": a.dir,
           "source_time": t0, "source_time_iso": iso(t0), "node": socket.gethostname(), "ok": False}
    if not os.path.isdir(src):
        rec["error"] = "source directory missing on the primary"
    else:
        p = subprocess.run(["rsync", "-a", "--delete", "--stats", src + "/", dst + "/"],
                           capture_output=True, text=True)
        rec.update({"rsync_rc": p.returncode, "rsync_seconds": time.time() - t0,
                    "stats": [l for l in p.stdout.splitlines() if l.startswith(("Number of", "Total transferred"))]})
        if p.returncode == 0:
            snap = "cp-%d" % int(t0)
            os.mkdir(os.path.join(dst, ".snap", snap))
            rec.update({"ok": True, "snapshot": snap})
        else:
            rec["error"] = p.stderr.strip()[-300:]
    t1 = time.time()
    rec.update({"completed": t1, "completed_iso": iso(t1), "seconds": t1 - t0})
    with open(LOG, "a") as f:
        f.write(json.dumps(rec) + "\n")
        f.flush()
        os.fsync(f.fileno())
    print(json.dumps({k: rec.get(k) for k in ("id", "ok", "source_time_iso", "completed_iso", "seconds", "error")}))
    sys.exit(0 if rec["ok"] else 1)


def cmd_list(a):
    for r in records(a.dir):
        print(json.dumps({k: r.get(k) for k in ("id", "ok", "source_time_iso", "completed_iso", "snapshot")}))


def cmd_restore(a):
    ensure_mounts(primary=False)
    ok = [r for r in records(a.dir) if r["ok"]]
    rec = ok[-1] if a.at == "latest" else next((r for r in ok if r["id"] == a.at), None)
    if not rec:
        sys.exit("no successful checkpoint %s for %s" % (a.at, a.dir))
    src = os.path.join(dst_of(a.dir), ".snap", rec["snapshot"])
    t0 = time.time()
    os.makedirs(a.to, exist_ok=True)
    p = subprocess.run(["rsync", "-a", "--delete", src + "/", a.to.rstrip("/") + "/"], capture_output=True, text=True)
    res = {"checkpoint": rec["id"], "source_time_iso": rec["source_time_iso"], "ok": p.returncode == 0,
           "restore_seconds": time.time() - t0}
    if a.manifest_out:
        items = {}
        for d, dirs, files in os.walk(a.to):
            dirs.sort()
            for f in sorted(files):
                path = os.path.join(d, f)
                b = open(path, "rb").read()
                items[os.path.relpath(path, a.to)] = {"exists": True, "size": len(b),
                                                      "sha256": hashlib.sha256(b).hexdigest()}
        with open(a.manifest_out, "w") as f:
            json.dump({"kind": "cephfs", "source": "readback", "target": {"b3_restore": res},
                       "node": socket.gethostname(), "time": {"unix": time.time()}, "items": items}, f, indent=1)
    print(json.dumps(res))
    sys.exit(0 if res["ok"] else 1)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="cmd", required=True)
    p = sp.add_parser("sync"); p.add_argument("dir"); p.set_defaults(fn=cmd_sync)
    p = sp.add_parser("list"); p.add_argument("dir"); p.set_defaults(fn=cmd_list)
    p = sp.add_parser("restore"); p.add_argument("dir"); p.add_argument("--at", required=True)
    p.add_argument("--to", required=True); p.add_argument("--manifest-out"); p.set_defaults(fn=cmd_restore)
    a = ap.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()
