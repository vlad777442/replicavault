#!/usr/bin/env python3
"""Dry run of a policy change: which vault items of one stopped OSD's scan a candidate
policy makes due, that the current policy does not. Nothing is changed.

  rcdryrun.py --current FILE --candidate FILE --scan SCAN.jsonl [--pools P,...]
              [--kinds K,...] [--list OUT.jsonl]

SCAN: `vault-scan.py --retired --rv-clock --list-only` output (rc_scan). Expiry as in
rcexpiry.py (the same code: windows, roles, stray_lost, the chain rule, record holds),
against the scan's persisted high-water mark H. An item is "newly due" if its due time
under --candidate is <= H + --margin vault seconds (default 0) and under --current > H.

Prints one JSON object: newly due items by (pool, kind, role, stray_lost) with count and
bytes, and "expected": every newly due item is in --pools (if given) and of a kind in
--kinds (if given). The held-items totals per pool (current policy) are printed too, for
the space accounting. --list writes the newly due items' keys. Exit 0 iff expected.
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import rcexpiry  # noqa: E402

NS = rcexpiry.NS


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--current", required=True)
    ap.add_argument("--candidate", required=True)
    ap.add_argument("--scan", required=True)
    ap.add_argument("--pools", default="")
    ap.add_argument("--kinds", default="")
    ap.add_argument("--margin", type=int, default=0)
    ap.add_argument("--list")
    a = ap.parse_args()
    cur_p = rcexpiry.parse_policy(open(a.current).read())
    cand_p = rcexpiry.parse_policy(open(a.candidate).read())
    clock, items = rcexpiry.load(a.scan)
    if not clock or clock.get("missing") or "h" not in clock:
        print(json.dumps({"expected": False, "error": "no persisted vault clock"}))
        sys.exit(1)
    H, legacy = clock["h"], clock.get("legacy_vt", 0)
    cur = rcexpiry.build(items, cur_p, legacy)
    cand = rcexpiry.build(items, cand_p, legacy)
    pools = {int(p) for p in a.pools.split(",") if p}
    kinds = set(k for k in a.kinds.split(",") if k)
    lim = H + a.margin * NS
    res = {"h": H, "items": len(cur), "due_now_current": 0, "newly_due": 0, "newly_due_bytes": 0,
           "by": {}, "held_by_pool": {}, "unexpected": [], "expected": True}
    lst = open(a.list, "w") if a.list else None
    for key, it in cur.items():
        hp = res["held_by_pool"].setdefault(str(it["pool"]), [0, 0])
        hp[0] += 1
        hp[1] += it["size"]
        if it["due"] <= H:
            res["due_now_current"] += 1
            continue
        c = cand[key]
        if c["due"] > lim:
            continue
        res["newly_due"] += 1
        res["newly_due_bytes"] += it["size"]
        g = "%d:%s:%s:%s" % (it["pool"], it["kind"], it.get("role", ""), it.get("stray_lost", ""))
        b = res["by"].setdefault(g, [0, 0])
        b[0] += 1
        b[1] += it["size"]
        if (pools and it["pool"] not in pools) or (kinds and it["kind"] not in kinds):
            res["expected"] = False
            if len(res["unexpected"]) < 50:
                res["unexpected"].append({"key": list(key), "pool": it["pool"], "kind": it["kind"]})
        if lst:
            lst.write(json.dumps({"key": list(key), "pool": it["pool"], "kind": it["kind"],
                                  "size": it["size"], "due": c["due"]}) + "\n")
    if lst:
        lst.close()
    print(json.dumps(res))
    sys.exit(0 if res["expected"] else 1)


if __name__ == "__main__":
    main()
