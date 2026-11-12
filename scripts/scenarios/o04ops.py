#!/usr/bin/env python3
"""o04/o05: a RADOS-level attacker with credentials, through librados.

  o04ops.py prepare <conf> <pool> <n> <seed>
      n objects "o04-<i>" of mixed sizes (1 KiB .. 4 MiB, log-uniform); a quarter are
      sparse (written at offsets, leaving holes); every object gets 2 user xattrs and
      a few omap keys. Prints {"objects", "bytes"}.
  o04ops.py attack <conf> <pool> <n> <seed> <epoch> <oplog> [--compressible]
      for each object a random sequence of 1-4 destructive ops: writefull (new size),
      write at offsets (512 B .. 1 MiB, some unaligned), truncate (shrink or extend),
      zero, remove, append; a second overwrite of an already-changed range on some;
      and on a tenth each, omap_clear and rmxattr (not retained: the known gap). Also
      creates n/10 new objects "o04-new-<i>" (restore: absent). Each data op is logged
      as {"epoch", "name", "op", "off", "len"}; omap_clear/rmxattr as op "omap"/"xattr".
      Prints counts and per-op latencies (p50/p99, ms).

Data is random (incompressible) unless --compressible: then each object's bytes are
a random 64-char hex string repeated (as z03), so bluestore_compression_mode=force
actually stores it compressed.
"""
import json
import os
import random
import sys
import time

import rados

KiB, MiB = 1024, 1 << 20


def zero_op(op, off, ln):
    """op.zero(off, ln), as intended. The v19.2.3 binding passes its arguments to
    rados_write_op_zero(op, offset, len) the wrong way round
    (src/pybind/rados/rados.pyx:1861-1873, src/include/rados/librados.h:3059), so
    WriteOp.zero(a, b) zeroes a bytes at offset b."""
    op.zero(ln, off)


def payload(rng, n, compressible):
    if compressible:
        s = os.urandom(32).hex().encode()
        return (s * (n // 64 + 1))[:n]
    return os.urandom(n)


def connect(conf, pool):
    c = rados.Rados(conffile=conf)
    c.connect()
    return c, c.open_ioctx(pool)


def prepare(conf, pool, n, seed, compressible=False):
    rng = random.Random(seed)
    c, io = connect(conf, pool)
    tot = 0
    for i in range(n):
        name = "o04-%d" % i
        size = int(2 ** rng.uniform(10, 22))
        if i % 4 == 3 and size >= 64 * KiB:
            # sparse: three pieces with holes between them
            for k in range(3):
                off = (size // 3) * k + rng.randrange(0, size // 6)
                ln = rng.randrange(4 * KiB, size // 6)
                io.write(name, payload(rng, ln, compressible), off)
                tot += ln
        else:
            io.write_full(name, payload(rng, size, compressible))
            tot += size
        io.set_xattr(name, "owner", b"user-%d" % i)
        io.set_xattr(name, "tag", os.urandom(16))
        with rados.WriteOpCtx() as op:
            io.set_omap(op, tuple("k%d" % j for j in range(4)), tuple(os.urandom(32) for _ in range(4)))
            io.operate_write_op(op, name)
    io.close()
    c.shutdown()
    print(json.dumps({"objects": n, "bytes": tot}))


def pct(v, p):
    if not v:
        return None
    v = sorted(v)
    return round(v[min(len(v) - 1, int(len(v) * p))], 3)


def attack(conf, pool, n, seed, epoch, oplog, compressible=False):
    rng = random.Random(seed * 7919 + epoch)
    c, io = connect(conf, pool)
    log = open(oplog, "w")
    lat = {}
    counts = {}

    def rec(name, op, off, ln):
        log.write(json.dumps({"epoch": epoch, "name": name, "op": op, "off": off, "len": ln}) + "\n")
        counts[op] = counts.get(op, 0) + 1

    def timed(kind, f, *a):
        t = time.time()
        r = f(*a)
        lat.setdefault(kind, []).append((time.time() - t) * 1000)
        return r

    for i in range(n):
        name = "o04-%d" % i
        try:
            size, _ = io.stat(name)
        except rados.ObjectNotFound:
            continue
        for _ in range(rng.randint(1, 4)):
            k = rng.random()
            if k < 0.15:
                ln = int(2 ** rng.uniform(10, 22))
                timed("writefull", io.write_full, name, payload(rng, ln, compressible))
                rec(name, "writefull", 0, ln)
                size = ln
            elif k < 0.55:
                ln = rng.choice([512, 4 * KiB, 4 * KiB, 16 * KiB, 64 * KiB, 300 * KiB, MiB])
                if rng.random() < 0.3:
                    ln += rng.randrange(1, 4 * KiB)
                off = rng.randrange(0, max(1, size)) if size else 0
                if rng.random() < 0.5:
                    off -= off % (4 * KiB)
                timed("write", io.write, name, payload(rng, ln, compressible), off)
                rec(name, "write", off, ln)
                size = max(size, off + ln)
                if rng.random() < 0.3:
                    # a second overwrite of a range changed already (retained once)
                    timed("write", io.write, name, payload(rng, ln // 2 or 1, compressible), off)
                    rec(name, "write", off, ln // 2 or 1)
            elif k < 0.7:
                new = rng.randrange(0, max(1, size)) if rng.random() < 0.8 else size + rng.randrange(1, MiB)
                timed("truncate", io.trunc, name, new)
                rec(name, "truncate", new, 0)
                size = new
            elif k < 0.85:
                off = rng.randrange(0, max(1, size))
                ln = rng.choice([1000, 4 * KiB, 64 * KiB, 512 * KiB])
                with rados.WriteOpCtx() as op:
                    zero_op(op, off, ln)
                    timed("zero", io.operate_write_op, op, name)
                rec(name, "zero", off, ln)   # owrun.py clips it to the epoch-start data
            elif k < 0.92:
                ln = rng.choice([4 * KiB, 100 * KiB])
                timed("append", io.append, name, payload(rng, ln, compressible))
                rec(name, "write", size, ln)
                size += ln
            else:
                timed("remove", io.remove_object, name)
                rec(name, "remove", 0, 0)
                break
        else:
            if i % 10 == 0:
                with rados.WriteOpCtx() as op:
                    io.clear_omap(op)
                    io.operate_write_op(op, name)
                rec(name, "omap", 0, 0)
                io.rm_xattr(name, "tag")
                rec(name, "xattr", 0, 0)
    for i in range(max(1, n // 10)):
        name = "o04-new-%d" % i
        ln = int(2 ** rng.uniform(10, 20))
        timed("write", io.write_full, name, payload(rng, ln, compressible))
        rec(name, "create", 0, ln)
    log.close()
    io.close()
    c.shutdown()
    print(json.dumps({"ops": counts,
                      "latency_ms": {k: {"n": len(v), "p50": pct(v, 0.5), "p99": pct(v, 0.99)}
                                     for k, v in lat.items()}}))


if __name__ == "__main__":
    cmd = sys.argv[1]
    comp = "--compressible" in sys.argv
    a = [x for x in sys.argv[2:] if x != "--compressible"]
    if cmd == "prepare":
        prepare(a[0], a[1], int(a[2]), int(a[3]), comp)
    else:
        attack(a[0], a[1], int(a[2]), int(a[3]), int(a[4]), a[5], comp)
