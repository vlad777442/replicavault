#!/usr/bin/env python3
"""On-disk release check for the reclaimer (rc build, notes/rc/design.md sections 2, 4).

  rcexpiry.py --policy FILE --after SCAN.jsonl [--before SCAN.jsonl] [--bound S]

SCAN: `vault-scan.py --retired --rv-clock --list-only` output for one stopped OSD.
--before is an earlier scan of the same OSD. Prints one JSON object; exit 0 iff no
check fails.

An independent re-implementation of the reclaimer's expiry rules (os/RVReclaim.cc
item_window, compute_expiry), computed from what is on disk:
- items: deleted-object entries (rv1_*: delete, recovery, stray), overwrite records
  (rvow1_*), and the objects of retired collections plus each collection itself;
- vault time: rv.vt (ns; "unknown" = never), or the marker's vt= line; none at all
  (an entry from a build before rc) = the clock's legacy_vt;
- window: T1 for recovery and retired; stray T2 if rv.stray_lost=0, else T1; deletes
  and records the max over the roles in rv.role (primary or unknown or none T1,
  retainer T2); per pool from [pool N], else [default];
- the chain rule: effective expiry = max(own, every older item of the same
  (pool, nspace, key, name)); records are ordered by epoch start, the rest by vt;
- a record of epoch E is never released before vault time (E+2) x epoch_seconds;
- frozen (global or per pool): never due.

Checks, against the persisted high-water mark H of the --after scan (every vault time
the OSD used before it stopped is <= H, design 3.1):
- early: an item in --before and not in --after whose effective expiry, or record
  hold, is > H. This must never happen.
- late: an item still present whose due time + --bound (vault seconds, default 600)
  is <= H. The bound of RC_CRITERIA (10 min for up to 10,000 due objects per OSD).
- rerecord: a record whose source is a vault object (rv.ow.cid is meta): release
  re-retained. Rule R0 says this never happens.
--due-floor NS (vault ns): for the late check only, an item's due time is at least NS.
  Use the OSD's vault time when a release became possible again (unfreeze, a valid
  policy after fail-closed, a shortened window): the bound then runs from there.
--baseline (ow build, no vault clock): only the released set is checked, and it must be
empty. Also prints the counts per kind, the items due and the items released.
"""
import argparse
import json
import sys

NS = 10**9
NEVER = float("inf")


def parse_duration(s):
    mult = {"s": 1, "m": 60, "h": 3600, "d": 86400}
    if s and s[-1] in mult:
        return int(s[:-1]) * mult[s[-1]]
    return int(s)


def parse_policy(text):
    """The subset rcexpiry needs: [default] and [pool N] windows and freezes."""
    pol = {"freeze": False, "default": (0, 0, 0), "pools": {}}
    sec = None
    for line in text.splitlines():
        line = line.split("#", 1)[0].split(";", 1)[0].strip()
        if not line:
            continue
        if line.startswith("["):
            h = line[1:-1].strip()
            sec = ("pool", int(h[5:])) if h.startswith("pool ") else h
            if isinstance(sec, tuple):
                pol["pools"].setdefault(sec[1], {})
            continue
        k, v = (x.strip() for x in line.split("=", 1))
        if k == "windows":
            w = tuple(parse_duration(x) for x in v.split())
            if sec == "default":
                pol["default"] = w
            else:
                pol["pools"][sec[1]]["windows"] = w
        elif k == "freeze":
            if sec == "global":
                pol["freeze"] = v == "true"
            else:
                pol["pools"][sec[1]]["freeze"] = v == "true"
    return pol


def windows(pol, pool):
    return pol["pools"].get(pool, {}).get("windows", pol["default"])


def frozen(pol, pool):
    return pol["freeze"] or pol["pools"].get(pool, {}).get("freeze", False)


def vt_of(v, legacy_vt):
    if v is None:
        return legacy_vt if legacy_vt else NEVER
    if v == "unknown" or v == "":
        return NEVER
    return int(v)


