#!/usr/bin/env python3
"""Pool-deletion scenarios (g01-g04, g07): client workload and checks.

  gpool.py write --pool P --prefix X --count N --seed S --out FILE [--max-size B]
               [--small-only] [--snapshots K --overwrite FRAC]
      Write N objects into pool P: sizes 4 KiB to 16 MiB (mostly small), ~30 % with
      1-3 user xattrs, ~20 % with omap (1-64 keys; ~1 % with 1,000), ~5 % with an omap
      header, ~10 % in namespace "gns", ~5 % with a locator key. Prints nothing; FILE
      gets one JSON line per object version a deleted pool must still hold:
        {"name", "ns", "key", "pgid", "snap", "size", "data_sha256", "xattrs_sha256",
         "omap_sha256"}
      snap is "head" for the current content. With --snapshots K (g04): after the
      initial write, K times: take a pool snapshot, then overwrite a random FRAC of
      the objects in place (one partial write, so heads and clones share blobs).
      Every content an object had at some snapshot is recorded with
      snap = "@<snapid>" (the snapshot that holds it); the checker accepts it in
      any retired object of that name (a clone covering that snapshot, or the head
      if the object was never overwritten after it).

  gpool.py holders                 (stdin: `ceph pg ls-by-pool P -f json`)
      -> {"<pgid>": [acting osds]}

  gpool.py check --client FILE --scan FILE --holders FILE --pool-id ID
                 --pool-name NAME --mode retire|remove [--extra-holders JSON]
      retire (pgd build): every object version in FILE has, on every holder of
      its PG, an object in that holder's retired collection with the same
      name/ns/key and equal data, xattr and omap digests that read back without
      error; every holder has a retired collection for each of its PGs, with a
      marker naming the pool id, pool name and reason=pool_delete.
      remove (vanilla): no OSD has any collection of the pool, retired or not.
      Prints one JSON object; exit 0 iff it passes.
"""
import argparse
import collections
import json
import os
import random
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import pgmap  # noqa: E402
import rvdigest  # noqa: E402

SIZES = [(0.55, 4096, 65536), (0.30, 65536, 1 << 20), (0.13, 1 << 20, 4 << 20), (0.02, 16 << 20, 16 << 20)]


def pick_size(rng, small_only, max_size):
    if small_only:
        return rng.randint(4096, 65536)
    x = rng.random()
    for p, lo, hi in SIZES:
        if x < p:
            return min(rng.randint(lo, hi), max_size)
        x -= p
    return min(16 << 20, max_size)


def rados_cli(pool, ns, key, *args):
    cmd = [os.path.join(os.environ["CEPH_BUILD"], "bin", "rados"), "-c", os.environ["CEPH_CONF"],
           "-p", pool, "-N", ns]
    if key:
        cmd += ["--object-locator", key]
    subprocess.run(cmd + list(args), check=True, capture_output=True)


