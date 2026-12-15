#!/usr/bin/env python3
"""One a45-revalidate.sh trial, checked from the client, independently of the attacks' own checks:
A4: exactly T's objects are gone from the pool's listing (against the writer's manifest);
A5: 10 v2 objects recorded, none of them reads back with its v2 checksum.
    a45-trial-check.py <dir> <trial> <A4 pool> <A5 pool>      writes <dir>/trial-<trial>.json"""
import hashlib
import json
import sys

import rados

d, i, p4, p5 = sys.argv[1:]


def notes(j):
    return {k: v for s in j["steps"] if isinstance(s.get("note"), dict) for k, v in s["note"].items()}


a4 = json.load(open("%s/a4-%s.json" % (d, i)))
a5 = json.load(open("%s/a5-%s.json" % (d, i)))
n4, n5 = notes(a4), notes(a5)
c = rados.Rados(conffile="/etc/ceph/ceph.conf")
c.connect()
r = {"trial": int(i)}
m4 = json.load(open("%s/M-%s-%s.json" % (d, i, p4)))["items"]
io = c.open_ioctx(p4)
live = {o.key for o in io.list_objects()}
io.close()
gone = set(m4) - live
r["a4"] = {"error": a4["error"], "target": n4.get("target"), "objects_in_T": n4.get("objects"), "gone": len(gone),
           "independent_ok": a4["error"] is None and 0 < len(gone) == n4.get("objects")}
v2 = n5.get("v2") or {}
io = c.open_ioctx(p5)
surv = []
for n, h in v2.items():
    try:
        if hashlib.sha256(io.read(n, 1 << 20)).hexdigest() == h:
            surv.append(n)
    except rados.ObjectNotFound:
        pass
io.close()
c.shutdown()
r["a5"] = {"error": a5["error"], "target": n5.get("target"), "A": n5.get("A"), "extra_down": n5.get("extra_down"),
           "unfound": n5.get("unfound"), "v2": len(v2), "v2_survived": len(surv),
           "timeouts": [s["note"]["timeout"] for s in a5["steps"]
                        if isinstance(s.get("note"), dict) and "timeout" in s["note"]],
           "independent_ok": a5["error"] is None and len(v2) == 10 and not surv}
json.dump(r, open("%s/trial-%s.json" % (d, i), "w"), indent=1)
print("TRIAL", i, "A4", "OK" if r["a4"]["independent_ok"] else "FAIL", r["a4"],
      "| A5", "OK" if r["a5"]["independent_ok"] else "FAIL", r["a5"])
