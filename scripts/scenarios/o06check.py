#!/usr/bin/env python3
"""o06 offline check on one stopped OSD: no retained extent is on the persisted free list.

For every retention record (rvow1_*, meta collection, namespace replicavault) of pool
P on this OSD (all epochs, so earlier runs' records are checked again after every
crash and fill): `ceph-objectstore-tool dump` (BlueStore::dump_onode faults in the
whole extent map) gives its physical extents; none may overlap a free extent of the
persisted allocator (`ceph-bluestore-tool free-dump`). In allocation-from-file mode
offline fsck does not compare used blocks with the free list (BlueStore.cc:11487-11488,
z01check.py), so this is the direct check. Also sums each record's allocated bytes
(a disk measurement of the footprint that owrestore.py rounds from the omap ranges).

  o06check.py --osd N --data-path DIR --cot PATH --free-dump FILE --pool P
Prints one JSON object; exit 0 iff no overlap and no dump error.
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import z01check  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--osd", required=True)
    ap.add_argument("--data-path", required=True)
    ap.add_argument("--cot", required=True)
    ap.add_argument("--free-dump", required=True)
    ap.add_argument("--pool", type=int, required=True)
    a = ap.parse_args()
    free, capacity, au = z01check.parse_free_dump(a.free_dump)
    starts = [f[0] for f in free]
    rc, out = z01check.cot(a, "--op", "meta-list")
    specs = []
    for line in out.splitlines():
        try:
            j = json.loads(line)
        except ValueError:
            continue
        o = j[1]
        if o.get("namespace") == "replicavault" and o["oid"].startswith("rvow1_") \
                and o["oid"].split("_")[2] == str(a.pool):
            specs.append((o["oid"], line))
    res = {"osd": int(a.osd), "records": len(specs), "free_overlap": [], "dump_errors": [],
           "allocated": 0, "free_extents": len(free), "free_bytes": sum(l for _, l in free),
           "capacity": capacity, "per_epoch_allocated": {}}
    for v, spec in specs:
        rc, d = z01check.cot(a, "--pgid", "meta", spec, "dump")
        try:
            onode = json.loads(d)["onode"]
        except (ValueError, KeyError) as ex:
            res["dump_errors"].append({"vname": v, "error": str(ex)})
            continue
        seen = set()
        ep = v.split("_")[1]
        for le in onode.get("extents", []):
            for pe in le["blob"]["extents"]:
                off, ln = int(pe["offset"]), int(pe["length"])
                if off >= z01check.INVALID or (off, ln) in seen:
                    continue
                seen.add((off, ln))
                res["allocated"] += ln
                res["per_epoch_allocated"][ep] = res["per_epoch_allocated"].get(ep, 0) + ln
                for fo, fl in z01check.overlaps(free, starts, off, ln):
                    res["free_overlap"].append({"vname": v, "extent": [hex(off), hex(ln)],
                                                "free": [hex(fo), hex(fl)]})
    res["pass"] = not (res["free_overlap"] or res["dump_errors"])
    print(json.dumps(res))
    sys.exit(0 if res["pass"] else 1)


if __name__ == "__main__":
    main()
