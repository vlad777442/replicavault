#!/usr/bin/env python3
"""g05 (pool deletion at scale): writer and checker.

  g05write.py write --pool P --count N --large L [--omap-every K]
      N small objects "s<i>" of 4 KiB and L large objects "l<i>" of 16 MiB, written
      with librados aio (64 in flight). Every K-th small object also gets 16 omap keys.
      Contents are a function of the name (content()), so a reader can verify any
      object it finds without a per-object client record. Prints {"objects", "bytes",
      "omap_objects", "seconds"}.
  g05write.py check --scan FILE --pool-id ID --count N --large L --holders FILE --mode retire|remove
      FILE: vault-scan.py --retired-only --pg-objects --pgids <the pool's PGs> --sample S
      of every OSD.
      retire: every holder has a retired collection of each of its PGs, the object counts
      over all retired collections equal 3 x (N + L), and every sampled object's data
      equals content(name). remove: no collection of the pool on any OSD.
"""
import argparse
import hashlib
import json
import os
import sys
import time

SMALL = 4096
LARGE = 16 << 20


def content(name, size):
    seed = hashlib.sha256(name.encode()).digest()
    block = seed * (4096 // len(seed))
    return (block * (size // len(block) + 1))[:size]


def cmd_write(a):
    import rados
    c = rados.Rados(conffile=os.environ["CEPH_CONF"])
    c.connect(timeout=30)
    io = c.open_ioctx(a.pool)
    t0 = time.time()
    names = [("s%d" % i, SMALL) for i in range(a.count)] + [("l%d" % i, LARGE) for i in range(a.large)]
    inflight = []
    errors = []
    nbytes = nomap = 0

    def cb(comp):
        if comp.get_return_value() < 0:
            errors.append(comp.get_return_value())

    for idx, (name, size) in enumerate(names):
        inflight.append(io.aio_write_full(name, content(name, size), oncomplete=cb))
        nbytes += size
        if name.startswith("s") and a.omap_every and idx % a.omap_every == 0:
            with rados.WriteOpCtx() as op:
                io.set_omap(op, tuple("k%02d" % k for k in range(16)), tuple(b"v" * 64 for _ in range(16)))
                inflight.append(io.operate_aio_write_op(op, name, oncomplete=cb))
            nomap += 1
        if len(inflight) >= 64:
            for comp in inflight:
                comp.wait_for_complete()
            inflight = []
    for comp in inflight:
        comp.wait_for_complete()
    io.close()
    c.shutdown()
    if errors:
        print(json.dumps({"error": "write failed", "codes": sorted(set(errors))[:5]}))
        sys.exit(1)
    print(json.dumps({"objects": len(names), "bytes": nbytes, "omap_objects": nomap,
                      "seconds": round(time.time() - t0, 1)}))


def cmd_check(a):
    holders = json.load(open(a.holders))      # {pgid: [osds]}
    colls = {}
    sampled = bad = 0
    examples = []
    pool_pgs = set(holders)
    for line in open(a.scan):
        r = json.loads(line)
        kind = r.get("kind")
        if kind == "retired_collection" and r.get("pgid") in pool_pgs:
            colls[(r["osd"], r["pgid"])] = r
        elif kind == "pg_collection" and r.get("pgid") in pool_pgs:
            colls[(r["osd"], r["pgid"])] = {"live": True}
        elif kind in ("retired_object", "pg_object") and r.get("pool") == a.pool_id:
            name = r["name"]
            size = LARGE if name.startswith("l") else SMALL
            sampled += 1
            if not r.get("read_ok") or r.get("data_sha256") != hashlib.sha256(content(name, size)).hexdigest():
                bad += 1
                if len(examples) < 5:
                    examples.append({"osd": r["osd"], "pgid": r["pgid"], "name": name})
    res = {"mode": a.mode, "sampled_objects": sampled, "sample_mismatch": bad, "examples": examples}
    if a.mode == "remove":
        res["pool_collections_left"] = len(colls)
        res["pass"] = not colls
    else:
        want = {(o, pg) for pg, acting in holders.items() for o in acting}
        retired = {k for k, v in colls.items() if "marker" in v}
        res["holder_pgs"] = len(want)
        res["retired"] = len(want & retired)
        res["missing_retired"] = sorted("%s@osd.%s" % (pg, o) for o, pg in want - retired)[:10]
        res["live_collections_left"] = sum(1 for v in colls.values() if v.get("live"))
        res["retired_objects"] = sum(colls[k].get("objects", 0) for k in retired)
        res["expected_objects"] = 3 * (a.count + a.large)
        res["pass"] = (want <= retired and res["retired_objects"] == res["expected_objects"]
                       and bad == 0 and sampled > 0 and res["live_collections_left"] == 0)
    print(json.dumps(res))
    sys.exit(0 if res["pass"] else 1)


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    w = sub.add_parser("write")
    w.add_argument("--pool", required=True)
    w.add_argument("--count", type=int, required=True)
    w.add_argument("--large", type=int, default=0)
    w.add_argument("--omap-every", type=int, default=100)
    k = sub.add_parser("check")
    k.add_argument("--scan", required=True)
    k.add_argument("--pool-id", type=int, required=True)
    k.add_argument("--count", type=int, required=True)
    k.add_argument("--large", type=int, default=0)
    k.add_argument("--holders", required=True)
    k.add_argument("--mode", choices=["retire", "remove"], required=True)
    a = ap.parse_args()
    cmd_write(a) if a.cmd == "write" else cmd_check(a)


if __name__ == "__main__":
    main()
