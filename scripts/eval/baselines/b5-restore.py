#!/usr/bin/env python3
"""B5 restore: objects back from root-taken LVM snapshots of the OSDs (config A5, rv-b5).

Object-level only (plan §2: claim only what ceph-objectstore-tool supports). For each OSD:
expose a writable copy of its snapshot pair (block and DB, taken in one frozen instant),
build a scratch OSD dir on it, run a deep fsck, list the pool's objects, and read every
manifest object not yet recovered (get-bytes), comparing it with the client's sha256.
The live OSDs keep running: only the snapshot copies are opened.

  b5-restore.py --tag TAG --pool NAME --manifest M.json --out R.json [--osds 0,1,...]
                [--no-fsck] [--all-osds] [--keep]
Run on node0 (sudo -E, rv-env): reads the pool id from the cluster, ssh to the OSD hosts.
"""
import argparse
import hashlib
import json
import os
import subprocess
import sys
import time

CEPH = "/usr/local/bin/ceph"


def sh(cmd, check=True, timeout=7200, inp=None):
    if cmd[0] in ("ssh", "scp") and os.geteuid() == 0 and os.environ.get("SUDO_USER"):
        cmd = ["sudo", "-u", os.environ["SUDO_USER"]] + cmd
    r = subprocess.run(cmd, capture_output=True, timeout=timeout, input=inp)
    if check and r.returncode != 0:
        raise RuntimeError("%s: rc=%d %s" % (" ".join(cmd)[:200], r.returncode, r.stderr.decode(errors="replace")[-400:]))
    return r


def on(h, script, check=True, timeout=7200):
    return sh(["ssh", "-n", "root@" + h, ". /usr/local/lib/rv-env; " + script], check=check, timeout=timeout)


