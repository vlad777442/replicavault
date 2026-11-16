#!/usr/bin/env python3
"""Read-only vault census of one stopped OSD (rc Phase 0).

  rc-census.py <ceph-objectstore-tool> <osd-data-path> <osd-id> <mountpoint>

Mounts the store through FuseStore, remounts it read-only (must run as root), and prints
one JSON summary: vault entries by kind, records, retired collections, their logical
bytes (stat, no data read) and record retained bytes (omap 'd' ranges, 4 KiB rounded),
the set of rv.* xattr names seen per kind, and the newest/oldest entry times.
"""
import json, os, re, subprocess, sys, time
from collections import Counter, defaultdict

PG_COLL = re.compile(r"^(\d+)\.([0-9a-f]+)(s\d+)?_head$")


def rd(p):
    with open(p, "rb") as f:
        return f.read()


def mount_is_ro(mnt):
    mnt = os.path.realpath(mnt)
    for line in open("/proc/mounts"):
        f = line.split()
        if f[1] == mnt:
            return "ro" in f[3].split(",")
    return False


def r4k(off, ln):
    a = off & ~4095
    b = (off + ln + 4095) & ~4095
    return b - a


def census(mnt, osd):
    out = {"osd": osd}
    kinds = Counter(); kbytes = Counter(); attrsets = defaultdict(Counter)
    times = defaultdict(list); rec_d = 0; rec_h = 0; rec_s = 0; rec_epochs = Counter()
    base = os.path.join(mnt, "meta", "all")
    meta_total = 0
    for d in os.listdir(base):
        meta_total += 1
        if ":replicavault::" not in d:
            continue
        vname = d.split("::", 1)[1].rsplit(":", 1)[0]
        if vname.startswith("rvctl_"):
            kinds["control"] += 1   # rc vault clock / counters, not an entry
            continue
        e = os.path.join(base, d)
        names = [a for a in os.listdir(os.path.join(e, "attr")) if a.startswith("rv.")]
        if vname.startswith("rvow1_"):
            k = "record"
            rec_epochs[vname.split("_")[1]] += 1
            od = os.path.join(e, "omap")
            if os.path.isdir(od):
                for key in os.listdir(od):
                    if not key.startswith("r"):
                        continue
                    v = rd(os.path.join(od, key)).split(b"\0")[0].decode()
                    # "<len> d|h|c", or "<len> s <head|snap>" (rc reference)
                    ln, t = v.split()[:2]
                    off = int(key[1:], 16); ln = int(ln, 16)
                    if t in ("d", "c"):
                        rec_d += r4k(off, ln)
                    elif t == "s":
                        rec_s += ln
                    else:
                        rec_h += ln
            for a in ("rv.ow.created_at",):
                if a in names:
                    times[k].append(rd(os.path.join(e, "attr", a)).decode())
        else:
            reason = rd(os.path.join(e, "attr", "rv.reason")).decode() if "rv.reason" in names else "-"
            path = rd(os.path.join(e, "attr", "rv.path")).decode() if "rv.path" in names else "-"
            k = f"entry:{reason}:{path}"
            if "rv.vaulted_at" in names:
                times["entry"].append(rd(os.path.join(e, "attr", "rv.vaulted_at")).decode())
        kinds[k] += 1
        kbytes[k] += os.stat(os.path.join(e, "data")).st_size
        attrsets[k][",".join(sorted(names))] += 1
    out["meta_objects"] = meta_total
    out["kinds"] = dict(kinds)
    out["logical_bytes"] = dict(kbytes)
    out["record_retained_bytes_4k"] = rec_d
    out["record_reference_bytes"] = rec_s
    out["record_hole_bytes"] = rec_h
    out["record_epochs"] = len(rec_epochs)
    out["attrsets"] = {k: dict(v) for k, v in attrsets.items()}
    out["times"] = {k: {"n": len(v), "min": min(v), "max": max(v)} for k, v in times.items() if v}
    rc = []
    for coll in sorted(os.listdir(mnt)):
        if not PG_COLL.match(coll):
            continue
        mk = os.path.join(mnt, coll, "pgmeta", "omap", "_rv_retired")
        if not os.path.exists(mk):
            continue
        marker = dict(l.split("=", 1) for l in rd(mk).decode().splitlines() if "=" in l)
        cb = os.path.join(mnt, coll, "all")
        n = 0; b = 0
        for d in os.listdir(cb):
            n += 1
            try:
                b += os.stat(os.path.join(cb, d, "data")).st_size
            except OSError:
                pass
        rc.append({"coll": coll, "objects": n, "bytes": b, "marker_keys": sorted(marker)})
    out["retired_collections"] = len(rc)
    out["retired_objects"] = sum(x["objects"] for x in rc)
    out["retired_bytes"] = sum(x["bytes"] for x in rc)
    out["retired_pools"] = sorted({x["coll"].split(".")[0] for x in rc}, key=int)
    out["retired_marker_keys"] = sorted({k for x in rc for k in x["marker_keys"]})
    return out


def main():
    cot, path, osd, mnt = sys.argv[1], sys.argv[2], int(sys.argv[3]), sys.argv[4]
    os.makedirs(mnt, exist_ok=True)
    t0 = time.time()
    proc = subprocess.Popen([cot, "--data-path", path, "--op", "fuse", "--mountpoint", mnt],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(120):
            if os.path.ismount(mnt):
                break
            time.sleep(0.5)
        else:
            print(json.dumps({"osd": osd, "error": "fuse mount failed"})); sys.exit(1)
        subprocess.run(["mount", "-i", "-o", "remount,bind,ro", mnt], capture_output=True)
        if not mount_is_ro(mnt):
            print(json.dumps({"osd": osd, "error": "read-only remount failed"})); sys.exit(1)
        out = census(mnt, osd)
        out["scan_seconds"] = round(time.time() - t0, 1)
        print(json.dumps(out))
    finally:
        subprocess.run(["fusermount", "-u", mnt], capture_output=True)
        try:
            proc.wait(timeout=120)
        except subprocess.TimeoutExpired:
            subprocess.run(["fusermount", "-uz", mnt], capture_output=True)
            proc.wait()


if __name__ == "__main__":
    main()
