#!/usr/bin/env python3
"""Bulk vault scan of one stopped OSD through FuseStore.

  vault-scan.py <ceph-objectstore-tool> <osd-data-path> <osd-id> <mountpoint>
                [--retired | --retired-only] [--export DIR] [--pgids P,...] [--sample N]
                [--vault-digests] [--rv-clock] [--rv-dyn] [--list-only] [--pools P,...]

Mounts the store through `ceph-objectstore-tool --op fuse` (FuseStore:
<coll>/all/<object>/{data,attr/,omap/,omap_header}), and prints one JSON line per
vault entry (meta collection, namespace replicavault): its rv.* attributes, the
sha256 of its bytes, and whether those bytes were read without error (BlueStore
verifies blob checksums on read). The rc build's control objects (rvctl_clock,
rvctl_counters) share the namespace but are not entries, and are skipped.

THE MOUNT IS READ-WRITE. FuseStore implements writes (an unlink under it truncates data
or removes attrs and omap keys; os/FuseStore.cc) and ceph-objectstore-tool has no option
to mount it read-only: its FUSE argv is fixed (os/FuseStore.cc:1186-1198). The scan
itself only reads. Run as root, it also sets the mount's per-mount read-only flag
(mount -o remount,bind,ro: writes then fail with EROFS in the VFS) and refuses to scan if
that fails. The scenarios run it as the cluster user, who may not remount (and node5
blocks unprivileged user namespaces), so there the mount stays read-write. Never rm -rf
a directory holding a live mount (scripts/lib.sh rv_rm_work). Unmounts on exit. One mount reads every entry, where
vault-inspect.sh starts ceph-objectstore-tool twice per entry.

Retired collections (pool deletion, pgd build; notes/pgd/design.md): a PG collection
whose pgmeta object has the omap key _rv_retired. With --retired (in addition to the
vault entries) or --retired-only, prints per retired collection
  {"kind": "retired_collection", "osd", "coll", "pgid", "marker": {...}, "objects", "temp_objects"}
and per object in it (not pgmeta, not temp objects)
  {"kind": "retired_object", "osd", "pgid", "pool", "nspace", "key", "name", "snap",
   "size", "data_sha256", "xattrs_sha256", "omap_sha256", "user_xattrs", "omap_keys",
   "read_ok"}
with digests as scripts/rvdigest.py defines them, so they compare with checksums
recorded by the client. --pgids limits the scan to those PGs, and also prints
  {"kind": "pg_collection", "osd", "coll", "pgid", "retired": false}
for each of them that is present but not retired; --export DIR also
writes each scanned object to DIR/<n>/{meta.json,data,xattrs.json,omap.json}
(hex-encoded values) for an offline restore; --sample N exports and reports only
the first N objects per collection.

--pg-objects (with --pgids; g06, stray removal on vanilla): also reads every object of
those PGs' collections that are not retired, printed like retired objects but with
"kind": "pg_object", and adds "objects" to their pg_collection line.
"""
import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import rvdigest  # noqa: E402

RETIRED_KEY = "_rv_retired"
LIST_ONLY = False   # --list-only: identity, attributes and size; no data read
EXPORT_ERRORS = []  # vnames whose --export-vault failed; the exit status reports them
POOLS = None        # --pools: only entries, records and retired collections of these
PG_COLL = re.compile(r"^(\d+)\.([0-9a-f]+)(s\d+)?_head$")


def unescape(s):
    """hobject_t's append_out_escaped, reversed (%xx -> byte)."""
    out = bytearray()
    i = 0
    while i < len(s):
        if s[i] == "%":
            out.append(int(s[i + 1:i + 3], 16))
            i += 3
        else:
            out += s[i].encode()
            i += 1
    return out.decode("utf-8", "surrogateescape")


def parse_ghobject(d):
    """'#pool:hash:ns:key:name:snap#[gen]' (ghobject_t operator<<) -> dict."""
    inner = d[d.index("#") + 1:d.rindex("#")]
    pool, h, ns, key, name, snap = inner.split(":")
    return {"pool": int(pool), "hash": h, "nspace": unescape(ns), "key": unescape(key),
            "name": unescape(name), "snap": snap}


def read_file(p):
    with open(p, "rb") as f:
        return f.read()