def cj(*a):
    return json.loads(sh([CEPH] + list(a) + ["-f", "json"]).stdout)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--tag", help="one snapshot tag on every host (b5-verify)")
    ap.add_argument("--before", type=float, help="per host, the newest auto_ snapshot taken before this "
                    "time (epoch s): the scheduled timers are not synchronized across hosts")
    ap.add_argument("--pool", required=True)
    ap.add_argument("--manifest", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--osds")
    ap.add_argument("--no-fsck", action="store_true")
    ap.add_argument("--all-osds", action="store_true", help="open (and fsck) every OSD's snapshot, "
                    "even after every object is recovered")
    ap.add_argument("--keep", action="store_true", help="leave the scratch dirs and w_ snapshots")
    a = ap.parse_args()
    if (a.tag is None) == (a.before is None):   # exactly one of the two
        ap.error("give --tag or --before")
    t_start = time.time()
    man = json.load(open(a.manifest))
    want = {n: it for n, it in man["items"].items() if it.get("exists", True)}
    pid = [p["pool_id"] for p in cj("osd", "pool", "ls", "detail") if p["pool_name"] == a.pool][0]
    osds = a.osds.split(",") if a.osds else [str(o) for o in cj("osd", "ls")]
    got, per_osd, copies, tags = {}, {}, {}, {}

    def host_tag(h):
        if a.tag:
            return a.tag
        if h not in tags:
            r = on(h, "rv-b5 list", check=False)
            tl = {}
            for line in r.stdout.decode().split("\n"):
                if line.strip():
                    x = json.loads(line)
                    if x["tag"].startswith("auto_"):
                        tl[x["tag"]] = int(x["tag"][5:])
            ok = [t for t, ts in tl.items() if ts < a.before]
            tags[h] = {"tag": max(ok, key=tl.get) if ok else None, "rc": r.returncode,
                       "err": r.stderr.decode(errors="replace")[-300:], "all": sorted(tl)}
        return tags[h]["tag"]
    for o in osds:
        if len(got) == len(want) and not a.all_osds:
            break
        h = cj("osd", "find", o)["host"]
        rec = {"host": h, "t0": time.time()}
        links = on(h, "readlink /var/lib/ceph/osd/ceph-%s/block; readlink /var/lib/ceph/osd/ceph-%s/block.db" % (o, o)).stdout.decode().split()
        labels = [l.rsplit("rvb5top-", 1)[1] for l in links if "rvb5top-" in l]
        if len(labels) != 2:
            rec["error"] = "osd.%s is not on rv-b5 devices: %s" % (o, links)
            per_osd[o] = rec
            continue
        tag = host_tag(h)
        rec["tag"] = tag
        if tag is None:
            rec["error"] = "no snapshot before the incident on %s: %s" % (h, tags.get(h))
            per_osd[o] = rec
            continue
        d = "/var/tmp/b5r/%s-osd.%s" % (tag, o)
        try:
            blk = on(h, "rv-b5 expose %s %s" % (tag, labels[0])).stdout.decode().strip()
            db = on(h, "rv-b5 expose %s %s" % (tag, labels[1])).stdout.decode().strip()
            on(h, "set -e; rm -rf %s; mkdir -p %s; ln -s %s %s/block; ln -s %s %s/block.db; "
                  "for f in type fsid ceph_fsid whoami keyring; do cp /var/lib/ceph/osd/ceph-%s/$f %s/ 2>/dev/null || true; done"
               % (d, d, blk, d, db, d, o, d))
            rec["exposed"] = time.time()
            if not a.no_fsck:
                r = on(h, "set -o pipefail; ceph-bluestore-tool fsck --deep true --path %s 2>&1 | tail -3" % d, check=False)
                rec["fsck"] = r.stdout.decode()[-300:]
                rec["fsck_rc"] = r.returncode
                rec["fsck_done"] = time.time()
            r = on(h, "ceph-objectstore-tool --data-path %s --op list 2>/dev/null" % d, check=False)
            objs = []
            for line in r.stdout.decode().split("\n"):
                if line.startswith("["):
                    pg, oid = json.loads(line)
                    if pg.split(".")[0] == str(pid) and oid.get("snapid", -2) == -2 and oid["oid"] in want and (a.all_osds or oid["oid"] not in got):
                        objs.append((pg, oid))
            rec["listed"] = len(objs)
            for pg, oid in objs:
                spec = json.dumps(oid, separators=(",", ":"))
                r = sh(["ssh", "root@" + h, ". /usr/local/lib/rv-env; ceph-objectstore-tool --data-path %s --pgid %s '%s' get-bytes -" % (d, pg, spec)],
                       check=False)
                if r.returncode != 0:
                    continue
                hsh = hashlib.sha256(r.stdout).hexdigest()
                copies.setdefault(oid["oid"], []).append({"osd": o, "tag": tag, "sha256": hsh})
                if oid["oid"] in got:
                    continue
                got[oid["oid"]] = {"osd": o, "pgid": pg, "size": len(r.stdout), "sha256": hsh,
                                   "matches": hsh == want[oid["oid"]].get("sha256")}
            rec["read"] = time.time()
        except Exception as ex:
            rec["error"] = repr(ex)[-400:]
        finally:
            if not a.keep:
                on(h, "rm -rf %s; rv-b5 hide %s %s; rv-b5 hide %s %s" % (d, tag, labels[0], tag, labels[1]), check=False)
        per_osd[o] = rec
    ok = sum(1 for g in got.values() if g["matches"])
    out = {"tag": a.tag, "before": a.before, "host_tags": tags, "copies": copies, "pool": a.pool, "pool_id": pid, "manifest": a.manifest, "expected": len(want),
           "recovered": len(got), "matching": ok, "missing": sorted(set(want) - set(got)),
           "mismatching": sorted(n for n, g in got.items() if not g["matches"]),
           "seconds": time.time() - t_start, "per_osd": per_osd, "objects": got,
           "scope": "object bytes only (ceph-objectstore-tool get-bytes); xattrs and omap not compared"}
    with open(a.out, "w") as f:
        json.dump(out, f, indent=1)
    print(json.dumps({k: out[k] for k in ("expected", "recovered", "matching", "seconds")}))
    sys.exit(0 if ok == len(want) else 1)


if __name__ == "__main__":
    main()
