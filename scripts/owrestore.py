#!/usr/bin/env python3
"""Offline restore and capacity scan for the overwrite-retention spike (ow build).

  owrestore.py <ceph-objectstore-tool> <osd-data-path> <osd-id> <mountpoint>
               --pool ID [--expect FILE] [--epoch-seconds N]

Run with the OSD stopped. Mounts the store through `ceph-objectstore-tool --op fuse`
(as vault-scan.py does: the mount is read-write, see there; it is only read, and
unmounted with fusermount -u on exit) and prints JSON lines:

  {"kind": "record", ...}   one per retention record (rvow1_*, meta collection,
                            namespace replicavault) of pool ID: its identity, size0,
                            existed0, data and hole bytes from its omap, the number of
                            contiguous data runs, the 4 KiB-rounded footprint, and
                            whether every data range read back (BlueStore checks the
                            blob checksums on read)
  {"kind": "restore", ...}  one per line of --expect: the object restored to the start
                            of that epoch from this OSD alone, compared with the client's
                            checksums (owmanifest.py)
  {"kind": "meta", ...}     the meta collection's object count, record and vault counts

--expect: JSON lines {"name", "snap": "head"|<hex>, "ns", "pg", "epoch", "exists",
"size", "sha256", "blocks"}; epoch E means "the state at the start of epoch E".

Restore (notes/ow/phase2.md, as the unit tests' ow_restore):
- the incarnations of the object alive at some point in epochs >= E are, newest first,
  the current object on this OSD (if present) and the deleted-object vault entries
  (rv1_*, rv.vaulted_at >= the start of E). A nid identifies an incarnation; the
  records' nids, newest first, belong to them in the same order. An incarnation
  created before E and not touched before its delete has no record: it can only be
  the oldest one.
- the state at the start of E is the oldest incarnation's: its end state (the current
  object, its vault entry, or nothing after a plain remove), then its records,
  newest first (epoch, then nid, descending). existed0=0 -> absent. Otherwise resize
  to size0, then the record's "d" ranges from its data and its "h" ranges as zeros.
  An oldest incarnation without records is restored as its vault entry.
"""
import argparse
import datetime
import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import time

_here = os.path.dirname(os.path.abspath(__file__))
_spec = importlib.util.spec_from_file_location("vault_scan", os.path.join(_here, "vault-scan.py"))
vs = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(vs)

AU = 4096
BLOCK = 4096


def unhex(s):
    return bytes.fromhex(s).decode("utf-8", "surrogateescape")


def parse_record_name(n):
    """rvow1_<epoch>_<pool>_<hash>_<nid hex>_<snap hex|head>_<hex ns>_<hex key>_<hex name>"""
    f = n.split("_")
    if len(f) != 9 or f[0] != "rvow1":
        return None
    return {"epoch": int(f[1]), "pool": int(f[2]), "hash": f[3], "nid": int(f[4], 16),
            "snap": f[5], "ns": unhex(f[6]), "key": unhex(f[7]), "name": unhex(f[8])}


def utime(s):
    """stringify(utime_t): local time with offset, e.g. 2026-11-10T10:21:00.123456-0500"""
    try:
        return datetime.datetime.strptime(s, "%Y-%m-%dT%H:%M:%S.%f%z").timestamp()
    except ValueError:
        return None


def runs(ranges):
    """number of maximal contiguous runs in a list of (off, len)"""
    n, end = 0, None
    for o, l in sorted(ranges):
        if end is None or o > end:
            n += 1
            end = o + l
        else:
            end = max(end, o + l)
    return n


