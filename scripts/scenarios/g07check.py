#!/usr/bin/env python3
"""g07 offline extent check on one stopped OSD: no block of a retired object is on
the persisted free list (allocation-from-file mode; offline fsck does not compare
used blocks with the free list, BlueStore.cc:11487-11488; see z01check.py).

  g07check.py --data-path DIR --cot PATH --free-dump FILE --pgids P,...
For every object in each listed (retired) collection except pgmeta:
`ceph-objectstore-tool --pgid P <obj> dump`, and every physical extent of its blobs
against the free extents. Prints one JSON object; exit 0 iff no overlap and no error.
"""
import argparse
import json
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from z01check import INVALID, overlaps, parse_free_dump  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-path", required=True)
    ap.add_argument("--cot", required=True)
    ap.add_argument("--free-dump", required=True)
    ap.add_argument("--pgids", required=True)
    a = ap.parse_args()
    free, capacity, _au = parse_free_dump(a.free_dump)
    starts = [f[0] for f in free]
    res = {"pgids": 0, "objects": 0, "extents": 0, "bytes_allocated": 0, "free_overlap": [],
           "errors": [], "free_extents": len(free), "capacity": capacity}
    for pg in filter(None, a.pgids.split(",")):
        res["pgids"] += 1
        p = subprocess.run([a.cot, "--data-path", a.data_path, "--pgid", pg, "--op", "list"],
                           capture_output=True, text=True)
        if p.returncode != 0:
            res["errors"].append({"pgid": pg, "list_rc": p.returncode, "err": p.stderr[-300:]})
            continue
        for line in p.stdout.splitlines():
            try:
                spec = json.loads(line)
            except ValueError:
                continue
            if not spec[1].get("oid"):
                continue   # pgmeta
            d = subprocess.run([a.cot, "--data-path", a.data_path, "--pgid", pg, line, "dump"],
                               capture_output=True, text=True)
            try:
                onode = json.loads(d.stdout)["onode"]
            except (ValueError, KeyError) as ex:
                res["errors"].append({"pgid": pg, "obj": spec[1]["oid"], "error": str(ex)})
                continue
            res["objects"] += 1
            seen = set()
            for le in onode.get("extents", []):
                for pe in le["blob"]["extents"]:
                    off, ln = int(pe["offset"]), int(pe["length"])
                    if off >= INVALID or (off, ln) in seen:
                        continue
                    seen.add((off, ln))
                    res["extents"] += 1
                    res["bytes_allocated"] += ln
                    for fo, fl in overlaps(free, starts, off, ln):
                        res["free_overlap"].append({"pgid": pg, "obj": spec[1]["oid"],
                                                    "extent": [hex(off), hex(ln)], "free": [hex(fo), hex(fl)]})
    res["pass"] = not res["free_overlap"] and not res["errors"] and res["objects"] > 0
    print(json.dumps(res))
    sys.exit(0 if res["pass"] else 1)


if __name__ == "__main__":
    main()