def load(path):
    clock, items = None, {}
    for line in open(path):
        x = json.loads(line)
        k = x.get("kind")
        if k == "rv_clock":
            clock = x
        elif k is None and "vname" in x:
            items[("v", x["vname"])] = x
        elif k == "retired_object":
            items[("r", x["pgid"], x["nspace"], x["key"], x["name"], x["snap"])] = x
        elif k == "retired_collection":
            items[("c", x["pgid"])] = x
    return clock, items


def build(items, pol, legacy_vt):
    out = {}
    markers = {k[1]: x["marker"] for k, x in items.items() if k[0] == "c"}
    for key, x in items.items():
        it = {"key": key}
        if key[0] == "v":
            a, name = x["rv"], x["vname"]
            if name.startswith("rvctl_"):
                continue
            if name.startswith("rvow1_"):
                it["kind"] = "record"
                it["pool"] = int(a.get("rv.ow.pool", -1))
                it["chain"] = (it["pool"], a.get("rv.ow.nspace", ""), a.get("rv.ow.key", ""),
                               a.get("rv.ow.oid", ""))
                it["epoch"] = int(a.get("rv.ow.epoch", 0))
                it["es"] = int(a.get("rv.ow.epoch_seconds", 0))
                it["vt"] = vt_of(a.get("rv.vt"), legacy_vt)
                if not it["es"]:
                    it["vt"] = NEVER
                it["order"] = int(a.get("rv.ow.start_vt") or it["epoch"] * it["es"] * NS)
                it["role"] = a.get("rv.role", "")
                it["rerecord"] = a.get("rv.ow.cid", "") == "meta"
            elif name.startswith("rv1_"):
                kind, path = a.get("rv.kind", ""), a.get("rv.path", "")
                if kind == "recovery" or (not kind and path == "recovery"):
                    it["kind"] = "recovery"
                elif kind == "stray" or (not kind and path == "pgremove"):
                    it["kind"] = "stray"
                else:
                    it["kind"] = "delete"
                it["pool"] = int(a.get("rv.pool", -1))
                it["chain"] = (it["pool"], a.get("rv.nspace", ""), a.get("rv.key", ""),
                               a.get("rv.oid", ""))
                it["stray_lost"] = int(a["rv.stray_lost"]) if "rv.stray_lost" in a else -1
                it["vt"] = vt_of(a.get("rv.vt"), legacy_vt)
                it["order"] = it["vt"]
                it["role"] = a.get("rv.role", "")
            else:
                it.update(kind="unknown", pool=-1, chain=name, vt=NEVER, order=0, role="")
        else:
            m = markers.get(key[1], x.get("marker", {}))
            it["kind"] = "retired"
            it["pool"] = int(m.get("pool", key[1].split(".")[0]))
            it["vt"] = vt_of(m.get("vt"), legacy_vt)
            it["order"] = it["vt"]
            it["role"] = "retired"
            it["chain"] = ("coll", key[1]) if key[0] == "c" else \
                (int(x["pool"]), key[2], key[3], key[4])
        it["size"] = x.get("size", 0)
        out[key] = it
    # windows and own expiry
    for it in out.values():
        t1, t2, _ = windows(pol, it["pool"])
        k, r = it["kind"], it["role"]
        if k in ("recovery", "retired"):
            w = t1
        elif k == "stray":
            w = t2 if it.get("stray_lost") == 0 else t1
        elif k in ("delete", "record"):
            prim, ret = "primary" in r, "retainer" in r
            unk = not r or "unknown" in r or not (prim or ret)
            w = max(t1 if (prim or unk) else 0, t2 if ret else 0)
        else:
            w = t1
        it["window"] = w
        it["own"] = it["vt"] + w * NS if it["vt"] != NEVER else NEVER
        if frozen(pol, it["pool"]):
            it["own"] = NEVER
    # the chain rule
    chains = {}
    for it in out.values():
        chains.setdefault(it["chain"], []).append(it)
    for lst in chains.values():
        lst.sort(key=lambda i: i["order"])
        run, i = 0, 0
        while i < len(lst):
            j, grp = i, run
            while j < len(lst) and lst[j]["order"] == lst[i]["order"]:
                grp = max(grp, lst[j]["own"])
                j += 1
            for x in lst[i:j]:
                x["expiry"] = grp
            run, i = grp, j
    for it in out.values():
        hold = it["order"] + 2 * it["es"] * NS if it["kind"] == "record" else 0
        it["due"] = max(it["expiry"], hold)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--policy", required=True)
    ap.add_argument("--after", required=True)
    ap.add_argument("--before")
    ap.add_argument("--bound", type=int, default=600)
    ap.add_argument("--strict", type=int, default=60,
                    help="report (not fail) items present whose due time + STRICT s <= H")
    ap.add_argument("--due-floor", type=int, default=0,
                    help="late check: due time is at least this vault time (ns)")
    ap.add_argument("--baseline", action="store_true",
                    help="a build before rc (ow): no vault clock; any release fails")
    a = ap.parse_args()
    pol = parse_policy(open(a.policy).read())
    clock, after = load(a.after)
    if not clock or clock.get("missing") or "h" not in clock:
        if not a.baseline:
            print(json.dumps({"pass": False, "error": "no persisted vault clock in --after"}))
            sys.exit(1)
        # nothing is ever due: every item has the legacy rule with no legacy_vt
        clock = {"h": 0, "legacy_vt": 0}
    H, legacy = clock["h"], clock.get("legacy_vt", 0)
    cur = build(after, pol, legacy)
    res = {"h": H, "legacy_vt": legacy, "due_floor": a.due_floor, "items_after": len(cur), "kinds_after": {},
           "due_present": 0, "late": [], "early": [], "rerecord": [], "released": {},
           "released_bytes": 0, "never": 0, "late_strict": {}, "present_by_kind_role": {}}
    for it in cur.values():
        res["kinds_after"][it["kind"]] = res["kinds_after"].get(it["kind"], 0) + 1
        kr = "%s:%s" % (it["kind"], it.get("role", ""))
        res["present_by_kind_role"][kr] = res["present_by_kind_role"].get(kr, 0) + 1
        if it["due"] == NEVER or a.baseline:
            res["never"] += 1
        elif it["due"] <= H:
            res["due_present"] += 1
            due = max(it["due"], a.due_floor)
            if due + a.strict * NS <= H:
                kr = "%s:%s" % (it["kind"], it.get("role", ""))
                res["late_strict"][kr] = res["late_strict"].get(kr, 0) + 1
            if due + a.bound * NS <= H:
                res["late"].append({"key": list(it["key"]), "kind": it["kind"],
                                    "due": it["due"], "late_s": (H - due) / NS})
        if it.get("rerecord"):
            res["rerecord"].append(list(it["key"]))
    if a.before:
        bclock, before = load(a.before)
        # the before-scan's items, with expiries from their own scan (same rules)
        old = build(before, pol, bclock.get("legacy_vt", legacy) if bclock else legacy)
        res["items_before"] = len(old)
        for key, it in old.items():
            if key in after:
                continue
            res["released"][it["kind"]] = res["released"].get(it["kind"], 0) + 1
            res["released_bytes"] += it["size"]
            if it["due"] > H or a.baseline:
                res["early"].append({"key": list(key), "kind": it["kind"], "due": it["due"]
                                     if it["due"] != NEVER else "never", "h": H,
                                     "early_s": (it["due"] - H) / NS if it["due"] != NEVER
                                     else None})
    res["late_count"], res["early_count"] = len(res["late"]), len(res["early"])
    res["late"], res["early"] = res["late"][:20], res["early"][:20]
    res["pass"] = not res["early_count"] and not res["late_count"] and not res["rerecord"]
    print(json.dumps(res))
    sys.exit(0 if res["pass"] else 1)


if __name__ == "__main__":
    main()