def export_entry(e, rec, root):
    """--export-vault: the entry's bytes, user xattrs and omap (the deleted object's own,
    kept on the renamed onode), hex-encoded as --export does, for an offline restore."""
    data, xattrs, header, omap = read_object(e)
    name = rec["vname"].replace("/", "%2f")
    if len(name.encode()) > 200:
        # NAME_MAX is 255: long object names (RGW tails) get a fixed-length name; the full
        # vname is in meta.json, and readers take identity from there, not from the path
        name = "rv1_h_" + hashlib.sha256(rec["vname"].encode()).hexdigest()
    od = os.path.join(root, name)
    os.makedirs(od, exist_ok=True)
    with open(os.path.join(od, "data"), "wb") as f:
        f.write(data)
    json.dump({k: v.hex() for k, v in xattrs.items()}, open(os.path.join(od, "xattrs.json"), "w"))
    json.dump({"header": header.hex(), "kv": {k: v.hex() for k, v in omap.items()}},
              open(os.path.join(od, "omap.json"), "w"))
    json.dump(rec, open(os.path.join(od, "meta.json"), "w"))


def scan_vault(base, osd, digests=False, export=None):
    for d in os.listdir(base):
        if ":replicavault::" not in d:
            continue
        vname = d.split("::", 1)[1].rsplit(":", 1)[0]
        if vname.startswith("rvctl_"):
            # rc control objects (vault clock, deletion counters): not entries
            continue
        e = os.path.join(base, d)
        rec = {"osd": osd, "vname": vname}
        attrs = {}
        for a in os.listdir(os.path.join(e, "attr")):
            if a.startswith("rv."):
                attrs[a] = read_file(os.path.join(e, "attr", a)).decode(errors="replace")
        rec["rv"] = attrs
        if POOLS is not None and attrs.get("rv.pool", attrs.get("rv.ow.pool")) not in POOLS:
            continue
        if LIST_ONLY:
            rec["size"] = os.stat(os.path.join(e, "data")).st_size
            print(json.dumps(rec))
            continue
        try:
            h = hashlib.sha256()
            with open(os.path.join(e, "data"), "rb") as f:
                while True:
                    b = f.read(1 << 20)
                    if not b:
                        break
                    h.update(b)
            rec["data_sha256"] = h.hexdigest()
            rec["read_ok"] = True
        except OSError as ex:
            rec["read_ok"] = False
            rec["error"] = str(ex)
        lazy = attrs.get("rv.sha256") == "lazy"
        rec["intact"] = rec["read_ok"] and (lazy or attrs.get("rv.sha256") == rec.get("data_sha256"))
        if digests and rec["read_ok"]:
            # the object's own user xattrs and omap, digested as the client did (rvdigest)
            try:
                _, xattrs, header, omap = read_object(e)
                rec.update(xattrs_sha256=rvdigest.xattrs_sha256(xattrs),
                           omap_sha256=rvdigest.omap_sha256(header, omap),
                           user_xattrs=len(xattrs), omap_keys=len(omap))
            except OSError as ex:
                rec.update(read_ok=False, intact=False, error=str(ex))
        if export and rec["intact"]:
            try:
                export_entry(e, rec, export)
            except OSError as ex:
                # keep scanning: one entry's failure must not hide the rest; exit nonzero
                rec["export_error"] = str(ex)[:300]
                EXPORT_ERRORS.append(vname)
        print(json.dumps(rec))


def scan_clock(base, osd):
    """{"kind": "rv_clock", "h", "legacy_vt", "epoch_seconds", "epoch_min"}: the rc
    build's persisted vault clock (BlueStore rvctl_clock omap, decimal ns or s); every
    vault time this OSD handed out is <= h. "missing": true on builds before rc."""
    out = {"kind": "rv_clock", "osd": osd, "missing": True}
    for d in os.listdir(base):
        if ":replicavault::" in d and d.split("::", 1)[1].rsplit(":", 1)[0] == "rvctl_clock":
            out["missing"] = False
            od = os.path.join(base, d, "omap")
            for k in ("h", "legacy_vt", "epoch_seconds", "epoch_min"):
                p = os.path.join(od, k)
                if os.path.exists(p):
                    v = read_file(p).split(b"\0", 1)[0].decode()
                    out[k] = int(v) if v.isdigit() else v
    print(json.dumps(out))


def scan_dyn(base, osd):
    """{"kind": "rv_dyn", "object", "missing", "omap"}: the dyn build's control objects, whole
    and as stored: rvctl_groups (destruction counters) and rvctl_triggers."""
    for want in ("rvctl_groups", "rvctl_triggers"):
        out = {"kind": "rv_dyn", "osd": osd, "object": want, "missing": True, "omap": {}}
        for d in os.listdir(base):
            if ":replicavault::" in d and d.split("::", 1)[1].rsplit(":", 1)[0] == want:
                out["missing"] = False
                od = os.path.join(base, d, "omap")
                for k in os.listdir(od):
                    out["omap"][k] = read_file(os.path.join(od, k)).decode(errors="replace")
        print(json.dumps(out))


