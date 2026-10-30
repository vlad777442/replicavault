#!/usr/bin/env python3
"""g06b (cost of stray retention): check and account the vault entries a rebalance leaves.

  g06bcheck.py --client FILE --scan FILE --live FILE --pool-id ID --since SEC
               --acting PHASE=FILE [--acting PHASE=FILE ...] --mode vanilla|pgd

--client: gpool.py write output (one line per object, with data/xattr/omap digests).
--scan: vault-scan.py --vault-digests output of every OSD.
--live: g06check.py live output (librados read-back after the run).
--acting: per phase, `ceph pg ls-by-pool P -f json` taken when that phase was clean, in
order (e.g. before, out, in). A PG's strays in the step from phase k to k+1 are the OSDs in
acting[k] but not in acting[k+1]: on the pgd build each must hold, for every object of the
PG, a vault entry with rv.reason=stray, rv.pool=ID, rv.osd=that OSD, the object's identity,
read back cleanly, and data, xattr and omap digests equal to the client's. The bytes the
step moved are, per PG, the PG's client bytes times the OSDs in acting[k+1] but not in
acting[k].

Prints one JSON object; exit 0 iff it passes (vanilla: the live read-back matches and no
vault entry of the pool exists; pgd: that, and every expected entry is present and intact).
"""
import argparse
import collections
import json
import sys


def load(path):
    with open(path) as f:
        return [json.loads(line) for line in f if line.strip()]


def acting_of(path):
    return {p["pgid"]: p["acting"] for p in json.load(open(path))["pg_stats"]}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--client", required=True)
    ap.add_argument("--scan", required=True)
    ap.add_argument("--live", required=True)
    ap.add_argument("--pool-id", type=int, required=True)
    ap.add_argument("--since", type=float, required=True)
    ap.add_argument("--acting", action="append", required=True)
    ap.add_argument("--mode", choices=["vanilla", "pgd"], required=True)
    a = ap.parse_args()

    client = load(a.client)
    by_pg = collections.defaultdict(list)
    for o in client:
        by_pg[o["pgid"]].append(o)
    phases = []
    for spec in a.acting:
        name, path = spec.split("=", 1)
        phases.append((name, acting_of(path)))

    scan = [r for r in load(a.scan) if "vname" in r]
    pool_entries = [r for r in scan if r["rv"].get("rv.pool") == str(a.pool_id)]
    # entries of other pools staged during this run (vname <sec> field), e.g. .mgr strays
    other = collections.Counter()
    for r in scan:
        if r["rv"].get("rv.reason") != "stray" or r["rv"].get("rv.pool") == str(a.pool_id):
            continue
        if float(r["vname"].split("_")[4]) >= a.since:
            other[r["rv"].get("rv.pool")] += 1
    index = collections.defaultdict(list)   # (osd, ns, key, name) -> entries
    for r in pool_entries:
        rv = r["rv"]
        index[(int(rv.get("rv.osd", -1)), rv.get("rv.nspace", ""), rv.get("rv.key", ""),
               rv.get("rv.oid", ""))].append(r)

    res = {"pool_id": a.pool_id, "objects": len(client),
           "client_bytes": sum(o["size"] for o in client),
           "pool_vault_entries": len(pool_entries),
           "pool_vault_entries_by_reason": dict(collections.Counter(r["rv"].get("rv.reason", "-") for r in pool_entries)),
           "other_pool_stray_entries_this_run": dict(other), "steps": []}

    used = set()
    ok = True
    for (pa, aa), (pb, ab) in zip(phases, phases[1:]):
        step = {"step": f"{pa}->{pb}", "pgs_moved": 0, "moved_bytes": 0, "moved_objects": 0,
                "expected_entries": 0, "found_intact": 0, "missing": 0, "bad": 0,
                "vault_bytes": 0, "vault_entries": 0, "modes": collections.Counter(),
                "omap_keys": 0, "stray_osds": collections.Counter(), "examples": []}
        for pgid, objs in by_pg.items():
            before, after = aa.get(pgid, []), ab.get(pgid, [])
            gone = [o for o in before if o not in after]
            new = [o for o in after if o not in before]
            if not gone and not new:
                continue
            step["pgs_moved"] += 1
            pg_bytes = sum(o["size"] for o in objs)
            step["moved_bytes"] += pg_bytes * len(new)
            step["moved_objects"] += len(objs) * len(new)
            for osd in gone:
                step["stray_osds"][str(osd)] += 1
                for o in objs:
                    step["expected_entries"] += 1
                    cands = [e for e in index.get((osd, o["ns"], o["key"], o["name"]), [])
                             if id(e) not in used and e["rv"].get("rv.reason") == "stray"]
                    good = [e for e in cands
                            if e.get("read_ok") and e.get("data_sha256") == o["data_sha256"]
                            and e.get("xattrs_sha256") == o["xattrs_sha256"]
                            and e.get("omap_sha256") == o["omap_sha256"]]
                    if good:
                        e = good[0]
                        used.add(id(e))
                        step["found_intact"] += 1
                        step["vault_entries"] += 1
                        step["vault_bytes"] += int(e["rv"].get("rv.size", 0))
                        step["modes"][e["rv"].get("rv.mode", "?")] += 1
                        step["omap_keys"] += e.get("omap_keys", 0)
                    elif cands:
                        step["bad"] += 1
                        if len(step["examples"]) < 5:
                            step["examples"].append({"osd": osd, "name": o["name"], "why": "digest mismatch",
                                                     "entry": cands[0]["vname"]})
                    else:
                        step["missing"] += 1
                        if len(step["examples"]) < 5:
                            step["examples"].append({"osd": osd, "pgid": pgid, "name": o["name"], "why": "no entry"})
        step["vault_fraction_of_moved_bytes"] = (round(step["vault_bytes"] / step["moved_bytes"], 4)
                                                 if step["moved_bytes"] else None)
        step["modes"] = dict(step["modes"])
        step["stray_osds"] = dict(step["stray_osds"])
        if a.mode == "pgd" and (step["missing"] or step["bad"]):
            ok = False
        res["steps"].append(step)

    unexpected = [r for r in pool_entries if id(r) not in used]
    res["unexpected_pool_entries"] = len(unexpected)
    res["unexpected_examples"] = [{"vname": r["vname"], "osd": r["osd"], "reason": r["rv"].get("rv.reason")}
                                  for r in unexpected[:5]]
    if a.mode == "vanilla" and pool_entries:
        ok = False

    live = load(a.live)
    want = {(o["ns"], o["name"]): o["data_sha256"] for o in client}
    live_ok = sum(1 for r in live if want.get((r["ns"], r["name"])) == r.get("data_sha256"))
    res["live_read_ok"] = live_ok
    res["live_read_total"] = len(want)
    if live_ok != len(want):
        ok = False
    res["pass"] = ok
    print(json.dumps(res))
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
