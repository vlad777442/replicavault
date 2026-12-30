#!/usr/bin/env python3
"""B3, RBD: copy the newest completely synced state of a mirrored image into node5's own history.

Replaces b3-rbd-checkpoint.py for large images (E4, 2026-12-30). That tool reads the whole image
head and starts over when a sync arrives meanwhile; on 25 GiB images it fell behind a 15 min
interval although rbd-mirror did not.

  b3-rbd-snapcopy.py <pool>/<image> --hist-pool P [--keep N] [--full] [--verify]

- Source. rbd-mirror creates its snapshot N before it writes sync N's data, and on node5 reading
  at snapshot N gives the state BEFORE sync N (checked 2026-12-30: every object written by a
  sync differs between the head and that sync's own snapshot). So the state of a complete sync N
  is the snapshot that follows N, if there is one (complete or not), and otherwise the head. If
  a sync begins while the head is read, the copy is repeated from the new snapshot, which holds
  the same state and does not change; so a short interval cannot starve the copy.
- Incremental: only objects that may have changed since the last copy are read and compared:
  head object modified since the time recorded by the last copy, or no head object. That time is
  the creation of the snapshot following the state copied then, or, if there was none, the time
  at which that was seen; every later sync writes after it. Clocks: the writer (rbd-mirror), the
  snapshot times and this tool are all on node5.
- Only 4 KiB blocks that differ are written. The base is kept in the history image's metadata. An
  interrupted incremental copy has touched only objects modified since that base, and the next
  attempt reads all of those again, so the base stays good; a full copy clears it first.
- --verify: afterwards read source and history completely and compare their sha256.

Prints one JSON line. "restarts" counts the copies started again.
"""
import argparse
import hashlib
import json
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import timezone

import rados
import rbd

BS, SUB, WORKERS, MARGIN = 4 << 20, 4096, 8, 5
KEY = "b3_snapcopy_base"


def mirror_snaps(sio, name):
    with rbd.Image(sio, name, read_only=True) as i:
        return sorted((dict(id=s["id"], complete=bool(s["mirror"].get("complete")),
                            created=i.get_snap_timestamp(s["id"]).replace(tzinfo=timezone.utc).timestamp())
                       for s in i.list_snaps() if s["namespace"] == rbd.RBD_SNAP_NAMESPACE_TYPE_MIRROR),
                      key=lambda s: s["id"])


def source_time(image, since, timeout=180):
    """The primary's time of the last synced snapshot. The status lags, so it must be newer than `since`."""
    end = time.time() + timeout
    while time.time() < end:
        j = json.loads(subprocess.run(["rbd", "mirror", "image", "status", image, "--format", "json"],
                                      capture_output=True, text=True, check=True).stdout)
        d = j.get("description", "")
        if time.mktime(time.strptime(j["last_update"], "%Y-%m-%d %H:%M:%S")) > since and "{" in d:
            t = json.loads(d[d.index("{"):]).get("local_snapshot_timestamp")
            if t:
                return t
        time.sleep(3)
    return None


def candidates(sio, prefix, n, since):
    def changed(i):
        try:
            return time.mktime(sio.stat("%s.%016x" % (prefix, i))[1]) >= since
        except rados.ObjectNotFound:
            return True
    with ThreadPoolExecutor(16) as ex:
        return [i for i, c in enumerate(ex.map(changed, range(n))) if c]


def copy(src, dst, size, objs):
    lock, wrote = threading.Lock(), [0]

    def one(i):
        off = i * BS
        n = min(BS, size - off)
        a, b = src.read(off, n), dst.read(off, n)
        if a == b:
            return
        w = 0
        if not any(a):
            dst.discard(off, n)
            w = n
        else:
            start = None
            for p in range(0, n + SUB, SUB):
                if p < n and a[p:p + SUB] != b[p:p + SUB]:
                    start = p if start is None else start
                elif start is not None:
                    e = min(p, n)
                    dst.write(a[start:e], off + start)
                    w += e - start
                    start = None
        with lock:
            wrote[0] += w
    with ThreadPoolExecutor(WORKERS) as ex:
        list(ex.map(one, objs))
    dst.flush()
    return wrote[0]