def scan_ctl(base, osd):
    """{"kind": "rv_ctl", "objects", "policy"}: the names of every rvctl_* control object in
    the vault namespace, and rvctl_policy's omap (the stored policy text) as stored."""
    out = {"kind": "rv_ctl", "osd": osd, "objects": [], "policy": None}
    for d in sorted(os.listdir(base)):
        if ":replicavault::" not in d:
            continue
        name = d.split("::", 1)[1].rsplit(":", 1)[0]
        if not name.startswith("rvctl_"):
            continue
        out["objects"].append(name)
        if name == "rvctl_policy":
            od = os.path.join(base, d, "omap")
            out["policy"] = {k: read_file(os.path.join(od, k)).decode(errors="replace")
                             for k in sorted(os.listdir(od))} if os.path.isdir(od) else {}
    print(json.dumps(out))


def read_object(e):
    """data, user xattrs and omap of FuseStore object dir e."""
    data = read_file(os.path.join(e, "data"))
    xattrs = {}
    for a in os.listdir(os.path.join(e, "attr")):
        # BlueStore stores user xattrs as "_<name>"; "_" (object_info) and
        # "snapset" are the OSD's own
        if a.startswith("_") and a != "_":
            xattrs[a[1:]] = read_file(os.path.join(e, "attr", a))
    header = b""
    hp = os.path.join(e, "omap_header")
    if os.path.exists(hp):
        header = read_file(hp)
    omap = {}
    od = os.path.join(e, "omap")
    if os.path.isdir(od):
        for k in os.listdir(od):
            omap[k] = read_file(os.path.join(od, k))
    return data, xattrs, header, omap


def scan_objects(mnt, osd, coll, pgid, kind, export, sample, nexp):
    """Print one record per object of collection coll -> (objects, temp objects, nexp)."""
    base = os.path.join(mnt, coll, "all")
    nobj = ntemp = 0
    for d in sorted(os.listdir(base)):
        g = parse_ghobject(d)
        if g["pool"] < 0:
            ntemp += 1
            continue
        if g["name"] == "" and g["nspace"] == "" and g["key"] == "":
            continue   # pgmeta
        nobj += 1
        if sample is not None and nobj > sample:
            continue
        rec = {"kind": kind, "osd": osd, "pgid": pgid, "pool": g["pool"],
               "nspace": g["nspace"], "key": g["key"], "name": g["name"], "snap": g["snap"]}
        if LIST_ONLY:
            rec["size"] = os.stat(os.path.join(base, d, "data")).st_size
            print(json.dumps(rec))
            continue
        try:
            data, xattrs, header, omap = read_object(os.path.join(base, d))
            rec.update(size=len(data), data_sha256=rvdigest.data_sha256(data),
                       xattrs_sha256=rvdigest.xattrs_sha256(xattrs),
                       omap_sha256=rvdigest.omap_sha256(header, omap),
                       user_xattrs=len(xattrs), omap_keys=len(omap), read_ok=True)
            if export:
                od = os.path.join(export, str(nexp))
                os.makedirs(od)
                with open(os.path.join(od, "data"), "wb") as f:
                    f.write(data)
                json.dump({k: v.hex() for k, v in xattrs.items()},
                          open(os.path.join(od, "xattrs.json"), "w"))
                json.dump({"header": header.hex(), "kv": {k: v.hex() for k, v in omap.items()}},
                          open(os.path.join(od, "omap.json"), "w"))
                json.dump(rec, open(os.path.join(od, "meta.json"), "w"))
                nexp += 1
        except OSError as ex:
            rec.update(read_ok=False, error=str(ex))
        print(json.dumps(rec))
    return nobj, ntemp, nexp


def scan_retired(mnt, osd, pgids, export, sample, pg_objects=False):
    nexp = 0
    for coll in sorted(os.listdir(mnt)):
        m = PG_COLL.match(coll)
        if not m:
            continue
        pgid = coll[:-len("_head")]
        if pgids and pgid not in pgids:
            continue
        mk = os.path.join(mnt, coll, "pgmeta", "omap", RETIRED_KEY)
        if not os.path.exists(mk):
            if pgids:   # asked for this PG, and it is here but not retired
                rec = {"kind": "pg_collection", "osd": osd, "coll": coll, "pgid": pgid, "retired": False}
                if pg_objects:
                    rec["objects"], rec["temp_objects"], nexp = scan_objects(
                        mnt, osd, coll, pgid, "pg_object", export, sample, nexp)
                print(json.dumps(rec))
            continue
        marker = dict(l.split("=", 1) for l in read_file(mk).decode().splitlines() if "=" in l)
        if POOLS is not None and marker.get("pool", m.group(1)) not in POOLS:
            continue
        if "pool_name" in marker:
            marker["pool_name_decoded"] = bytes.fromhex(marker["pool_name"]).decode(errors="replace")
        nobj, ntemp, nexp = scan_objects(mnt, osd, coll, pgid, "retired_object", export, sample, nexp)
        print(json.dumps({"kind": "retired_collection", "osd": osd, "coll": coll, "pgid": pgid,
                          "marker": marker, "objects": nobj, "temp_objects": ntemp}))


