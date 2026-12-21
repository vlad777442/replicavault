#!/usr/bin/env python3
"""S6's replayer: a slice of a block trace onto an RBD image, at real speed, through librbd.

  replay.py prefill --pool P --image I --slice F           create the image; write every block the slice touches
  replay.py run     --pool P --image I --slice F --log L   wait for a new epoch, then replay, logging every write
  replay.py verify  --pool P --image I --slice F           every byte of the image is what the last write put there

From scripts/dyn/d03.py (branch dyn), without its 10 x speed-up and without its merging of the writes of
one second: every write of the trace is one librbd write, issued at its own microsecond (open loop: it does
not wait for earlier ones). librbd's cache and its write-merging scheduler are off, so a write's completion
means that the OSDs have committed it, and the log's times bound when each OSD applied it.
Log: "#" + JSON header, a column line, then one line per write in completion order; times in wall ns."""
import argparse, json, os, random, sys, threading, time
import rados, rbd
from s6model import E, MARGIN, NS, OBJ, Layout, load

OFF = {"rbd_cache": "false", "rbd_io_scheduler": "none"}
POOL_BYTES = 64 << 20
MAX_INFLIGHT = 1024


class Data:
    """payloads that depend only on the write's number, so that verify can recompute them"""

    def __init__(self, seed):
        self.b = random.Random(seed).randbytes(POOL_BYTES)

    def get(self, i, n):
        if n > POOL_BYTES // 2:
            raise ValueError("write of %d bytes" % n)
        o = i * 7919 * 512 % (POOL_BYTES // 2)
        return self.b[o:o + n]


def connect(conf):
    c = rados.Rados(conffile=conf, conf=OFF)
    c.connect()
    for k, v in OFF.items():
        if c.conf_get(k) != v:
            sys.exit("%s is %s" % (k, c.conf_get(k)))
    return c


class Aio:
    """bounded asynchronous writes; done(i, rc, time_ns) runs in librbd's thread"""

    def __init__(self, image, limit, done=lambda *a: None):
        self.im, self.sem, self.limit, self.done = image, threading.Semaphore(limit), limit, done
        self.errors = []

    def write(self, i, data, off):
        self.sem.acquire()
        t = time.time_ns()

        def cb(comp):
            now = time.time_ns()
            rc = comp.get_return_value()
            if rc < 0:
                self.errors.append((i, rc))
            self.done(i, rc, now)
            self.sem.release()
        self.im.aio_write(data, off, cb)
        return t

    def wait(self):
        for _ in range(self.limit):
            self.sem.acquire()
        for _ in range(self.limit):
            self.sem.release()


def prefill(io, name, lay):
    rbd.RBD().create(io, name, lay.size, old_format=False, features=rbd.RBD_FEATURE_LAYERING)
    data, n, t = Data("fill"), 0, time.time()
    with rbd.Image(io, name) as im:
        q = Aio(im, 32)
        for i, (o, k) in enumerate(lay.fill()):
            q.write(i, data.get(i, k), o)
            n += k
        q.wait()
        im.flush()
        if q.errors:
            sys.exit("pre-fill errors: %s" % q.errors[:5])
        info = im.stat()
    return {"image_bytes": lay.size, "prefill_bytes": n, "began": t, "ended": time.time(),
            "block_name_prefix": info["block_name_prefix"], "order": info["order"]}


def replay(io, name, lay, path, epoch=E, margin=MARGIN):
    """every op of the slice; the first instant of the slice is `margin` s after the next epoch boundary"""
    ops, data = lay.ops, Data("replay")
    target, issue = [0] * len(ops), [0] * len(ops)
    f, lock, early = open(path, "w", buffering=1 << 16), threading.Lock(), {}

    def line(i, rc, now):
        f.write("%d,%d,%d,%d,%d,%d,%d\n" % (i, target[i], issue[i], now, ops[i][1], ops[i][2], rc))

    def done(i, rc, now):
        with lock:
            if issue[i]:
                line(i, rc, now)
            else:
                early[i] = (rc, now)        # completed before write() returned its issue time
    with rbd.Image(io, name) as im:
        if im.size() != lay.size:
            sys.exit("the image is not this slice's")
        q = Aio(im, MAX_INFLIGHT, done)
        start = (time.time_ns() // (epoch * NS) + 1) * epoch * NS + margin * NS
        f.write("#%s\ni,target_ns,issue_ns,complete_ns,offset,length,rc\n" % json.dumps(
            {"start_ns": start, "epoch_seconds": epoch, "writes": len(ops), "image": name, "options": OFF}))
        print("replay of %d writes starts at %s" % (len(ops), time.strftime("%FT%T%z", time.localtime(start / NS))), flush=True)
        shown = 0
        for i, (t, o, n) in enumerate(ops):
            target[i] = start + t * 1000
            b = data.get(i, n)
            while (w := target[i] - time.time_ns()) > 0:
                if w > NS:
                    with lock:
                        f.flush()
                time.sleep(min(w / NS, 30))
            at = q.write(i, b, o)
            with lock:
                issue[i] = at
                if i in early:
                    line(i, *early.pop(i))
            if t // (epoch * 10**6) > shown:
                shown = t // (epoch * 10**6)
                print("%s  %d of %d writes, %.1f ms behind" % (time.strftime("%T"), i, len(ops), (at - target[i]) / 1e6), flush=True)
        q.wait()
        im.flush()
    f.close()
    lag = sorted(a - b for a, b in zip(issue, target))
    r = {"start_ns": start, "writes": len(ops), "errors": q.errors[:20], "error_count": len(q.errors),
         "behind_ms": {"median": lag[len(lag) // 2] / 1e6, "p99": lag[len(lag) * 99 // 100] / 1e6, "max": lag[-1] / 1e6}}
    return r


def verify(io, name, lay):
    fill, data, bad = Data("fill"), Data("replay"), 0
    want = bytearray(lay.size)
    for i, (o, k) in enumerate(lay.fill()):
        want[o:o + k] = fill.get(i, k)
    for i, (_, o, k) in enumerate(lay.ops):
        want[o:o + k] = data.get(i, k)
    with rbd.Image(io, name, read_only=True) as im:
        for o in range(0, lay.size, OBJ):
            bad += im.read(o, OBJ) != want[o:o + OBJ]
    return {"objects": lay.size // OBJ, "objects_that_differ": bad}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["prefill", "run", "verify"])
    for x in ("--pool", "--image", "--slice"):
        ap.add_argument(x, required=True)
    ap.add_argument("--log")
    ap.add_argument("--conf", default=os.environ.get("CEPH_CONF", "/etc/ceph/ceph.conf"))
    ap.add_argument("--epoch", type=int, default=E, help="tests only")
    ap.add_argument("--margin", type=int, default=MARGIN, help="tests only")
    a = ap.parse_args()
    lay = Layout(load(a.slice)[1])
    c = connect(a.conf)
    try:
        with c.open_ioctx(a.pool) as io:
            if a.cmd == "prefill":
                r = prefill(io, a.image, lay)
            elif a.cmd == "run":
                r = replay(io, a.image, lay, a.log, a.epoch, a.margin)
            else:
                r = verify(io, a.image, lay)
    finally:
        c.shutdown()
    print(json.dumps(r))
    return 1 if r.get("error_count") or r.get("objects_that_differ") else 0


if __name__ == "__main__":
    sys.exit(main())
