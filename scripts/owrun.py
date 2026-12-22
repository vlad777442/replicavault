#!/usr/bin/env python3
"""Per-run bookkeeping for the overwrite-retention scenarios (scripts/scenarios/o*.sh).

  owrun.py holders                          < `ceph pg ls-by-pool P -f json`
      -> {pgid: {"acting", "primary", "retainer"}}; retainer as ReplicaVault.cc
         retainer_osd: the first acting OSD after the primary
  owrun.py oplog-fio  <iolog> <epoch> <prefix> [--obj-size N]      > ops.jsonl
  owrun.py oplog-blk  <trace> <epoch> <prefix> [--obj-size N]      > ops.jsonl
      RADOS-level op log from a fio write_iolog / a block_rq_issue trace of the krbd
      device: one line {"epoch", "name", "op", "off", "len"} per object piece
  owrun.py unique <ops.jsonl> <epoch> <manifest-at-epoch-start>
      -> {name: unique bytes first-changed in that epoch} (OW_CRITERIA.md definition:
         the union of the changed ranges, intersected with the ranges that held data at
         the epoch start; holes and bytes beyond size0 excluded)
  owrun.py expect <pool_id> <pg_num> <holders> <epoch> <manifest> <names> <outdir>
                  [--snap-map FILE] [--epochs FILE]
      -> outdir/expect-<osd>.jsonl for the object's primary and retainer each
  owrun.py evaluate <holders> <expectdir> <scandir> <unique.json> <epoch> [--build B]
                  [--epochs FILE]
      -> the run's Q2 and Q3 result (JSON)
  --epochs (rc build: every OSD's record epoch is on its own vault clock): FILE is
  {"osd": epoch, ..., "_es": epoch_seconds} for label <epoch>. expect writes each
  holder's own epoch start as "start" (vault seconds); evaluate counts each OSD's
  records of its own epoch for Q2.

Op kinds: write, zero (changed range), truncate (off = new size: [off, size0)),
remove and writefull ([0, size0)); create, omap and xattr change no epoch-start data.
"""
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pgmap  # noqa: E402

AU = 4096
OBJ = 4 << 20


def holders():
    d = json.load(sys.stdin)
    out = {}
    for s in d["pg_stats"]:
        acting = s["acting"]
        p = s["acting_primary"]
        order = [p] + [o for o in acting if o != p and o != 0x7fffffff]
        out[s["pgid"]] = {"acting": acting, "primary": p,
                          "retainer": order[1] if len(order) > 1 else p}
    print(json.dumps(out))


def split_image(epoch, prefix, op, off, ln, obj):
    while ln > 0:
        n = off // obj
        o = off % obj
        l = min(ln, obj - o)
        print(json.dumps({"epoch": epoch, "name": "%s.%016x" % (prefix, n), "op": op,
                          "off": o, "len": l}))
        off += l
        ln -= l


def _objsize(args):
    return int(args[args.index("--obj-size") + 1]) if "--obj-size" in args else OBJ


def oplog_fio(args):
    path, epoch, prefix = args[0], int(args[1]), args[2]
    obj = _objsize(args)
    for line in open(path):
        f = line.split()
        # fio iolog v2/v3: [time] filename action offset length
        if len(f) >= 4 and f[-3] in ("write", "trim"):
            split_image(epoch, prefix, "write" if f[-3] == "write" else "zero",
                        int(f[-2]), int(f[-1]), obj)


BLK = re.compile(r"block_rq_issue: (\d+),(\d+) (\S+) (\d+) \(.*?\) (\d+) \+ (\d+)")


def oplog_blk(args):
    path, epoch, prefix = args[0], int(args[1]), args[2]
    obj = _objsize(args)
    for line in open(path, errors="replace"):
        m = BLK.search(line)
        if not m:
            continue
        rwbs, sector, nsec = m.group(3), int(m.group(5)), int(m.group(6))
        if nsec == 0 or not any(c in rwbs for c in "WDZ"):
            continue
        # a discard or write-zeroes reaches RADOS as remove, truncate or zero
        split_image(epoch, prefix, "write" if "W" in rwbs and "Z" not in rwbs else "zero",
                    sector * 512, nsec * 512, obj)