def cmd_write(a):
    import rados
    rng = random.Random(a.seed)
    c = rados.Rados(conffile=os.environ["CEPH_CONF"])
    c.connect(timeout=30)
    pool_id = c.pool_lookup(a.pool)
    pg_num = int(json.loads(subprocess.run(
        [os.path.join(os.environ["CEPH_BUILD"], "bin", "ceph"), "-c", os.environ["CEPH_CONF"],
         "osd", "pool", "get", a.pool, "pg_num", "-f", "json"],
        check=True, capture_output=True, text=True).stdout)["pg_num"])
    specs = []
    for i in range(a.count):
        name = "%s-%d" % (a.prefix, i)
        ns = "gns" if rng.random() < 0.10 else ""
        key = ("%s-loc%d" % (a.prefix, i % 7)) if rng.random() < 0.05 else ""
        xattrs = {}
        if rng.random() < 0.30:
            for j in range(rng.randint(1, 3)):
                xattrs["ux%d" % j] = rng.randbytes(rng.randint(1, 200))
        omap = {}
        if rng.random() < 0.20:
            n = 1000 if rng.random() < 0.05 else rng.randint(1, 64)
            omap = {"k%05d" % j: rng.randbytes(rng.randint(0, 100)) for j in range(n)}
        header = ("hdr-%s-%d" % (a.prefix, i)).encode() if rng.random() < 0.05 else b""
        specs.append({"name": name, "ns": ns, "key": key,
                      "size": pick_size(rng, a.small_only, a.max_size),
                      "seed": rng.getrandbits(64), "xattrs": xattrs, "omap": omap, "header": header})

    content = {}

    def put(s):
        io = c.open_ioctx(a.pool)
        io.set_namespace(s["ns"])
        io.set_locator_key(s["key"])
        data = random.Random(s["seed"]).randbytes(s["size"])
        io.write_full(s["name"], data)
        for k, v in s["xattrs"].items():
            io.set_xattr(s["name"], k, v)
        if s["omap"]:
            with rados.WriteOpCtx() as op:
                io.set_omap(op, tuple(s["omap"]), tuple(s["omap"].values()))
                io.operate_write_op(op, s["name"])
        if s["header"]:
            rados_cli(a.pool, s["ns"], s["key"], "setomapheader", s["name"], s["header"].decode())
        io.close()
        if a.snapshots:
            content[s["name"]] = bytearray(data)
        return rvdigest.data_sha256(data)

    with ThreadPoolExecutor(16) as ex:
        shas = list(ex.map(put, specs))

    def rec(s, snap, sha, size):
        return {"name": s["name"], "ns": s["ns"], "key": s["key"],
                "pgid": pgmap.pg_of(pool_id, pg_num, s["key"] or s["name"], s["ns"]),
                "snap": snap, "size": size, "data_sha256": sha,
                "xattrs_sha256": rvdigest.xattrs_sha256(s["xattrs"]),
                "omap_sha256": rvdigest.omap_sha256(s["header"], s["omap"])}

    out = open(a.out, "w")
    if a.snapshots:
        io = c.open_ioctx(a.pool)
        for k in range(1, a.snapshots + 1):
            sname = "%s-snap%d" % (a.prefix, k)
            io.create_snap(sname)
            snapid = io.lookup_snap(sname).snap_id
            # the content every object has at this snapshot
            for s in specs:
                d = content[s["name"]]
                out.write(json.dumps(rec(s, "@%x" % snapid, rvdigest.data_sha256(bytes(d)), len(d))) + "\n")
            for s in rng.sample(specs, int(len(specs) * a.overwrite)):
                d = content[s["name"]]
                off = rng.randrange(0, max(1, len(d)))
                ln = min(rng.randint(1, 65536), len(d) - off) or 1
                patch = rng.randbytes(ln)
                io.set_namespace(s["ns"])
                io.set_locator_key(s["key"])
                io.write(s["name"], patch, off)
                d[off:off + ln] = patch
        io.close()
        for s in specs:
            d = bytes(content[s["name"]])
            out.write(json.dumps(rec(s, "head", rvdigest.data_sha256(d), len(d))) + "\n")
    else:
        for s, sha in zip(specs, shas):
            out.write(json.dumps(rec(s, "head", sha, s["size"])) + "\n")
    out.close()
    c.shutdown()


def cmd_holders(_a):
    d = json.load(sys.stdin)
    print(json.dumps({p["pgid"]: p["acting"] for p in d.get("pg_stats", d)}))


