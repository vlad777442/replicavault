#!/usr/bin/env python3
"""r06 (crash mid-release): bulk writes with librados aio (64 in flight).

  r06ops.py write --pool P --prefix X --count N --size S
      N objects X<i> of S random bytes (write_full)
  r06ops.py overwrite --pool P --prefix X --count N --len L
      L random bytes at offset 0 of each X<i> (a plain write: one record per object
      and epoch on the retaining OSDs)
Prints {"objects", "bytes", "seconds"}. CEPH_CONF names the cluster.
"""
import argparse
import json
import os
import sys
import time


def run(a):
    import rados
    c = rados.Rados(conffile=os.environ["CEPH_CONF"])
    c.connect(timeout=30)
    io = c.open_ioctx(a.pool)
    t0 = time.time()
    n = len_ = 0
    inflight = []
    errors = []
    for i in range(a.count):
        name = "%s%d" % (a.prefix, i)
        if a.cmd == "write":
            data = os.urandom(a.size)
            comp = io.aio_write_full(name, data)
        else:
            data = os.urandom(a.len)
            comp = io.aio_write(name, data, 0)
        inflight.append((name, comp))
        n += 1
        len_ += len(data)
        if len(inflight) >= 64:
            nm, cp = inflight.pop(0)
            cp.wait_for_complete()
            if cp.get_return_value() < 0:
                errors.append(nm)
    for nm, cp in inflight:
        cp.wait_for_complete()
        if cp.get_return_value() < 0:
            errors.append(nm)
    io.close()
    c.shutdown()
    print(json.dumps({"objects": n, "bytes": len_, "seconds": round(time.time() - t0, 1),
                      "errors": errors[:20], "error_count": len(errors)}))
    return 0 if not errors else 1


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["write", "overwrite"])
    ap.add_argument("--pool", required=True)
    ap.add_argument("--prefix", required=True)
    ap.add_argument("--count", type=int, required=True)
    ap.add_argument("--size", type=int, default=16384)
    ap.add_argument("--len", type=int, default=4096)
    sys.exit(run(ap.parse_args()))
