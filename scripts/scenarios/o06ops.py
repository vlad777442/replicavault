#!/usr/bin/env python3
"""o06: an overwrite workload on a fixed set of objects, timed, for a mid-workload kill.

  o06ops.py <conf> <pool> <names-file> <seed> <epoch> <seconds> <oplog>

Until <seconds> have passed: pick an object, then write (4 KiB .. 1 MiB, half of them
unaligned), zero (4 KiB .. 256 KiB) or, rarely, truncate (shrink by up to a quarter).
Every op is logged with its completion time ("t"), so the kill can be placed against
the ops acknowledged before it. Prints {"ops", "first_t", "last_t", "sizes"}, sizes
being each object's logical size after the workload.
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


def main():
    conf, pool, names, seed, epoch, secs, oplog = sys.argv[1:8]
    names = [l.strip() for l in open(names) if l.strip()]
    rng = random.Random(int(seed))
    c = rados.Rados(conffile=conf)
    c.connect()
    io = c.open_ioctx(pool)
    sizes = {n: io.stat(n)[0] for n in names}
    end = time.time() + float(secs)
    n = 0
    first = last = None
    with open(oplog, "w") as log:
        while time.time() < end:
            name = rng.choice(names)
            size = sizes[name]
            k = rng.random()
            if k < 0.75 or size == 0:
                ln = rng.choice([4 * KiB, 16 * KiB, 64 * KiB, 256 * KiB, MiB])
                off = rng.randrange(0, max(1, size))
                if rng.random() < 0.5:
                    off -= off % (4 * KiB)
                else:
                    ln += rng.randrange(1, 4 * KiB)
                io.write(name, os.urandom(ln), off)
                rec = {"op": "write", "off": off, "len": ln}
                sizes[name] = max(size, off + ln)
            elif k < 0.95:
                off = rng.randrange(0, size)
                ln = min(rng.choice([4 * KiB, 64 * KiB, 256 * KiB]), size - off)
                with rados.WriteOpCtx() as op:
                    zero_op(op, off, ln)
                    io.operate_write_op(op, name)
                rec = {"op": "zero", "off": off, "len": ln}
            else:
                new = size - rng.randrange(0, size // 4 + 1)
                io.trunc(name, new)
                rec = {"op": "truncate", "off": new, "len": 0}
                sizes[name] = new
            t = time.time()
            first = first or t
            last = t
            log.write(json.dumps({"epoch": int(epoch), "name": name, "t": t, **rec}) + "\n")
            log.flush()
            n += 1
    io.close()
    c.shutdown()
    print(json.dumps({"ops": n, "first_t": first, "last_t": last, "sizes": sizes}))


if __name__ == "__main__":
    main()