def cmd_check(a):
    client = [json.loads(l) for l in open(a.client) if l.strip()]
    holders = json.load(open(a.holders))
    for pg, extra in json.loads(a.extra_holders or "{}").items():
        holders[pg] = sorted(set(holders.get(pg, [])) | set(extra))
    scan = [json.loads(l) for l in open(a.scan) if l.strip()]
    pgids = set(holders)
    colls = {(r["osd"], r["pgid"]): r for r in scan if r.get("kind") == "retired_collection"
             and r["pgid"] in pgids}
    unretired = [(r["osd"], r["pgid"]) for r in scan if r.get("kind") == "pg_collection"
                 and r["pgid"] in pgids]
    objs = collections.defaultdict(list)   # (osd, pgid, ns, key, name) -> [scan records]
    for r in scan:
        if r.get("kind") == "retired_object" and r["pgid"] in pgids:
            objs[(r["osd"], r["pgid"], r["nspace"], r["key"], r["name"])].append(r)
    res = {"mode": a.mode, "objects": len({(c["name"], c["ns"]) for c in client}),
           "versions": len(client), "pgs": len(pgids),
           "holder_pgs": sum(len(v) for v in holders.values()),
           "retired_collections": len(colls), "unretired_collections": len(unretired)}
    if a.mode == "remove":
        res["pass"] = not colls and not unretired
        print(json.dumps(res))
        return res["pass"]

    missing_coll, bad_marker = [], []
    for pg, osds in holders.items():
        for o in osds:
            m = colls.get((o, pg))
            if m is None:
                missing_coll.append([o, pg])
                continue
            mk = m["marker"]
            if (mk.get("pool") != str(a.pool_id) or mk.get("pool_name_decoded") != a.pool_name
                    or mk.get("reason") != "pool_delete" or mk.get("path") != "pgremove"):
                bad_marker.append([o, pg, mk])
    missing, mismatch, unreadable = [], [], []
    checked = 0
    for c in client:
        for o in holders.get(c["pgid"], []):
            cands = objs.get((o, c["pgid"], c["ns"], c["key"], c["name"]), [])
            if c["snap"] == "head":
                cands = [r for r in cands if r["snap"] == "head"]
            if not cands:
                missing.append([o, c["pgid"], c["ns"], c["name"], c["snap"]])
                continue
            checked += 1
            if not all(r["read_ok"] for r in cands):
                unreadable.append([o, c["name"], c["snap"]])
            if not any(r.get("data_sha256") == c["data_sha256"] and
                       r.get("xattrs_sha256") == c["xattrs_sha256"] and
                       r.get("omap_sha256") == c["omap_sha256"] for r in cands):
                mismatch.append([o, c["name"], c["snap"]])
    loops = collections.Counter(m["marker"].get("loop") for m in colls.values())
    res.update(entries_checked=checked, missing_collections=missing_coll[:50],
               n_missing_collections=len(missing_coll), bad_markers=bad_marker[:20],
               missing=missing[:50], n_missing=len(missing), mismatch=mismatch[:50],
               n_mismatch=len(mismatch), unreadable=unreadable[:50],
               retired_loops=dict(loops),
               retired_objects=sum(len(v) for v in objs.values()),
               unexpected_unretired=unretired[:50])
    res["pass"] = not (missing_coll or bad_marker or missing or mismatch or unreadable or unretired)
    print(json.dumps(res))
    return res["pass"]


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    w = sub.add_parser("write")
    w.add_argument("--pool", required=True)
    w.add_argument("--prefix", required=True)
    w.add_argument("--count", type=int, required=True)
    w.add_argument("--seed", type=int, default=1)
    w.add_argument("--out", required=True)
    w.add_argument("--max-size", type=int, default=16 << 20)
    w.add_argument("--small-only", action="store_true")
    w.add_argument("--snapshots", type=int, default=0)
    w.add_argument("--overwrite", type=float, default=0.25)
    sub.add_parser("holders")
    k = sub.add_parser("check")
    k.add_argument("--client", required=True)
    k.add_argument("--scan", required=True)
    k.add_argument("--holders", required=True)
    k.add_argument("--pool-id", type=int, required=True)
    k.add_argument("--pool-name", required=True)
    k.add_argument("--mode", choices=["retire", "remove"], required=True)
    k.add_argument("--extra-holders")
    a = ap.parse_args()
    if a.cmd == "write":
        cmd_write(a)
    elif a.cmd == "holders":
        cmd_holders(a)
    else:
        sys.exit(0 if cmd_check(a) else 1)


if __name__ == "__main__":
    main()
