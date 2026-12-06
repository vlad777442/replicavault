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
--dump DIR: also write every restored object's bytes to DIR/<name>.<snap> (for an RBD
image restore, scripts/eval/rv-rbd-restore.py). "size", "sha256" and "blocks" in --expect
are then optional: without them "ok" only says the object exists as expected.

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

rc build (notes/rc/design.md sections 3.3, 7.2):
- records are ordered by epoch start, epoch x its own rv.ow.epoch_seconds, then nid:
  epoch numbers of different epoch lengths do not compare. --expect lines may give
  "start" (seconds of vault time) instead of "epoch"; otherwise start = epoch x
  --epoch-seconds (default: the records' value, if they all agree).
- vault entries are selected by rv.vt (vault time, ns) where they have it, else by
  rv.vaulted_at (entries from builds before rc).
- range kinds: d retained bytes, h hole, c an in-epoch clone's content (read only to
  resolve a reference; the clone itself was absent at its epoch start), and
  "s <head|snap>" a reference: those bytes are another object's of the same name. A
  reference is read from that object: a clone now in the PG, else the clone's newest
  record (or its vault entry); for the head, the head's restored state at the start of
  the referring record's epoch. Only the referenced range is resolved, so a reference
  back to the asker is never followed.
- control objects (rvctl_*) are skipped.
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
    rec["start"] = rec["epoch"] * rec["epoch_seconds"]
    rec["tie"] = 0
    wall = read_attr(e, "rv.ow.start_vt")  # rv_epoch_clock=wall: the number is no vault time
    if wall:
        rec["start"], rec["tie"] = int(wall) / 1e9, rec["epoch"]
    d, h, c, sr = [], [], [], []
    od = os.path.join(e, "omap")
    if os.path.isdir(od):
        for k in os.listdir(od):
            if len(k) != 17 or k[0] != "r":
                continue
            raw = vs.read_file(os.path.join(od, k))
            # "<len hex> d|h|c", or "<len hex> s <head|snap>" (BlueStore::_rv_prepass);
            # anything after it is counted
            txt = raw.split(b"\0", 1)[0].decode("latin-1").split()
            nf = 3 if len(txt) >= 2 and txt[1] == "s" else 2
            if len(txt) != nf or txt[1] not in ("d", "h", "c", "s") or \
                    len(raw) != len(" ".join(txt)):
                rec.setdefault("omap_anomalies", []).append({"key": k, "raw_hex": raw[:64].hex(),
                                                             "len": len(raw)})
                if len(txt) < nf or txt[1] not in ("d", "h", "c", "s"):
                    continue
            off, ln, kind = int(k[1:], 16), int(txt[0], 16), txt[1]
            if kind == "s":
                sr.append((off, ln, txt[2]))
            else:
                {"d": d, "h": h, "c": c}[kind].append((off, ln))
    rec["d"], rec["h"], rec["c"], rec["s"] = sorted(d), sorted(h), sorted(c), sorted(sr)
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


def resized(state, size):
    b = bytearray(state or b"")
    if len(b) > size:
        del b[size:]
    else:
        b.extend(b"\0" * (size - len(b)))
    return b


def snap_hex(who):
    """a reference's "head" or decimal snap -> the record-name form (head or hex)"""
    return who if who == "head" else format(int(who), "x")


def newest_first(recs):
    return sorted(recs, key=lambda r: (r["start"], r["tie"], r["nid"]), reverse=True)