def key(name, snap="head"):
    """object identity in manifests, op logs and names files: name, or name@<snap hex>"""
    return name if snap == "head" else "%s@%s" % (name, snap)


def split_key(k):
    n, _, snap = k.rpartition("@") if "@" in k else (k, "", "head")
    return n, snap


def load_manifest(path):
    return {e["name"]: e for e in map(json.loads, open(path))}


def union(iv):
    out = []
    for s, e in sorted(iv):
        if out and s <= out[-1][1]:
            out[-1][1] = max(out[-1][1], e)
        else:
            out.append([s, e])
    return out


def intersect(a, b):
    i = j = 0
    out = []
    while i < len(a) and j < len(b):
        s, e = max(a[i][0], b[j][0]), min(a[i][1], b[j][1])
        if s < e:
            out.append([s, e])
        if a[i][1] < b[j][1]:
            i += 1
        else:
            j += 1
    return out


def unique(args):
    ops, epoch, m0 = args[0], int(args[1]), load_manifest(args[2])
    ch = {}
    for op in map(json.loads, open(ops)):
        if op["epoch"] != epoch or op["op"] in ("omap", "xattr", "create"):
            continue   # omap/xattr: not retained (the known gap); create: no epoch-start data
        e = m0.get(op["name"])
        size0 = e["size"] if e and e["exists"] else 0
        if op["op"] in ("write", "zero"):
            r = (op["off"], op["off"] + op["len"])
        elif op["op"] == "truncate":
            r = (op["off"], max(op["off"], size0))
        else:
            r = (0, size0)
        ch.setdefault(op["name"], []).append(r)
    out = {}
    for n, iv in ch.items():
        e = m0.get(n)
        data = [[o, o + l] for o, l in e["extents"]] if e and e["exists"] else []
        out[n] = sum(b - a for a, b in intersect(union(iv), union(data)))
    print(json.dumps(out))


def opt(args, name):
    """The value after `name` in args, or None."""
    return args[args.index(name) + 1] if name in args else None


def expect(args):
    pool_id, pg_num, hold, epoch = int(args[0]), int(args[1]), json.load(open(args[2])), int(args[3])
    eps = json.load(open(opt(args, "--epochs"))) if opt(args, "--epochs") else None
    m0, names, outdir = load_manifest(args[4]), [l.strip() for l in open(args[5]) if l.strip()], args[6]
    os.makedirs(outdir, exist_ok=True)
    files = {}
    for k in names:
        n, snap = split_key(k)
        pg = pgmap.pg_of(pool_id, pg_num, n)
        h = hold[pg]
        e = m0.get(k, {"exists": False, "size": 0, "sha256": None, "blocks": ""})
        rec = {"name": n, "snap": snap, "ns": "", "pg": pg, "epoch": epoch,
               "exists": e["exists"], "size": e["size"], "sha256": e["sha256"], "blocks": e["blocks"]}
        for role, osd in (("primary", h["primary"]), ("retainer", h["retainer"])):
            if osd not in files:
                files[osd] = open(os.path.join(outdir, "expect-%d.jsonl" % osd), "w")
            x = {**rec, "role": role}
            if eps is not None:
                x["start"] = eps["_start"][str(osd)] if "_start" in eps else eps[str(osd)] * eps["_es"]
            files[osd].write(json.dumps(x) + "\n")
    print(json.dumps({"objects": len(names), "osds": sorted(files)}))


