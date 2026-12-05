#!/usr/bin/env python3
"""B3 for RGW, on node5: a pull-based, versioned, immutable copy of primary buckets.

node5 pulls each primary bucket with rclone, as the read-only primary user b3reader, into a
bucket of its own RGW that has S3 Object Lock in COMPLIANCE mode with a default retention.
Every sync leaves the previous versions in place (an overwrite or delete on the primary
becomes a new version or a delete marker on node5; the locked versions stay), so a checkpoint
is restored as of its completion time with rclone --s3-version-at. The primary's admin holds
no credential for node5's RGW; it can only stop the pull (revoke b3reader, delete the bucket),
which `status` reports.

    b3-rgw-checkpoint.py init    <bucket> [--lock-days 7]
    b3-rgw-checkpoint.py sync    <bucket>
    b3-rgw-checkpoint.py list    <bucket>
    b3-rgw-checkpoint.py status  <bucket> --interval SECONDS
    b3-rgw-checkpoint.py restore <bucket> --at CHECKPOINT_ID|latest|ISO --to DIR|REMOTE:BUCKET
                                 [--manifest-out R.json]

Remotes in /root/.config/rclone/rclone.conf (b3-rgw-setup.sh): prim (primary RGW, b3reader)
and vault (node5's RGW, b3vault). The vault bucket of <bucket> is b3-<bucket>. Every sync
attempt, failed or not, is one JSON line in /root/b3-rgw-checkpoints.jsonl:
  source_time  when the sync started listing the primary (no object written after it is in
               the checkpoint; objects written during the sync may or may not be)
  completed    when the sync finished: the time the checkpoint is restored at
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

LOG = "/root/b3-rgw-checkpoints.jsonl"
RCLONE_CONF = "/root/.config/rclone/rclone.conf"


def iso(t):
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(t)) + ".%03dZ" % int((t % 1) * 1000)


def vault_client():
    import boto3
    from botocore.config import Config
    c = configparser.ConfigParser()
    c.read(RCLONE_CONF)
    v = c["vault"]
    return boto3.client("s3", endpoint_url=v["endpoint"], aws_access_key_id=v["access_key_id"],
                        aws_secret_access_key=v["secret_access_key"], region_name="default",
                        config=Config(s3={"addressing_style": "path"}))


def records(bucket):
    out = []
    if os.path.exists(LOG):
        for line in open(LOG):
            r = json.loads(line)
            if r["bucket"] == bucket:
                out.append(r)
    return out


def rclone(args):
    cmd = ["rclone", "--config", RCLONE_CONF, "--s3-no-check-bucket", "--stats-one-line",
           "--stats", "0", "-v"] + args
    t = time.time()
    p = subprocess.run(cmd, capture_output=True, text=True)
    return p, time.time() - t


def cmd_init(a):
    cl = vault_client()
    vb = "b3-" + a.bucket
    cl.create_bucket(Bucket=vb, ObjectLockEnabledForBucket=True)
    cl.put_object_lock_configuration(Bucket=vb, ObjectLockConfiguration={
        "ObjectLockEnabled": "Enabled",
        "Rule": {"DefaultRetention": {"Mode": "COMPLIANCE", "Days": a.lock_days}}})
    print(json.dumps({"vault_bucket": vb,
                      "lock": cl.get_object_lock_configuration(Bucket=vb)["ObjectLockConfiguration"],
                      "versioning": cl.get_bucket_versioning(Bucket=vb).get("Status")}))


def cmd_sync(a):
    vb = "b3-" + a.bucket
    t0 = time.time()
    p, dt = rclone(["sync", "prim:" + a.bucket, "vault:" + vb])
    t1 = time.time()
    tail = (p.stderr or "").strip().splitlines()
    rec = {"id": "%s-%d" % (a.bucket, int(t0)), "bucket": a.bucket, "vault_bucket": vb,
           "ok": p.returncode == 0, "rc": p.returncode,
           "source_time": t0, "source_time_iso": iso(t0), "completed": t1, "completed_iso": iso(t1),
           "seconds": dt, "copied": sum(1 for l in tail if ": Copied" in l),
           "deleted": sum(1 for l in tail if ": Deleted" in l),
           "node": socket.gethostname(), "tail": tail[-3:]}
    with open(LOG, "a") as f:
        f.write(json.dumps(rec) + "\n")
        f.flush()
        os.fsync(f.fileno())
    print(json.dumps({k: rec[k] for k in ("id", "ok", "source_time_iso", "completed_iso",
                                          "seconds", "copied", "deleted")}))
    sys.exit(0 if rec["ok"] else 1)


def cmd_list(a):
    for r in records(a.bucket):
        print(json.dumps({k: r[k] for k in ("id", "ok", "source_time_iso", "completed_iso",
                                            "copied", "deleted")}))


def cmd_status(a):
    rs = records(a.bucket)
    ok = [r for r in rs if r["ok"]]
    now = time.time()
    age = now - ok[-1]["completed"] if ok else None
    failing = len(rs) - (rs.index(ok[-1]) + 1) if ok else len(rs)
    alert = age is None or age > 2 * a.interval
    print(json.dumps({"bucket": a.bucket, "last_ok": ok[-1]["id"] if ok else None,
                      "age_seconds": age, "failed_since_last_ok": failing, "alert": alert}))
    sys.exit(2 if alert else 0)


def pick(bucket, at):
    rs = [r for r in records(bucket) if r["ok"]]
    if at == "latest":
        return rs[-1]
    for r in rs:
        if r["id"] == at:
            return r
    sys.exit("no successful checkpoint %s for %s" % (at, bucket))


def cmd_restore(a):
    if a.at[0].isdigit() and "T" in a.at:
        when, rec = a.at, None
    else:
        rec = pick(a.bucket, a.at)
        when = rec["completed_iso"]
    t0 = time.time()
    p, dt = rclone(["copy", "--s3-version-at", when, "vault:b3-" + a.bucket, a.to])
    res = {"bucket": a.bucket, "checkpoint": rec["id"] if rec else None, "version_at": when,
           "source_time": rec["source_time"] if rec else None, "to": a.to, "ok": p.returncode == 0,
           "restore_seconds": dt, "started": t0, "tail": (p.stderr or "").strip().splitlines()[-3:]}
    if a.manifest_out and ":" not in a.to:
        items = {}
        for d, _, files in os.walk(a.to):
            for f in files:
                path = os.path.join(d, f)
                b = open(path, "rb").read()
                items[os.path.relpath(path, a.to)] = {"exists": True, "size": len(b),
                                                      "sha256": hashlib.sha256(b).hexdigest()}
        with open(a.manifest_out, "w") as f:
            json.dump({"kind": "rgw", "source": "readback", "target": {"b3_restore": res},
                       "node": socket.gethostname(), "time": {"unix": time.time()},
                       "items": items}, f, indent=1)
    print(json.dumps({k: res[k] for k in ("checkpoint", "version_at", "ok", "restore_seconds")}))
    sys.exit(0 if res["ok"] else 1)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="cmd", required=True)
    p = sp.add_parser("init"); p.add_argument("bucket"); p.add_argument("--lock-days", type=int, default=7)
    p.set_defaults(fn=cmd_init)
    p = sp.add_parser("sync"); p.add_argument("bucket"); p.set_defaults(fn=cmd_sync)
    p = sp.add_parser("list"); p.add_argument("bucket"); p.set_defaults(fn=cmd_list)
    p = sp.add_parser("status"); p.add_argument("bucket"); p.add_argument("--interval", type=float, required=True)
    p.set_defaults(fn=cmd_status)
    p = sp.add_parser("restore"); p.add_argument("bucket"); p.add_argument("--at", required=True)
    p.add_argument("--to", required=True); p.add_argument("--manifest-out")
    p.set_defaults(fn=cmd_restore)
    a = ap.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()
