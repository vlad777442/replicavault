#!/usr/bin/env python3
"""B3 for raw librados pools, on node5: scheduled `rados export` into immutable storage.

node5 reads the primary pool with a read-only cephx key (/etc/ceph/primary/: mon 'allow r',
osd 'allow r pool=<pool>'), exports it with `rados export` (objects, xattrs, omap), and uploads
the dump as one object into node5's bucket b3-rados, which has S3 Object Lock in COMPLIANCE mode
(key <pool>/<checkpoint id>.dump). Each checkpoint is a full export: Ceph has no incremental
export for librados pools. The primary holds no credential for node5.

    b3-rados-checkpoint.py init                 [--lock-days 7]
    b3-rados-checkpoint.py sync    <pool> [--snap b1-<unix time>]
    b3-rados-checkpoint.py list    <pool>
    b3-rados-checkpoint.py status  <pool> --interval SECONDS
    b3-rados-checkpoint.py fetch   <pool> --at ID|latest --to FILE
        Download a checkpoint's dump. Restore: `rados -p <new pool> import FILE` on a host
        with write access to the primary (the defender's), then read back and check.

--snap exports that pool snapshot, taken on the primary's own schedule (b1-snapshots.py), with
b3-rados-snapexport.py: a point-in-time copy that completes while clients delete objects
(rados export aborts on a listed object that is gone, with or without -s). Restore such a dump
with `b3-rados-snapexport.py import`. source_time is then the snapshot's creation time.

Every attempt is a JSON line in /root/b3-rados-checkpoints.jsonl. source_time is when the
export started; the export is not a point-in-time snapshot of the pool, so an object changed
during the export may be in either state. completed is when the upload finished.
"""
import argparse
import configparser
import hashlib
import json
import os
import socket
import subprocess
import sys
import time

LOG = "/root/b3-rados-checkpoints.jsonl"
RCLONE_CONF = "/root/.config/rclone/rclone.conf"
PRIMARY = ["-c", "/etc/ceph/primary/ceph.conf", "--id", "b3export"]
BUCKET = "b3-rados"
SNAPEXPORT = "/root/b3-rados-snapexport.py"
SPOOL = "/var/tmp/b3-rados"


def iso(t):
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(t)) + ".%03dZ" % int((t % 1) * 1000)


def vault():
    import boto3
    from botocore.config import Config
    c = configparser.ConfigParser()
    c.read(RCLONE_CONF)
    v = c["vault"]
    return boto3.client("s3", endpoint_url=v["endpoint"], aws_access_key_id=v["access_key_id"],
                        aws_secret_access_key=v["secret_access_key"], region_name="default",
                        config=Config(s3={"addressing_style": "path"}))


def records(pool):
    if not os.path.exists(LOG):
        return []
    return [r for r in map(json.loads, open(LOG)) if r["pool"] == pool]


def cmd_init(a):
    cl = vault()
    cl.create_bucket(Bucket=BUCKET, ObjectLockEnabledForBucket=True)
    cl.put_object_lock_configuration(Bucket=BUCKET, ObjectLockConfiguration={
        "ObjectLockEnabled": "Enabled",
        "Rule": {"DefaultRetention": {"Mode": "COMPLIANCE", "Days": a.lock_days}}})
    print(json.dumps(cl.get_object_lock_configuration(Bucket=BUCKET)["ObjectLockConfiguration"]))


