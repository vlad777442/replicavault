#!/usr/bin/env python3
"""r07 (FULL cluster): client ops with FULL_TRY, so a FULL pool answers instead of
pausing the op (librados set_osdmap_full_try; the objecter otherwise holds writes
while the pool is full).

  r07ops.py OP --pool P --names a,b,... [--len L] [--timeout S]
    OP: rm          remove each object
        overwrite   L bytes at offset 0 (does not grow the object)
        append      append L bytes (grows it)
        create      write_full L bytes to a new object
        truncate    truncate to L bytes (shrinks it)
        zero        zero L bytes at offset 0
Prints {"op", "results": {name: return code}, "ok", "enospc", "other"}; each op is
given --timeout seconds (default 60; a timeout is reported as "timeout").

--flags (default try): try = FULL_TRY on every op (set_osdmap_full_try); force = per-op
LIBRADOS_OPERATION_FULL_FORCE only; forcetry = FULL_FORCE | FULL_TRY per op
(src/include/rados/librados.h:130-133, translated by librados_util.cc:51-54; the python
binding passes the flags through operate_aio_write_op). force and forcetry: overwrite and
rm only. A FULL_FORCE op is not held by the Objecter on a FULL pool (Objecter.h:1901-1905).
"""
import argparse
import json
import os
import sys


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("op", choices=["rm", "overwrite", "append", "create", "truncate", "zero"])
    ap.add_argument("--pool", required=True)
    ap.add_argument("--names", required=True)
    ap.add_argument("--len", type=int, default=65536)
    ap.add_argument("--timeout", type=int, default=60)
    ap.add_argument("--flags", choices=["try", "force", "forcetry"], default="try")
    a = ap.parse_args()
    import rados
    c = rados.Rados(conffile=os.environ["CEPH_CONF"])
    c.connect(timeout=30)
    io = c.open_ioctx(a.pool)
    FULL_TRY, FULL_FORCE = 64, 128
    opflags = {"try": 0, "force": FULL_FORCE, "forcetry": FULL_FORCE | FULL_TRY}[a.flags]
    if a.flags == "try":
        io.set_osdmap_full_try()
    elif a.op not in ("overwrite", "rm"):
        sys.exit("--flags %s: overwrite and rm only" % a.flags)
    res = {}
    comps = []
    wops = []
    for n in a.names.split(","):
        data = os.urandom(a.len)
        if opflags:
            op = io.create_write_op()
            if a.op == "rm":
                op.remove()
            else:
                op.write(data, 0)
            cp = io.operate_aio_write_op(op, n, flags=opflags)
            wops.append(op)
        elif a.op == "rm":
            cp = io.aio_remove(n)
        elif a.op == "overwrite":
            cp = io.aio_write(n, data, 0)
        elif a.op == "append":
            cp = io.aio_append(n, data)
        elif a.op in ("truncate", "zero"):
            op = io.create_write_op()
            if a.op == "truncate":
                op.truncate(a.len)
            else:
                # the v19.2.3 binding swaps WriteOp.zero's arguments (o04ops.zero_op):
                # zero(a, b) zeroes a bytes at offset b
                op.zero(a.len, 0)
            cp = io.operate_aio_write_op(op, n)
            wops.append(op)  # alive until completion
        else:
            cp = io.aio_write_full(n, data)
        comps.append((n, cp))
    import time
    t_end = time.time() + a.timeout
    for n, cp in comps:
        while not cp.is_complete() and time.time() < t_end:
            time.sleep(0.05)
        res[n] = cp.get_return_value() if cp.is_complete() else "timeout"
    out = {"op": a.op, "results": res,
           "ok": sum(1 for v in res.values() if v == 0),
           "enospc": sum(1 for v in res.values() if v in (-28, -122)),
           "other": sum(1 for v in res.values() if v not in (0, -28, -122))}
    print(json.dumps(out))
    sys.stdout.flush()
    # pending ops (timeouts) would hold a clean shutdown
    os._exit(0)


if __name__ == "__main__":
    sys.exit(main())
