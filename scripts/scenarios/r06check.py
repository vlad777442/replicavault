#!/usr/bin/env python3
"""r06 offline check on one stopped OSD: no retained or live extent is on the
persisted free list (after the allocation rebuild and the fill).

  r06check.py --osd N --data-path DIR --cot PATH --free-dump FILE --scan SCAN.jsonl
              --live-pools P,... [--sample K]

- every vault item the scan lists (vault-scan.py: rv1_*/rvow1_* entries of the scanned
  pools, and the objects of retired collections), and
- up to K live objects (default 50) of each pool in --live-pools, chosen evenly by name,
get `ceph-objectstore-tool dump` (BlueStore::dump_onode faults in the whole extent
map); none of their physical extents may overlap a free extent of the persisted
allocator (`ceph-bluestore-tool free-dump`). The same direct check as z01check.py and
o06check.py: in allocation-from-file mode offline fsck does not compare used blocks
with the free list (BlueStore.cc:11487-11488). Prints one JSON object; exit 0 iff no
overlap and no dump error.
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import z01check  # noqa: E402


def extents(a, pgid, spec):
    rc, d = z01check.cot(a, "--pgid", pgid, spec, "dump")
    onode = json.loads(d)["onode"]
    seen = set()
    for le in onode.get("extents", []):
        for pe in le["blob"]["extents"]:
            off, ln = int(pe["offset"]), int(pe["length"])
            if off < z01check.INVALID and (off, ln) not in seen:
                seen.add((off, ln))
                yield off, ln


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--osd", required=True)
    ap.add_argument("--data-path", required=True)
    ap.add_argument("--cot", required=True)
    ap.add_argument("--free-dump", required=True)
    ap.add_argument("--scan", required=True)
    ap.add_argument("--live-pools", default="")
    ap.add_argument("--sample", type=int, default=50)
    a = ap.parse_args()
    free, capacity, au = z01check.parse_free_dump(a.free_dump)
    starts = [f[0] for f in free]
    live = {int(p) for p in a.live_pools.split(",") if p}

    want_v, want_r = set(), set()
    for l in open(a.scan):
        x = json.loads(l)
        k = x.get("kind")
        if k is None and "vname" in x and not x["vname"].startswith("rvctl_"):
            want_v.add(x["vname"])
        elif k == "retired_object":
            want_r.add((x["pgid"], x["name"]))

    # the meta collection is not in `--op list`; its objects come from `--op meta-list`
    todo, per_live = [], {}
    rc, out = z01check.cot(a, "--op", "meta-list")
    for line in out.splitlines():
        try:
            o = json.loads(line)
            o = o[1] if isinstance(o, list) else o
        except (ValueError, IndexError):
            continue
        if o.get("namespace") == "replicavault" and o.get("oid") in want_v:
            todo.append(("vault", "meta", line, o["oid"]))
    rc, out = z01check.cot(a, "--op", "list")
    for line in out.splitlines():
        try:
            pgid, o = json.loads(line)
        except ValueError:
            continue
        spec = json.dumps(o, separators=(",", ":"))
        if pgid == "meta":
            if o.get("namespace") == "replicavault" and o["oid"] in want_v:
                todo.append(("vault", pgid, spec, o["oid"]))
        elif (pgid.split("_")[0], o["oid"]) in want_r or (pgid, o["oid"]) in want_r:
            todo.append(("retired", pgid, spec, o["oid"]))
        elif o.get("pool") in live and o["oid"] and o.get("snapid", -2) == -2:
            per_live.setdefault(o["pool"], []).append(("live", pgid, spec, o["oid"]))
    for p, lst in per_live.items():
        lst.sort(key=lambda t: t[3])
        step = max(1, len(lst) // max(1, a.sample))
        todo.extend(lst[::step][:a.sample])

    res = {"osd": int(a.osd), "checked": {}, "free_overlap": [], "dump_errors": [],
           "vault_items_in_scan": len(want_v) + len(want_r), "allocated": 0,
           "free_extents": len(free), "free_bytes": sum(l for _, l in free), "capacity": capacity}
    found = {"vault": set(), "retired": set()}
    for kind, pgid, spec, name in todo:
        res["checked"][kind] = res["checked"].get(kind, 0) + 1
        if kind in found:
            found[kind].add(name)
        try:
            for off, ln in extents(a, pgid, spec):
                res["allocated"] += ln
                for fo, fl in z01check.overlaps(free, starts, off, ln):
                    res["free_overlap"].append({"kind": kind, "pgid": pgid, "name": name,
                                                "extent": [hex(off), hex(ln)],
                                                "free": [hex(fo), hex(fl)]})
        except (ValueError, KeyError) as ex:
            res["dump_errors"].append({"kind": kind, "name": name, "error": str(ex)})
    res["not_found"] = len(want_v - found["vault"]) + len({n for _, n in want_r} - found["retired"])
    res["free_overlap"] = res["free_overlap"][:50]
    res["pass"] = not (res["free_overlap"] or res["dump_errors"] or res["not_found"])
    print(json.dumps(res))
    sys.exit(0 if res["pass"] else 1)


if __name__ == "__main__":
    main()