def mount_is_ro(mnt):
    mnt = os.path.realpath(mnt)
    with open("/proc/mounts") as f:
        for line in f:
            fields = line.split()
            if fields[1] == mnt:
                return "ro" in fields[3].split(",")
    return False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cot")
    ap.add_argument("path")
    ap.add_argument("osd", type=int)
    ap.add_argument("mnt")
    ap.add_argument("--retired", action="store_true")
    ap.add_argument("--retired-only", action="store_true")
    ap.add_argument("--export")
    ap.add_argument("--export-vault", help="write every intact vault entry (of --pools) to "
                    "DIR/<vname>/{data,xattrs.json,omap.json,meta.json} for an offline restore")
    ap.add_argument("--pgids", default="")
    ap.add_argument("--sample", type=int)
    ap.add_argument("--pg-objects", action="store_true")
    ap.add_argument("--vault-digests", action="store_true",
                    help="also digest each vault entry's user xattrs and omap")
    ap.add_argument("--pools", help="comma-separated pool IDs: skip every other pool's "
                    "entries, records and retired collections")
    ap.add_argument("--list-only", action="store_true",
                    help="no data reads: identity, rv.* attributes and size only")
    ap.add_argument("--rv-clock", action="store_true",
                    help="also print the rc vault clock's persisted values (rvctl_clock)")
    ap.add_argument("--rv-dyn", action="store_true",
                    help="also print the dyn build's control objects (counters, triggers)")
    ap.add_argument("--rv-ctl", action="store_true",
                    help="also list every rvctl_* control object and the stored policy text")
    a = ap.parse_args()
    global LIST_ONLY
    LIST_ONLY = a.list_only
    global POOLS
    POOLS = set(a.pools.split(",")) if a.pools else None
    os.makedirs(a.mnt, exist_ok=True)
    proc = subprocess.Popen([a.cot, "--data-path", a.path, "--op", "fuse", "--mountpoint", a.mnt],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        # a large store under load can take minutes to mount (r06 run 8 on 11-18 timed
        # out at the old 30 s): wait up to RV_SCAN_MOUNT_S, or until the tool exits
        t_end = time.time() + float(os.environ.get("RV_SCAN_MOUNT_S", "300"))
        while not os.path.ismount(a.mnt):
            if proc.poll() is not None or time.time() > t_end:
                print(json.dumps({"osd": a.osd, "error": "fuse mount failed",
                                  "tool_exit": proc.poll()}))
                sys.exit(1)
            time.sleep(0.5)
        if os.geteuid() == 0:
            # -i: no mount.fuse.* helper (the FuseStore fs type is fuse.foo)
            subprocess.run(["mount", "-i", "-o", "remount,bind,ro", a.mnt], capture_output=True)
            if not mount_is_ro(a.mnt):
                print(json.dumps({"osd": a.osd, "error": "read-only remount failed"}))
                sys.exit(1)
        if a.rv_clock:
            scan_clock(os.path.join(a.mnt, "meta", "all"), a.osd)
        if a.rv_dyn:
            scan_dyn(os.path.join(a.mnt, "meta", "all"), a.osd)
        if a.rv_ctl:
            scan_ctl(os.path.join(a.mnt, "meta", "all"), a.osd)
        if not a.retired_only:
            scan_vault(os.path.join(a.mnt, "meta", "all"), a.osd, a.vault_digests, a.export_vault)
        if a.retired or a.retired_only:
            pgids = set(filter(None, a.pgids.split(",")))
            scan_retired(a.mnt, a.osd, pgids, a.export, a.sample, a.pg_objects)
    finally:
        subprocess.run(["fusermount", "-u", a.mnt], capture_output=True)
        try:
            proc.wait(timeout=60)
        except subprocess.TimeoutExpired:
            # never SIGKILL the tool holding a store: detach lazily and let it exit
            subprocess.run(["fusermount", "-uz", a.mnt], capture_output=True)
            proc.wait()


if __name__ == "__main__":
    main()
    if EXPORT_ERRORS:
        print(json.dumps({"export_errors": len(EXPORT_ERRORS), "first": EXPORT_ERRORS[:3]}), file=sys.stderr)
        sys.exit(2)
