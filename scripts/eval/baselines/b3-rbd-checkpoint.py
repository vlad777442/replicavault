#!/usr/bin/env python3
"""B3, RBD: keep a history of a mirrored image that the primary's admin cannot touch.

Runs on node5 (second cluster), after a mirror sync. rbd-mirror deletes the secondary image
when the primary image is deleted, and a mirrored image cannot be snapshotted, so each
completed sync is copied into a node5-owned image and snapshotted there
(notes/eval/b3-verification.md). Only blocks that differ are written.

  b3-rbd-checkpoint.py <pool>/<image> [--hist-pool b3hist] [--keep N] [--tries N]

The image head is consistent only while no sync is running. rbd-mirror creates its snapshot
before it writes data, so a copy counts only if the newest mirror snapshot is complete before
the copy and is still the newest afterwards. Otherwise the copy is repeated.

Prints one JSON line: source time of the state, completion time, sha256, bytes written.
"""
import argparse
import hashlib
import json
import subprocess
import sys
import time

import rados
import rbd

BS = 4 << 20


def newest_sync(img):
    """id of the newest mirror snapshot, or None while it is incomplete"""
    snaps = [s for s in img.list_snaps()
             if s["namespace"] == rbd.RBD_SNAP_NAMESPACE_TYPE_MIRROR]
    if not snaps:
        return None
    s = max(snaps, key=lambda x: x["id"])
    m = s["mirror"]
    if not m.get("complete"):
        return None
    return s["id"]


def source_time(image, since, timeout=120):
    """When the primary took the snapshot that was synced last. Mirror status lags, so only a
    status updated after `since` (when that sync was already complete) counts."""
    end = time.time() + timeout
    while time.time() < end:
        j = json.loads(subprocess.run(["rbd", "mirror", "image", "status", image, "--format", "json"],
                                      capture_output=True, text=True, check=True).stdout)
        upd = time.mktime(time.strptime(j["last_update"], "%Y-%m-%d %H:%M:%S"))
        d = j.get("description", "")
        if upd > since and "{" in d:
            return json.loads(d[d.index("{"):]).get("local_snapshot_timestamp")
        time.sleep(3)
    return None


def copy(src, dst):
    """write to dst what differs from src; returns (sha256 of src, bytes written)"""
    size, h, wrote = src.size(), hashlib.sha256(), 0
    if dst.size() != size:
        dst.resize(size)
    for off in range(0, size, BS):
        n = min(BS, size - off)
        a = src.read(off, n)
        h.update(a)
        if a != dst.read(off, n):
            if not any(a):
                dst.discard(off, n)
            else:
                dst.write(a, off)
            wrote += n
    dst.flush()
    return h.hexdigest(), wrote


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("image")
    ap.add_argument("--hist-pool", default="b3hist")
    ap.add_argument("--keep", type=int, default=0, help="snapshots to keep (0: all)")
    ap.add_argument("--tries", type=int, default=20)
    a = ap.parse_args()
    pool, name = a.image.split("/")
    with rados.Rados(conffile="/etc/ceph/ceph.conf") as c, \
            c.open_ioctx(pool) as sio, c.open_ioctx(a.hist_pool) as dio:
        hist = f"{pool}.{name}"
        if hist not in rbd.RBD().list(dio):
            with rbd.Image(sio, name, read_only=True) as s:
                rbd.RBD().create(dio, hist, s.size(), old_format=False,
                                 features=rbd.RBD_FEATURE_LAYERING)
        for _ in range(a.tries):
            with rbd.Image(sio, name, read_only=True) as s, rbd.Image(dio, hist) as d:
                before = newest_sync(s)
                t0 = time.time()
                if before is None:
                    time.sleep(5)
                    continue
                sha, wrote = copy(s, d)
                # reopen: a fresh snapshot list
                with rbd.Image(sio, name, read_only=True) as s2:
                    after = newest_sync(s2)
                if after != before:
                    continue  # a sync ran during the copy
                done = time.time()
                src = source_time(a.image, t0)
                if src is None:
                    print(json.dumps({"image": a.image, "error": "no fresh mirror status"}))
                    return 1
                with rbd.Image(sio, name, read_only=True) as s2:
                    if newest_sync(s2) != before:
                        continue  # the status may describe a later sync
                snap = f"src-{int(src)}"
                if snap not in [x["name"] for x in d.list_snaps()]:
                    d.create_snap(snap)
                if a.keep:
                    old = sorted((x for x in d.list_snaps()), key=lambda x: x["id"])[:-a.keep]
                    for x in old:
                        d.remove_snap(x["name"])
                print(json.dumps({"image": a.image, "checkpoint": f"{a.hist_pool}/{hist}@{snap}",
                                  "source_time": src, "completed": done,
                                  "sha256": sha, "bytes_written": wrote}))
                return 0
    print(json.dumps({"image": a.image, "error": "no idle sync window"}))
    return 1


if __name__ == "__main__":
    sys.exit(main())