class Restorer:
    """State of an object of pool --pool at an epoch start, from this OSD alone."""

    def __init__(self, records, vaults, current):
        self.records = records    # ident -> [rec]
        self.vaults = vaults      # ident -> [(time s, dir)]
        self.current = current    # (pg, ident) -> dir or None

    def apply(self, ident, pg, state, r, depth, kinds):
        """apply record r's ranges of `kinds` to state (a bytearray, sized)"""
        for o, l in r["h"] if "h" in kinds else []:
            state[o:o + l] = b"\0" * l
        for kind in ("d", "c"):
            if kind in kinds and r[kind]:
                data = read_ranges(r["dir"], r[kind])
                for o, l in r[kind]:
                    state[o:o + l] = data[o]
        for o, l, who in r["s"] if "s" in kinds else []:
            b = self.coowner(ident, pg, who, r["start"], o, l, depth + 1)
            if b is None or len(b) != l:
                raise OSError("reference %s %d~%d to %s unresolved" % (ident[2], o, l, who))
            state[o:o + l] = b

    def apply_record(self, ident, pg, state, r, depth):
        if not r["existed0"]:
            return None
        b = resized(state, r["size0"])
        self.apply(ident, pg, b, r, depth, ("h", "d", "s"))  # c: absent at the epoch start
        return bytes(b)

    def state_at(self, ident, pg, t0, depth=0):
        """(state or None, info) of ident at vault time t0 (s)"""
        if depth >= 16:
            raise OSError("reference cycle at %s" % (ident,))
        recs = [r for r in self.records.get(ident, []) if r["start"] >= t0]
        cur_dir = self.current(pg, ident)
        incs = []                    # newest first: (kind, dir)
        if cur_dir:
            incs.append(("current", cur_dir))
        incs += [("vault", d) for t, d in sorted(self.vaults.get(ident, []), reverse=True)
                 if t >= t0]
        nids = sorted({r["nid"] for r in recs}, reverse=True)
        info = {"incarnations": len(incs), "record_nids": len(nids)}
        if not incs and not nids:
            return None, dict(info, base="absent")
        if len(nids) < len(incs):
            # the oldest incarnation has no record: untouched in the window before its delete
            kind, d = incs[-1]
            if len(nids) < len(incs) - 1:
                info["ambiguous"] = "more incarnations than records + 1"
            return vs.read_file(os.path.join(d, "data")), dict(info, base=kind + "-only")
        oldest = nids[-1]
        # pair nids with incarnations newest first; extra nids are plain removes
        if len(nids) - 1 < len(incs):
            kind, d = incs[len(nids) - 1]
            state = vs.read_file(os.path.join(d, "data"))
        else:
            kind, state = "none", None
        mine = newest_first(r for r in recs if r["nid"] == oldest)
        for r in mine:
            state = self.apply_record(ident, pg, state, r, depth)
        info["records_applied"] = len(mine)
        info["references"] = sum(len(r["s"]) for r in mine)
        return state, dict(info, base=kind + "+records")

    def coowner(self, ident, pg, who, start, off, ln, depth):
        """[off, off+ln) of the object `who` of ident's name, as a reference names it"""
        g = (ident[0], ident[1], ident[2], snap_hex(who))
        if who == "head":
            st, _ = self.state_at(g, pg, start, depth)
            content = st or b""
        else:
            d = self.current(pg, g)
            if d:
                content = vs.read_file(os.path.join(d, "data"))   # a clone never changes
            elif self.vaults.get(g):
                # a clone never changes: a vault entry of it (a vaulted trim, or a
                # stray copy of its PG) holds all of it, whatever its record says
                t, d = sorted(self.vaults[g])[-1]
                content = vs.read_file(os.path.join(d, "data"))
            elif self.records.get(g):
                # a removed clone: its newest record holds all of it (d, or c if it was
                # made in that epoch); only the asked range is resolved
                r = newest_first(self.records[g])[0]
                size = r["size0"] if r["existed0"] else 0
                for kind in ("d", "c", "h"):
                    for o, l in r[kind]:
                        size = max(size, o + l)
                for o, l, _ in r["s"]:
                    size = max(size, o + l)
                b = resized(b"", size)
                sub = dict(r)
                for kind in ("d", "c", "h"):
                    sub[kind] = [(o, l) for o, l in r[kind] if o < off + ln and off < o + l]
                sub["s"] = [x for x in r["s"] if x[0] < off + ln and off < x[0] + x[1]]
                self.apply(g, pg, b, sub, depth,
                           ("d", "h", "s") if r["existed0"] else ("c", "h", "s"))
                content = bytes(b)
            else:
                return None
        return content[off:off + ln] if off + ln <= len(content) else None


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
    ap.add_argument("--dump", help="write each restored object's bytes to DUMP/<name>.<snap> "
                    "(nothing for an object restored as absent)")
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
    ess = set()
    for d in os.listdir(meta):
        nmeta += 1
        if ":replicavault::" not in d:
            continue
        vname = d.split("::", 1)[1].rsplit(":", 1)[0]
        e = os.path.join(meta, d)
        if vname.startswith("rvctl_"):
            continue
        if vname.startswith("rvow1_"):
            nrec += 1
            ident = parse_record_name(vname)
            if not ident or ident["pool"] != a.pool:
                continue
            rec = load_record(e, ident)
            rec["dir"] = e
            ess.add(rec["epoch_seconds"])
            out = {"kind": "record", "osd": a.osd, "vname": vname,
                   **{k: rec[k] for k in ("epoch", "pool", "name", "ns", "key", "snap", "nid",
                                          "size0", "existed0")},
                   "d_bytes": sum(l for _, l in rec["d"]), "h_bytes": sum(l for _, l in rec["h"]),
                   "c_bytes": sum(l for _, l in rec["c"]),
                   "s_bytes": sum(l for _, l, _ in rec["s"]), "start": rec["start"],
                   "d_ranges": len(rec["d"]), "d_runs": runs(rec["d"]),
                   "d_footprint": footprint(rec["d"]), "h_ranges": len(rec["h"])}
            if rec.get("omap_anomalies"):
                out["omap_anomalies"] = rec["omap_anomalies"][:5]
                out["omap_anomaly_count"] = len(rec["omap_anomalies"])
            if a.no_read:
                out["read_ok"] = None
            else:
                try:
                    read_ranges(e, rec["d"] + rec["c"])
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
            vt = read_attr(e, "rv.vt")
            if vt is not None and vt.isdigit():
                t = int(vt) / 1e9
            elif vt is not None:
                t = 0           # "unknown": no vault clock at staging
            else:
                t = utime(read_attr(e, "rv.vaulted_at") or "") or 0
            vaults.setdefault(k, []).append((t, e))
    if not es and len(ess) == 1:
        es = ess.pop()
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

    rs = Restorer(records, vaults, lambda pg, ident: current(pg, *ident))
    for line in open(a.expect):
        x = json.loads(line)
        ns, key, snap = x.get("ns", ""), x.get("key", ""), x.get("snap", "head")
        ident = (ns, key, x["name"], snap)
        res = {"kind": "restore", "osd": a.osd, "name": x["name"], "ns": ns, "snap": snap,
               "pg": x["pg"], "epoch": x.get("epoch")}
        if "start" in x:
            t0 = x["start"]
        elif es:
            t0 = x["epoch"] * es
        else:
            res.update(ok=False, error="no epoch length: give --epoch-seconds or \"start\"")
            print(json.dumps(res))
            continue
        res["start"] = t0
        try:
            out, state = restore_one(rs, ident, x["pg"], t0, x)
            res.update(out)
            if a.dump and state is not None:
                os.makedirs(a.dump, exist_ok=True)
                with open(os.path.join(a.dump, "%s.%s" % (x["name"], snap)), "wb") as f:
                    f.write(state)
        except OSError as ex:
            res.update(ok=False, error=str(ex))
        print(json.dumps(res))


def restore_one(rs, ident, pg, t0, x):
    state, info = rs.state_at(ident, pg, t0)
    exists = state is not None
    out = {**info, "exists": exists, "size": len(state) if exists else 0}
    if exists:
        out["sha256"] = hashlib.sha256(state).hexdigest()
    ok = exists == x["exists"] and (not exists or "sha256" not in x or
                                    (out["size"] == x["size"] and out["sha256"] == x["sha256"]))
    out["ok"] = ok
    if not ok and exists and x["exists"] and x.get("blocks"):
        mine_b = blocks(state)
        exp_b = [x["blocks"][i:i + 16] for i in range(0, len(x["blocks"]), 16)]
        bad = [i for i in range(max(len(mine_b), len(exp_b)))
               if i >= len(mine_b) or i >= len(exp_b) or mine_b[i] != exp_b[i]]
        out["bad_blocks"] = len(bad)
        out["bad_block_sample"] = bad[:20]
    return out, state


if __name__ == "__main__":
    main()