def sha(img, size):
    h = hashlib.sha256()
    with ThreadPoolExecutor(WORKERS) as ex:
        for k in range(0, size, 64 * BS):
            for d in ex.map(lambda o: img.read(o, min(BS, size - o)), range(k, min(size, k + 64 * BS), BS)):
                h.update(d)
    return h.hexdigest()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("image")
    ap.add_argument("--hist-pool", required=True)
    ap.add_argument("--keep", type=int, default=0)
    ap.add_argument("--full", action="store_true")
    ap.add_argument("--verify", action="store_true")
    ap.add_argument("--tries", type=int, default=5)
    a = ap.parse_args()
    pool, name = a.image.split("/")
    hist, restarts = "%s.%s" % (pool, name), 0
    with rados.Rados(conffile="/etc/ceph/ceph.conf") as c, c.open_ioctx(pool) as sio, c.open_ioctx(a.hist_pool) as dio:
        for restarts in range(a.tries):
            seen = time.time()
            snaps = mirror_snaps(sio, name)
            done = [s for s in snaps if s["complete"]]
            if not done:
                time.sleep(5)
                continue
            snap = done[-1]
            after = next((x for x in snaps if x["id"] > snap["id"]), None)
            nxt = (after["created"] if after else seen) - MARGIN      # later syncs write after this

            def valid():
                """does the source still hold state `snap`?"""
                ids = [x["id"] for x in mirror_snaps(sio, name)]
                return after["id"] in ids if after else ids and ids[-1] == snap["id"]
            src_t = source_time(a.image, seen)
            if src_t is None:
                print(json.dumps({"image": a.image, "error": "no fresh mirror status"}))
                return 1
            if [s["id"] for s in mirror_snaps(sio, name) if s["complete"]][-1] != snap["id"]:
                continue                           # the status may describe the later one
            t0 = time.time()
            with rbd.Image(sio, name, read_only=True) as s:
                if after:
                    s.set_snap_by_id(after["id"])
                size = s.size()
                if hist not in rbd.RBD().list(dio):
                    rbd.RBD().create(dio, hist, size, old_format=False, features=rbd.RBD_FEATURE_LAYERING)
                with rbd.Image(dio, hist) as d:
                    if d.size() != size:
                        raise RuntimeError("size changed: not supported")
                    try:
                        base = json.loads(d.metadata_get(KEY))
                    except (KeyError, ValueError):
                        base = None
                    n = (size + BS - 1) // BS
                    full = a.full or not base
                    objs = range(n) if full else candidates(sio, s.block_name_prefix(), n, base["since"])
                    if full:                       # an interrupted full copy leaves no usable base
                        d.metadata_set(KEY, "none")
                    try:
                        wrote = copy(s, d, size, objs)
                    except (rbd.ImageNotFound, rbd.IOError):
                        if valid():
                            raise
                        continue
                    if not valid():
                        continue                   # a sync began (head) or the snapshot is gone
                    sn = "src-%d" % src_t
                    if sn not in [x["name"] for x in d.list_snaps()]:
                        d.create_snap(sn)
                    d.metadata_set(KEY, json.dumps({"snap": snap["id"], "since": nxt}))
                    done_t = time.time()
                    out = {"image": a.image, "checkpoint": "%s/%s@%s" % (a.hist_pool, hist, sn), "source_time": src_t,
                           "completed": done_t, "bytes_written": wrote, "copied_snap": snap["id"], "read_from": after["id"] if after else "head", "objects_read": len(objs),
                           "full": full, "copy_s": round(done_t - t0, 1), "restarts": restarts}
                    if a.verify:
                        with rbd.Image(dio, hist, snapshot=sn, read_only=True) as v:
                            x, y = sha(s, size), sha(v, size)
                        out.update(sha_source=x, sha_history=y, verified=(x == y) if valid() else None)
                    if a.keep:
                        for x in sorted(d.list_snaps(), key=lambda x: x["id"])[:-a.keep]:
                            d.remove_snap(x["name"])
                    print(json.dumps(out))
                    return 0
    print(json.dumps({"image": a.image, "error": "no complete mirror snapshot copied", "restarts": restarts + 1}))
    return 1


if __name__ == "__main__":
    sys.exit(main())