def footprint(ranges):
    """bytes of the union of the ranges, each rounded out to AU"""
    iv = sorted(((o // AU) * AU, -(-(o + l) // AU) * AU) for o, l in ranges)
    tot, cs, ce = 0, None, None
    for s, e in iv:
        if cs is None or s > ce:
            if cs is not None:
                tot += ce - cs
            cs, ce = s, e
        else:
            ce = max(ce, e)
    if cs is not None:
        tot += ce - cs
    return tot


def read_attr(e, a):
    p = os.path.join(e, "attr", a)
    return vs.read_file(p).decode(errors="replace") if os.path.exists(p) else None


def load_record(e, ident):
    rec = dict(ident)
    rec["size0"] = int(read_attr(e, "rv.ow.size0") or 0)
    rec["existed0"] = read_attr(e, "rv.ow.existed0") == "1"
    rec["epoch_seconds"] = int(read_attr(e, "rv.ow.epoch_seconds") or 0)
    d, h = [], []
    od = os.path.join(e, "omap")
    if os.path.isdir(od):
        for k in os.listdir(od):
            if len(k) != 17 or k[0] != "r":
                continue
            raw = vs.read_file(os.path.join(od, k))
            # "<len hex> d|h" (BlueStore::_rv_prepass); anything after it is counted
            txt = raw.split(b"\0", 1)[0].decode("latin-1").split()
            if len(txt) < 2 or txt[1] not in ("d", "h") or len(raw) != len(" ".join(txt[:2])):
                rec.setdefault("omap_anomalies", []).append({"key": k, "raw_hex": raw[:64].hex(),
                                                             "len": len(raw)})
            ln, kind = txt[0], txt[1]
            (d if kind == "d" else h).append((int(k[1:], 16), int(ln, 16)))
    rec["d"], rec["h"] = sorted(d), sorted(h)
    return rec


def read_ranges(e, ranges):
    """{off: bytes} for each range of the record's data, or raises OSError"""
    out = {}
    with open(os.path.join(e, "data"), "rb") as f:
        for o, l in ranges:
            f.seek(o)
            b = f.read(l)
            if len(b) != l:
                raise OSError("short read at %d~%d (%d)" % (o, l, len(b)))
            out[o] = b
    return out


def apply_record(state, rec, data):
    if not rec["existed0"]:
        return None
    b = bytearray(state or b"")
    if len(b) > rec["size0"]:
        del b[rec["size0"]:]
    else:
        b.extend(b"\0" * (rec["size0"] - len(b)))
    for o, l in rec["h"]:
        b[o:o + l] = b"\0" * l
    for o, l in rec["d"]:
        b[o:o + l] = data[o]
    return bytes(b)


def blocks(data):
    return [hashlib.blake2b(data[i:i + BLOCK], digest_size=8).hexdigest()
            for i in range(0, len(data), BLOCK)]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cot")
    ap.add_argument("path")
    ap.add_argument("osd", type=int)
    ap.add_argument("mnt")
    ap.add_argument("--pool", type=int, required=True)
    ap.add_argument("--expect")
    ap.add_argument("--no-read", action="store_true",
                    help="record stats from the omap only; do not read the retained data")
    ap.add_argument("--epoch-seconds", type=int, default=0,
                    help="for vault-entry selection; default: the records' own value")
    a = ap.parse_args()
    os.makedirs(a.mnt, exist_ok=True)
    proc = subprocess.Popen([a.cot, "--data-path", a.path, "--op", "fuse", "--mountpoint", a.mnt],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(120):
            if os.path.ismount(a.mnt):
                break
            time.sleep(0.5)
        else:
            print(json.dumps({"kind": "error", "osd": a.osd, "error": "fuse mount failed"}))
            sys.exit(1)
        if os.geteuid() == 0:
            subprocess.run(["mount", "-i", "-o", "remount,bind,ro", a.mnt], capture_output=True)
            if not vs.mount_is_ro(a.mnt):
                print(json.dumps({"kind": "error", "osd": a.osd, "error": "read-only remount failed"}))
                sys.exit(1)
        scan(a)
    finally:
        subprocess.run(["fusermount", "-u", a.mnt], capture_output=True)
        try:
            proc.wait(timeout=120)
        except subprocess.TimeoutExpired:
            # never SIGKILL the tool holding a store: detach lazily and let it exit
            subprocess.run(["fusermount", "-uz", a.mnt], capture_output=True)
            proc.wait()


def scan(a):
    meta = os.path.join(a.mnt, "meta", "all")
    records = {}   # (ns, key, name, snap) -> [rec]
    vaults = {}    # (ns, key, name, snap) -> [(vaulted_at, dir)]
    nmeta = nrec = nvault = 0
    es = a.epoch_seconds
    for d in os.listdir(meta):
        nmeta += 1
        if ":replicavault::" not in d:
            continue
        vname = d.split("::", 1)[1].rsplit(":", 1)[0]
        e = os.path.join(meta, d)
        if vname.startswith("rvow1_"):
            nrec += 1
            ident = parse_record_name(vname)
            if not ident or ident["pool"] != a.pool:
                continue
            rec = load_record(e, ident)
            rec["dir"] = e
            es = es or rec["epoch_seconds"]
            out = {"kind": "record", "osd": a.osd, "vname": vname,
                   **{k: rec[k] for k in ("epoch", "pool", "name", "ns", "key", "snap", "nid",
                                          "size0", "existed0")},
                   "d_bytes": sum(l for _, l in rec["d"]), "h_bytes": sum(l for _, l in rec["h"]),
                   "d_ranges": len(rec["d"]), "d_runs": runs(rec["d"]),
                   "d_footprint": footprint(rec["d"]), "h_ranges": len(rec["h"])}
            if rec.get("omap_anomalies"):
                out["omap_anomalies"] = rec["omap_anomalies"][:5]
                out["omap_anomaly_count"] = len(rec["omap_anomalies"])
            if a.no_read:
                out["read_ok"] = None
            else:
                try:
                    read_ranges(e, rec["d"])
                    out["read_ok"] = True
                except OSError as ex:
                    out.update(read_ok=False, error=str(ex))
            print(json.dumps(out))
            records.setdefault((rec["ns"], rec["key"], rec["name"], rec["snap"]), []).append(rec)
        elif vname.startswith("rv1_"):
            nvault += 1
            if read_attr(e, "rv.pool") != str(a.pool):
                continue
            k = (read_attr(e, "rv.nspace") or "", read_attr(e, "rv.key") or "",
                 read_attr(e, "rv.oid") or "", read_attr(e, "rv.snap") or "head")
            vaults.setdefault(k, []).append((utime(read_attr(e, "rv.vaulted_at") or "") or 0, e))
    print(json.dumps({"kind": "meta", "osd": a.osd, "meta_objects": nmeta, "records_all_pools": nrec,
                      "vault_entries_all_pools": nvault,
                      "records": sum(map(len, records.values())), "epoch_seconds": es}))
    if not a.expect:
        return
    colls = {}

    def current(pg, ns, key, name, snap):
        if pg not in colls:
            base = os.path.join(a.mnt, pg + "_head", "all")
            idx = {}
            if os.path.isdir(base):
                for d in os.listdir(base):
                    g = vs.parse_ghobject(d)
                    idx[(g["nspace"], g["key"], g["name"], g["snap"])] = os.path.join(base, d)
            colls[pg] = idx
        return colls[pg].get((ns, key, name, snap))

    for line in open(a.expect):
        x = json.loads(line)
        ns, key, snap = x.get("ns", ""), x.get("key", ""), x.get("snap", "head")
        ident = (ns, key, x["name"], snap)
        E = x["epoch"]
        res = {"kind": "restore", "osd": a.osd, "name": x["name"], "ns": ns, "snap": snap,
               "pg": x["pg"], "epoch": E}
        try:
            res.update(restore_one(a, ident, E, es, records.get(ident, []), vaults.get(ident, []),
                                   current(x["pg"], *ident), x))
        except OSError as ex:
            res.update(ok=False, error=str(ex))
        print(json.dumps(res))


def restore_one(a, ident, E, es, recs, vaults, cur_dir, x):
    recs = [r for r in recs if r["epoch"] >= E]
    t0 = E * es if es else 0
    incs = []                    # newest first: (kind, dir)
    if cur_dir:
        incs.append(("current", cur_dir))
    incs += [("vault", d) for t, d in sorted(vaults, reverse=True) if t >= t0]
    nids = sorted({r["nid"] for r in recs}, reverse=True)
    info = {"incarnations": len(incs), "record_nids": len(nids)}
    if not incs and not nids:
        state, how = None, "absent"
    elif len(nids) < len(incs):
        # the oldest incarnation has no record: untouched in the window before its delete
        kind, d = incs[-1]
        state, how = vs.read_file(os.path.join(d, "data")), kind + "-only"
        if len(nids) < len(incs) - 1:
            info["ambiguous"] = "more incarnations than records + 1"
    else:
        oldest = nids[-1]
        # pair nids with incarnations newest first; extra nids are plain removes
        if len(nids) - 1 < len(incs):
            kind, d = incs[len(nids) - 1]
            state = vs.read_file(os.path.join(d, "data"))
        else:
            kind, state = "none", None
        how = kind + "+records"
        mine = sorted((r for r in recs if r["nid"] == oldest),
                      key=lambda r: (r["epoch"], r["nid"]), reverse=True)
        for r in mine:
            state = apply_record(state, r, read_ranges(r["dir"], r["d"]))
        info["records_applied"] = len(mine)
    exists = state is not None
    out = {"base": how, **info, "exists": exists, "size": len(state) if exists else 0}
    if exists:
        out["sha256"] = hashlib.sha256(state).hexdigest()
    ok = exists == x["exists"] and (not exists or (out["size"] == x["size"] and
                                                   out["sha256"] == x["sha256"]))
    out["ok"] = ok
    if not ok and exists and x["exists"]:
        mine_b = blocks(state)
        exp_b = [x["blocks"][i:i + 16] for i in range(0, len(x["blocks"]), 16)]
        bad = [i for i in range(max(len(mine_b), len(exp_b)))
               if i >= len(mine_b) or i >= len(exp_b) or mine_b[i] != exp_b[i]]
        out["bad_blocks"] = len(bad)
        out["bad_block_sample"] = bad[:20]
    return out


if __name__ == "__main__":
    main()
