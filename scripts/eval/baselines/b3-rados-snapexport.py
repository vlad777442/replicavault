#!/usr/bin/env python3
"""Export one pool snapshot of a librados pool to a file, and import such a file.

    b3-rados-snapexport.py export <pool> <snapshot> FILE [--conf C] [--id ID]
    b3-rados-snapexport.py import <pool> FILE            [--conf C] [--id ID]

Why not `rados -s <snapshot> export`: a listing at a snapshot also names objects that only an
older snapshot still holds, and rados export aborts on the first of them (ENOENT). This tool
reads the same objects in the same way, one at a time, and skips a name that does not exist
at the snapshot. At a snapshot that is a final answer, as long as the snapshot itself exists,
so the export fails unless the snapshot is still there, with the same id, at the end.

Copied: data, xattrs, omap keys and values, namespace, locator key. Not copied: omap headers.
FILE: per object one JSON line, then its data; the last line has the counts, so a cut file is
detected on import. Prints one JSON line: objects, bytes, skipped (names not in the snapshot).
"""
import argparse
import base64
import json
import sys

import rados

CHUNK = 4 << 20


def b64(b):
    return base64.b64encode(b).decode()


def connect(a):
    c = rados.Rados(conffile=a.conf, rados_id=a.id)
    c.connect(timeout=30)
    return c


def snap_id(a):
    """from a new connection, so from a current OSD map"""
    c = connect(a)
    try:
        with c.open_ioctx(a.pool) as io:
            return io.lookup_snap(a.snap).snap_id
    finally:
        c.shutdown()


def omap(io, name):
    out, after = {}, ""
    while True:
        with rados.ReadOpCtx() as op:
            it, _ = io.get_omap_vals(op, after, "", 1000)
            io.operate_read_op(op, name)
            got = list(it)
        if not got:
            return out
        out.update((k, b64(v)) for k, v in got)
        after = got[-1][0]


def cmd_export(a):
    sid = snap_id(a)
    c = connect(a)
    n = size = skipped = 0
    with c.open_ioctx(a.pool) as ls, c.open_ioctx(a.pool) as io, open(a.file, "wb") as f:
        ls.set_namespace(rados.LIBRADOS_ALL_NSPACES)
        ls.set_read(sid)
        io.set_read(sid)
        for o in ls.list_objects():
            io.set_namespace(o.nspace or "")
            io.set_locator_key(o.locator_key or "")
            try:
                length, _ = io.stat(o.key)
            except rados.ObjectNotFound:
                skipped += 1
                continue
            # it exists at the snapshot: from here on, any error is a failed export
            h = {"name": o.key, "nspace": o.nspace or "", "locator": o.locator_key or "", "size": length,
                 "xattrs": {k: b64(v) for k, v in io.get_xattrs(o.key)}, "omap": omap(io, o.key)}
            f.write(json.dumps(h).encode() + b"\n")
            off = 0
            while off < length:
                d = io.read(o.key, min(CHUNK, length - off), off)
                if not d:
                    raise RuntimeError("%s: short read at %d of %d" % (o.key, off, length))
                f.write(d)
                off += len(d)
            n += 1
            size += length
        f.write(json.dumps({"end": True, "objects": n, "bytes": size}).encode() + b"\n")
    c.shutdown()
    if snap_id(a) != sid:
        raise RuntimeError("snapshot %s changed during the export" % a.snap)
    print(json.dumps({"snap": a.snap, "snap_id": sid, "objects": n, "bytes": size, "skipped": skipped}))


def cmd_import(a):
    c = connect(a)
    n = size = 0
    with c.open_ioctx(a.pool) as io, open(a.file, "rb") as f:
        while True:
            line = f.readline()
            if not line:
                raise RuntimeError("the file ends early, after %d objects" % n)
            h = json.loads(line)
            if h.get("end"):
                if (h["objects"], h["bytes"]) != (n, size):
                    raise RuntimeError("counts differ: %s, read %d objects, %d bytes" % (h, n, size))
                break
            io.set_namespace(h["nspace"])
            io.set_locator_key(h["locator"])
            io.write_full(h["name"], b"")
            off = 0
            while off < h["size"]:
                d = f.read(min(CHUNK, h["size"] - off))
                if not d:
                    raise RuntimeError("the file ends early, in %s" % h["name"])
                io.write(h["name"], d, off)
                off += len(d)
            for k, v in h["xattrs"].items():
                io.set_xattr(h["name"], k, base64.b64decode(v))
            if h["omap"]:
                with rados.WriteOpCtx() as op:
                    io.set_omap(op, tuple(h["omap"]), tuple(base64.b64decode(v) for v in h["omap"].values()))
                    io.operate_write_op(op, h["name"])
            n += 1
            size += off
    c.shutdown()
    print(json.dumps({"objects": n, "bytes": size}))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="cmd", required=True)
    p = sp.add_parser("export"); p.add_argument("pool"); p.add_argument("snap"); p.add_argument("file"); p.set_defaults(fn=cmd_export)
    q = sp.add_parser("import"); q.add_argument("pool"); q.add_argument("file"); q.set_defaults(fn=cmd_import)
    for x in (p, q):
        x.add_argument("--conf", default="/etc/ceph/ceph.conf")
        x.add_argument("--id", default="admin")
    a = ap.parse_args()
    try:
        a.fn(a)
    except Exception as e:
        sys.exit("error: %s: %s" % (type(e).__name__, e))


if __name__ == "__main__":
    main()