def evaluate(args):
    hold, expdir, scandir = json.load(open(args[0])), args[1], args[2]
    uniq, epoch = json.load(open(args[3])), int(args[4])
    eps = json.load(open(opt(args, "--epochs"))) if opt(args, "--epochs") else None
    roles = {}       # (osd, name) -> role
    for f in os.listdir(expdir):
        if f.startswith("expect-"):
            osd = int(f[7:-6])
            for x in map(json.loads, open(os.path.join(expdir, f))):
                roles[(osd, key(x["name"], x["snap"]), x["epoch"])] = x["role"]
    restores, recs, meta = {}, [], {}
    for f in sorted(os.listdir(scandir)):
        if not f.startswith("scan-"):
            continue
        for x in map(json.loads, open(os.path.join(scandir, f))):
            if x["kind"] == "restore":
                restores.setdefault((key(x["name"], x["snap"]), x["epoch"]), {})[x["osd"]] = x
            elif x["kind"] == "record":
                recs.append(x)
            elif x["kind"] == "meta":
                meta[x["osd"]] = x
    # Q3: every expected (object, epoch) from the primary and from the retainer
    q3 = {"objects": 0, "both": 0, "primary_only": 0, "retainer_only": 0, "neither": 0,
          "missing_scan": 0, "failures": []}
    keys = sorted({(n, e) for (_, n, e) in roles})
    for n, e in keys:
        q3["objects"] += 1
        got = {}
        for (osd, nn, ee), role in roles.items():
            if nn == n and ee == e:
                r = restores.get((n, e), {}).get(osd)
                if r is None:
                    q3["missing_scan"] += 1
                got[role] = bool(r and r.get("ok"))
                if r is not None and not r.get("ok") and len(q3["failures"]) < 30:
                    q3["failures"].append({k: r.get(k) for k in (
                        "name", "snap", "epoch", "osd", "base", "exists", "size", "bad_blocks",
                        "bad_block_sample", "error", "incarnations", "record_nids")} | {"role": role})
        p, rr = got.get("primary", False), got.get("retainer", False)
        if not (p and rr):
            q3.setdefault("failed_names", []).append(n)
        q3["both" if p and rr else "primary_only" if p else "retainer_only" if rr else "neither"] += 1
    q3["pass_both"] = q3["objects"] > 0 and q3["both"] == q3["objects"]
    q3["pass_one"] = q3["objects"] > 0 and q3["neither"] == 0
    # Q2: per retaining OSD, records of this epoch against the unique bytes of the
    # objects it retains for (primary or retainer of their PG). The retained bytes are
    # the records' data ranges rounded out to 4 KiB (what allocation can hold), checked
    # per object and in total against unique + one min_alloc_size per range end
    per = {}
    for x in recs:
        if x["epoch"] != (eps[str(x["osd"])] if eps is not None else epoch):
            continue
        p = per.setdefault(x["osd"], {"records": 0, "d_bytes": 0, "h_bytes": 0, "d_runs": 0,
                                      "d_footprint": 0, "created": 0, "read_errors": 0,
                                      "names": {}})
        p["records"] += 1
        p["d_bytes"] += x["d_bytes"]
        p["h_bytes"] += x["h_bytes"]
        p["d_runs"] += x["d_runs"]
        p["d_footprint"] += x["d_footprint"]
        p["created"] += 0 if x["existed0"] else 1
        p["read_errors"] += 1 if x.get("read_ok") is False else 0
        nm = p["names"].setdefault(key(x["name"], x["snap"]), [0, 0])
        nm[0] += x["d_footprint"]
        nm[1] += x["d_runs"]
    q2 = {"osds": {}, "pass": True, "over": []}
    for osd, p in sorted(per.items()):
        names = p.pop("names")
        bound = 0
        for n, (db, nr) in names.items():
            u = uniq.get(n, 0)
            b = u + 2 * AU * nr
            bound += b
            if db > b:
                q2["n_over"] = q2.get("n_over", 0) + 1
                if len(q2["over"]) < 30:
                    q2["over"].append({"osd": osd, "name": n, "footprint": db, "unique": u, "runs": nr})
        uq = sum(uniq.get(n, 0) for (o, n, e) in roles if o == osd and e == epoch)
        p.update(unique_first_changed=uq, bound=bound,
                 pass_=p["d_footprint"] <= bound and p["read_errors"] == 0,
                 objects_with_records=len(names))
        p["pass"] = p.pop("pass_")
        q2["pass"] &= p["pass"]
        q2["osds"][osd] = p
    q2["pass"] &= not q2["over"]
    q2["unique_first_changed_total"] = sum(uniq.values())
    print(json.dumps({"epoch": epoch, "q2": q2, "q3": q3,
                      "meta": {str(k): v for k, v in meta.items()}}))


if __name__ == "__main__":
    cmd, rest = sys.argv[1], sys.argv[2:]
    {"holders": lambda a: holders(), "oplog-fio": oplog_fio, "oplog-blk": oplog_blk,
     "unique": unique, "expect": expect, "evaluate": evaluate}[cmd](rest)