def cmd_sync(a):
    os.makedirs(SPOOL, mode=0o700, exist_ok=True)
    t0 = time.time()
    cid = "%s-%d" % (a.pool, int(t0))
    src = float(a.snap.rsplit("-", 1)[1]) if a.snap else t0
    path = os.path.join(SPOOL, cid + ".dump")
    rec = {"id": cid, "pool": a.pool, "source_time": src, "source_time_iso": iso(src),
           "started": t0, "snap": a.snap,
           "node": socket.gethostname(), "ok": False}
    if a.snap:
        cmd = [sys.executable, SNAPEXPORT, "export", a.pool, a.snap, path] + ["--conf" if x == "-c" else x for x in PRIMARY]
    else:
        cmd = ["rados"] + PRIMARY + ["-p", a.pool, "export", path]
    p = subprocess.run(cmd, capture_output=True, text=True)
    t1 = time.time()
    rec.update({"export_rc": p.returncode, "export_seconds": t1 - t0,
                "export_tail": (p.stdout + p.stderr).strip().splitlines()[-2:]})
    if p.returncode == 0:
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for b in iter(lambda: f.read(1 << 20), b""):
                h.update(b)
        rec.update({"bytes": os.path.getsize(path), "sha256": h.hexdigest(),
                    "key": "%s/%s.dump" % (a.pool, cid)})
        try:
            cl = vault()
            cl.upload_file(path, BUCKET, rec["key"])
            hd = cl.head_object(Bucket=BUCKET, Key=rec["key"])
            rec.update({"ok": True, "version_id": hd.get("VersionId"),
                        "lock_mode": hd.get("ObjectLockMode"),
                        "lock_until": str(hd.get("ObjectLockRetainUntilDate"))})
        except Exception as e:
            rec["upload_error"] = str(e)[:300]
    if os.path.exists(path):
        os.unlink(path)
    t2 = time.time()
    rec.update({"completed": t2, "completed_iso": iso(t2), "seconds": t2 - t0})
    with open(LOG, "a") as f:
        f.write(json.dumps(rec) + "\n")
        f.flush()
        os.fsync(f.fileno())
    print(json.dumps({k: rec.get(k) for k in ("id", "ok", "source_time_iso", "completed_iso",
                                              "seconds", "bytes", "lock_mode", "lock_until")}))
    sys.exit(0 if rec["ok"] else 1)


def cmd_list(a):
    for r in records(a.pool):
        print(json.dumps({k: r.get(k) for k in ("id", "ok", "source_time_iso", "completed_iso", "bytes")}))


def cmd_status(a):
    rs = records(a.pool)
    ok = [r for r in rs if r["ok"]]
    age = time.time() - ok[-1]["completed"] if ok else None
    alert = age is None or age > 2 * a.interval
    print(json.dumps({"pool": a.pool, "last_ok": ok[-1]["id"] if ok else None,
                      "age_seconds": age, "failed_since_last_ok": len(rs) - (rs.index(ok[-1]) + 1) if ok else len(rs),
                      "alert": alert}))
    sys.exit(2 if alert else 0)


def cmd_fetch(a):
    ok = [r for r in records(a.pool) if r["ok"]]
    rec = ok[-1] if a.at == "latest" else next((r for r in ok if r["id"] == a.at), None)
    if not rec:
        sys.exit("no successful checkpoint %s for %s" % (a.at, a.pool))
    t0 = time.time()
    vault().download_file(BUCKET, rec["key"], a.to, ExtraArgs={"VersionId": rec["version_id"]})
    h = hashlib.sha256(open(a.to, "rb").read()).hexdigest()
    print(json.dumps({"checkpoint": rec["id"], "source_time_iso": rec["source_time_iso"],
                      "bytes": os.path.getsize(a.to), "sha256_ok": h == rec["sha256"],
                      "fetch_seconds": time.time() - t0}))
    sys.exit(0 if h == rec["sha256"] else 1)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="cmd", required=True)
    p = sp.add_parser("init"); p.add_argument("--lock-days", type=int, default=7); p.set_defaults(fn=cmd_init)
    p = sp.add_parser("sync"); p.add_argument("pool"); p.add_argument("--snap"); p.set_defaults(fn=cmd_sync)
    p = sp.add_parser("list"); p.add_argument("pool"); p.set_defaults(fn=cmd_list)
    p = sp.add_parser("status"); p.add_argument("pool"); p.add_argument("--interval", type=float, required=True)
    p.set_defaults(fn=cmd_status)
    p = sp.add_parser("fetch"); p.add_argument("pool"); p.add_argument("--at", required=True)
    p.add_argument("--to", required=True); p.set_defaults(fn=cmd_fetch)
    a = ap.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()
