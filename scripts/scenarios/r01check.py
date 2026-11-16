#!/usr/bin/env python3
"""r01 content checks on the scans of one run (scripts/scenarios/r01-expiry.sh).

  r01check.py content <state.jsonl> <name:id,...> <scan.jsonl>...
                                       entries and retired objects against the client's
                                       checksums; state lines name pools, scans give IDs
  r01check.py kinds <pool_id> <del_pool_id> <scan.jsonl>...   items per kind and role
  r01check.py restore <restore.jsonl>...               owrestore.py verdicts

content: every deleted-object entry (rv1_*) whose rv.oid the client wrote (state:
common.sh put/del lines) has data_sha256 equal to the client's sha256 of that object,
and so does every retired object. Prints JSON; exit 0 iff all match.
"""
import json
import sys


def scans(paths):
    for p in paths:
        for line in open(p):
            yield json.loads(line)


def content(args):
    sha = {}
    ids = dict(p.split(":", 1) for p in args[1].split(","))
    for line in open(args[0]):
        x = json.loads(line)
        if x.get("op") == "put" and x.get("sha"):
            sha[(ids.get(x["pool"], x["pool"]), x["name"])] = x["sha"]
    res = {"entries": 0, "entries_ok": 0, "retired": 0, "retired_ok": 0, "unknown": 0,
           "bad": [], "read_errors": 0}
    for x in scans(args[2:]):
        k = x.get("kind")
        if k is None and x.get("vname", "").startswith("rv1_"):
            rv = x["rv"]
            key = (rv.get("rv.pool"), rv.get("rv.oid"))
            want = sha.get(key)
            if want is None:
                res["unknown"] += 1
                continue
            res["entries"] += 1
            if not x.get("read_ok"):
                res["read_errors"] += 1
            if x.get("data_sha256") == want:
                res["entries_ok"] += 1
            else:
                res["bad"].append({"vname": x["vname"], "osd": x["osd"]})
        elif k == "retired_object":
            want = sha.get((str(x["pool"]), x["name"]))
            if want is None:
                res["unknown"] += 1
                continue
            res["retired"] += 1
            if x.get("data_sha256") == want:
                res["retired_ok"] += 1
            else:
                res["bad"].append({"pgid": x["pgid"], "name": x["name"], "osd": x["osd"]})
    res["bad"] = res["bad"][:20]
    res["pass"] = (res["entries"] == res["entries_ok"] and res["retired"] == res["retired_ok"]
                   and res["entries"] + res["retired"] > 0)
    print(json.dumps(res))
    return 0 if res["pass"] else 1


def kinds(args):
    pid, did = args[0], args[1]
    out = {}

    def add(osd, k):
        d = out.setdefault(str(osd), {})
        d[k] = d.get(k, 0) + 1

    for x in scans(args[2:]):
        k = x.get("kind")
        if k is None and "rv" in x:
            rv = x["rv"]
            if x["vname"].startswith("rvow1_"):
                add(x["osd"], "record:" + rv.get("rv.role", "-"))
            else:
                # builds before rc have no rv.kind / rv.role: derive them from rv.path
                path = rv.get("rv.path", "")
                kind = rv.get("rv.kind") or {"recovery": "recovery",
                                             "pgremove": "stray"}.get(path, "delete")
                role = rv.get("rv.role") or {"primary": "primary", "repop": "retainer",
                                             "fallback": "primary,retainer",
                                             "recovery": "recovery",
                                             "pgremove": "stray"}.get(path, "-")
                add(x["osd"], "%s:%s" % (kind, role)
                    + (":lost=%s" % rv["rv.stray_lost"] if "rv.stray_lost" in rv else ""))
        elif k == "retired_collection":
            add(x["osd"], "retired_collection")
        elif k == "retired_object":
            add(x["osd"], "retired_object")
    tot = {}
    for d in out.values():
        for k, v in d.items():
            tot[k] = tot.get(k, 0) + v
    print(json.dumps({"per_osd": out, "total": tot}))
    return 0


def restore(args):
    n = ok = 0
    bad = []
    for x in scans(args):
        if x.get("kind") != "restore":
            continue
        n += 1
        if x.get("ok"):
            ok += 1
        else:
            bad.append({k: x.get(k) for k in ("osd", "name", "snap", "base", "error", "exists",
                                               "bad_blocks")})
    print(json.dumps({"pass": n > 0 and n == ok, "restores": n, "ok": ok, "bad": bad[:20]}))
    return 0 if n and n == ok else 1


if __name__ == "__main__":
    sys.exit({"content": content, "kinds": kinds, "restore": restore}[sys.argv[1]](sys.argv[2:]))
