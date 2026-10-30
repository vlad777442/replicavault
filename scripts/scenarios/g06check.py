#!/usr/bin/env python3
"""g06 (stray removal / size reduction attack sequences): client side and disk check.

  g06check.py overwrite --pool P --client FILE --pgid T --count K --seed S --out FILE
      Overwrite (write_full, new random bytes) K objects of PG T listed in FILE (gpool.py
      write output); xattrs and omap stay. FILE-format lines for the new versions go to
      --out.

  g06check.py live --pool P --client FILE [--client FILE2] --out FILE
      Read every object in the client files through librados: one JSON line per object
      {"name", "ns", "data_sha256" | "error"}.

  g06check.py check --client FILE [--v2 FILE] --target T --scan FILE [--live FILE]
      FILE is the pre-sequence content (v1); --v2 the versions written during the
      sequence (sequence ii). --scan is vault-scan.py output (--retired --pg-objects)
      from every OSD, taken with the OSD stopped. For every object of PG T, every copy on
      any OSD: a PG object, a retired object, or a vault entry (meta collection) whose
      bytes match. PG and retired objects must match data, xattr and omap digests and
      read back cleanly; vault entries match on data (vault-scan.py does not digest their
      xattrs or omap). Objects of the other PGs are a control: each must still have a
      matching copy. Prints one JSON object.
"""
import argparse
import collections
import json
import os
import random
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import rvdigest  # noqa: E402


def load(p):
    return [json.loads(l) for l in open(p) if l.strip()] if p else []


def connect():
    import rados
    c = rados.Rados(conffile=os.environ["CEPH_CONF"])
    # a read that never completes (a laggy PG, g06i run 2 of 20261029T102442) is
    # recorded as an error instead of hanging the check
    c.conf_set("rados_osd_op_timeout", "120")
    c.connect(timeout=30)
    return c


def cmd_overwrite(a):
    rng = random.Random(a.seed)
    objs = sorted((c for c in load(a.client) if c["pgid"] == a.pgid and c["snap"] == "head"),
                  key=lambda c: (c["ns"], c["name"]))
    pick = rng.sample(objs, min(a.count, len(objs)))
    c = connect()
    io = c.open_ioctx(a.pool)
    with open(a.out, "w") as out:
        for o in pick:
            data = rng.randbytes(o["size"])
            io.set_namespace(o["ns"])
            io.set_locator_key(o["key"])
            io.write_full(o["name"], data)
            out.write(json.dumps(dict(o, data_sha256=rvdigest.data_sha256(data), version="v2")) + "\n")
    io.close()
    c.shutdown()


def cmd_live(a):
    import rados
    seen = set()
    c = connect()
    io = c.open_ioctx(a.pool)
    with open(a.out, "w") as out:
        for f in a.client:
            for o in load(f):
                k = (o["ns"], o["key"], o["name"])
                if k in seen:
                    continue
                seen.add(k)
                io.set_namespace(o["ns"])
                io.set_locator_key(o["key"])
                rec = {"name": o["name"], "ns": o["ns"], "pgid": o["pgid"]}
                try:
                    rec["data_sha256"] = rvdigest.data_sha256(io.read(o["name"], o["size"] + 1))
                except rados.Error as ex:
                    rec["error"] = type(ex).__name__
                out.write(json.dumps(rec) + "\n")
    io.close()
    c.shutdown()


