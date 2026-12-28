#!/usr/bin/env python3
"""E4's synthetic churn on one RBD image (notes/eval/e4-protocol.md). Open loop, seeded: the same
arguments give the same operations at the same offsets in time, whatever the system does.

  e4trace.py fill --image P/I [--size-gib 25] [--live 0.8]           create the image, write the live objects
  e4trace.py run  --image P/I --t0 UNIX --seconds S --out FILE.jsonl  the trace, from t0
  e4trace.py plan --seconds S                                        no cluster: print what the trace does

Operations, on 4 MiB RBD objects:
  overwrite  64 KiB, aligned, inside a live object; position Zipf (theta 0.99) over the image, scattered
  delete     discard of one whole live object, uniform (RBD deletes the RADOS object)
  write      4 MiB into an object that is not live, right after each delete, so live bytes stay constant
Every 10 s FILE gets one line: operations done, bytes, the largest lateness, errors. The last line has "end".
"""
import argparse
import bisect
import json
import os
import random
import sys
import threading
import time

OBJ, BLK = 4 << 20, 64 << 10
PER = OBJ // BLK


class Trace:
    def __init__(self, a):
        self.nobj = a.size_gib * (1 << 30) // OBJ
        self.rng = random.Random(a.seed)
        order = list(range(self.nobj))
        self.rng.shuffle(order)
        n = int(self.nobj * a.live)
        self.live, self.dead = order[:n], order[n:]
        self.pos = {o: i for i, o in enumerate(self.live)}
        self.ow, self.churn = a.overwrites, a.deletes
        blocks = self.nobj * PER
        self.scatter = list(range(blocks))
        self.rng.shuffle(self.scatter)
        self.cum, c = [], 0.0
        for i in range(1, blocks + 1):
            c += i ** -0.99
            self.cum.append(c)

    def overwrite(self):
        while True:
            b = self.scatter[min(bisect.bisect_left(self.cum, self.rng.random() * self.cum[-1]), len(self.cum) - 1)]
            if b // PER in self.pos:
                return ("overwrite", b * BLK, BLK)

    def replace(self):
        """delete a random live object; write the one that has been dead the longest"""
        i = self.rng.randrange(len(self.live))
        old, new = self.live[i], self.dead.pop(0)
        self.live[i] = new
        del self.pos[old]
        self.pos[new] = i
        self.dead.append(old)
        return ("delete", old * OBJ, OBJ), ("write", new * OBJ, OBJ)

    def ops(self, seconds):
        """(offset in seconds, kind, byte offset, length), in time order"""
        i = j = 1
        while True:
            to, tc = i / self.ow, j / self.churn
            if min(to, tc) > seconds:
                return
            if to <= tc:
                yield (to,) + self.overwrite()
                i += 1
            else:
                d, w = self.replace()
                yield (tc,) + d
                yield (tc,) + w
                j += 1


def open_image(spec, create=None):
    import rados
    import rbd
    pool, name = spec.split("/")
    c = rados.Rados(conffile="/etc/ceph/ceph.conf")
    c.connect()
    io = c.open_ioctx(pool)
    if create:
        rbd.RBD().create(io, name, create)
    return c, io, rbd.Image(io, name)


class Runner:
    """at most `depth` operations in flight"""
    def __init__(self, img, depth):
        self.img, self.sem, self.lock = img, threading.Semaphore(depth), threading.Lock()
        self.depth, self.ops, self.bytes, self.errors, self.late = depth, {}, {}, [], 0.0
        self.noise = os.urandom(OBJ + (1 << 20))

    def submit(self, kind, off, n, due=None):
        self.sem.acquire()

        def done(comp):
            rv = comp.get_return_value()
            with self.lock:
                if rv < 0:
                    self.errors.append([kind, off, rv])
                else:
                    self.ops[kind] = self.ops.get(kind, 0) + 1
                    self.bytes[kind] = self.bytes.get(kind, 0) + n
                if due is not None:
                    self.late = max(self.late, time.time() - due)
            self.sem.release()
        if kind == "delete":
            self.img.aio_discard(off, n, done)
        else:
            s = random.randrange(1 << 20)        # incompressible; the content is not part of the plan
            self.img.aio_write(self.noise[s:s + n], off, done)

    def drain(self):
        for _ in range(self.depth):
            self.sem.acquire()
        for _ in range(self.depth):
            self.sem.release()

    def take(self):
        with self.lock:
            r = {"ops": dict(self.ops), "bytes": dict(self.bytes), "errors": len(self.errors),
                 "error_sample": self.errors[:3], "max_late_s": round(self.late, 3)}
            self.late = 0.0
        return r


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["fill", "run", "plan"])
    ap.add_argument("--image")
    ap.add_argument("--size-gib", type=int, default=25)
    ap.add_argument("--live", type=float, default=0.8)
    ap.add_argument("--overwrites", type=float, default=4.0, help="per second")
    ap.add_argument("--deletes", type=float, default=0.05, help="per second, each with one 4 MiB write")
    ap.add_argument("--seed", type=int, default=4)
    ap.add_argument("--t0", type=float)
    ap.add_argument("--seconds", type=float)
    ap.add_argument("--out")
    a = ap.parse_args()
    tr = Trace(a)
    if a.cmd == "plan":
        n, last, uniq = {}, 0.0, {}
        for t, kind, off, ln in tr.ops(a.seconds):
            assert t >= last and off % ln == 0 and off + ln <= a.size_gib << 30
            last = t
            n[kind] = n.get(kind, 0) + 1
            if kind == "overwrite":
                for e in (300, 600, 1800):
                    uniq.setdefault(e, set()).add((int(t // e), off))
        assert len(tr.live) == len(tr.pos) == int(tr.nobj * a.live) and not set(tr.live) & set(tr.dead)
        print(json.dumps({"ops": n, "live_objects": len(tr.live),
                          "distinct_overwritten_blocks_per_epoch_sum": {e: len(s) for e, s in uniq.items()}}))
        return 0
    c, io, img = open_image(a.image, create=a.size_gib << 30 if a.cmd == "fill" else None)
    r = Runner(img, 16 if a.cmd == "fill" else 64)
    if a.cmd == "fill":
        for o in sorted(tr.live):
            r.submit("write", o * OBJ, OBJ)
        r.drain()
        img.flush()
        res = r.take()
        print(json.dumps(res))
        ok = not res["errors"]
    else:
        worst = 0.0
        with open(a.out, "a") as f:
            def line(**kw):
                nonlocal worst
                x = dict(r.take(), t=time.time(), **kw)
                worst = max(worst, x["max_late_s"])
                f.write(json.dumps(x) + "\n")
                f.flush()
            nxt = a.t0 + 10
            for t, kind, off, ln in tr.ops(a.seconds):
                due = a.t0 + t
                while time.time() < due:
                    time.sleep(min(0.5, max(0.0, due - time.time())))
                r.submit(kind, off, ln, due)
                if time.time() >= nxt:
                    line()
                    nxt += 10
            r.drain()
            img.flush()
            line(end=True, worst_late_s=worst, live_bytes=len(tr.live) * OBJ)
        ok = not r.errors
    img.close()
    io.close()
    c.shutdown()
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