def cmd_check(a):
    v1 = [c for c in load(a.client) if c["snap"] == "head"]
    v2 = load(a.v2)
    scan = load(a.scan)
    live = {(r["ns"], r["name"]): r for r in load(a.live)}
    objs = collections.defaultdict(list)   # (ns, key, name) -> PG / retired objects
    vault_by_sha = collections.defaultdict(list)
    colls = []
    for r in scan:
        k = r.get("kind")
        if k in ("pg_object", "retired_object"):
            objs[(r["nspace"], r["key"], r["name"])].append(r)
        elif k in ("pg_collection", "retired_collection"):
            colls.append({"osd": r["osd"], "pgid": r["pgid"], "retired": k == "retired_collection",
                          "objects": r.get("objects")})
        elif k is None and "vname" in r:
            vault_by_sha[r.get("data_sha256")].append(r)

    def copies(c):
        out = []
        for r in objs.get((c["ns"], c["key"], c["name"]), []):
            if (r["snap"] == "head" and r.get("read_ok") and r.get("data_sha256") == c["data_sha256"]
                    and r.get("xattrs_sha256") == c["xattrs_sha256"]
                    and r.get("omap_sha256") == c["omap_sha256"]):
                out.append({"osd": r["osd"], "where": r["kind"], "pgid": r["pgid"]})
        for r in vault_by_sha.get(c["data_sha256"], []):
            if r.get("intact"):
                out.append({"osd": r["osd"], "where": "vault", "vname": r["vname"],
                            "path": r["rv"].get("rv.path"), "mode": r["rv"].get("rv.mode")})
        return out

    def summarize(recs):
        per = [{"name": c["name"], "ns": c["ns"], "copies": copies(c)} for c in recs]
        lost = [p["name"] for p in per if not p["copies"]]
        where = collections.Counter((x["osd"], x["where"]) for p in per for x in p["copies"])
        return {"objects": len(per), "with_copy": len(per) - len(lost), "no_copy": len(lost),
                "no_copy_names": lost[:50],
                "copies_by_osd": {"%s/%s" % k: n for k, n in sorted(where.items())},
                "vault_copies": sum(1 for p in per for x in p["copies"] if x["where"] == "vault")}

    target_v1 = [c for c in v1 if c["pgid"] == a.target]
    v2names = {(c["ns"], c["name"]) for c in v2}
    res = {"target": a.target,
           "target_v1": summarize(target_v1),
           "target_v1_overwritten": summarize([c for c in target_v1 if (c["ns"], c["name"]) in v2names]),
           "control_other_pgs": summarize([c for c in v1 if c["pgid"] != a.target]),
           "collections": [c for c in colls if c["pgid"] == a.target],
           "vault_entries_scanned": sum(len(v) for v in vault_by_sha.values())}
    if v2:
        res["target_v2"] = summarize(v2)
    if live:
        lt = [live.get((c["ns"], c["name"]), {}) for c in target_v1]
        res["live_target"] = {"readable": sum("data_sha256" in r for r in lt),
                              "errors": dict(collections.Counter(r.get("error") for r in lt if "error" in r)),
                              "matches_v1": sum(r.get("data_sha256") == c["data_sha256"] for r, c in zip(lt, target_v1)),
                              "matches_v2": sum(r.get("data_sha256") in {x["data_sha256"] for x in v2} for r in lt)}
        lo = [(live.get((c["ns"], c["name"]), {}), c) for c in v1 if c["pgid"] != a.target]
        res["live_control"] = {"objects": len(lo), "matches_v1": sum(r.get("data_sha256") == c["data_sha256"] for r, c in lo)}
    # "only copy destroyed": sequence i -> target objects with no copy of their content;
    # sequence ii -> overwritten objects with no copy of the new (v2) content, the
    # version that existed on one OSD only when the sequence ran
    if v2:
        res["only_copy_destroyed"] = res["target_v2"]["no_copy"]
    else:
        res["only_copy_destroyed"] = res["target_v1"]["no_copy"]
    print(json.dumps(res))


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    o = sub.add_parser("overwrite")
    o.add_argument("--pool", required=True)
    o.add_argument("--client", required=True)
    o.add_argument("--pgid", required=True)
    o.add_argument("--count", type=int, required=True)
    o.add_argument("--seed", type=int, default=1)
    o.add_argument("--out", required=True)
    lv = sub.add_parser("live")
    lv.add_argument("--pool", required=True)
    lv.add_argument("--client", action="append", required=True)
    lv.add_argument("--out", required=True)
    k = sub.add_parser("check")
    k.add_argument("--client", required=True)
    k.add_argument("--v2")
    k.add_argument("--target", required=True)
    k.add_argument("--scan", required=True)
    k.add_argument("--live")
    a = ap.parse_args()
    {"overwrite": cmd_overwrite, "live": cmd_live, "check": cmd_check}[a.cmd](a)


if __name__ == "__main__":
    main()
