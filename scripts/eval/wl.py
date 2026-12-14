#!/usr/bin/env python3
"""Workload writer, client-side manifests and checker for the evaluation
(plan.md §8 item 2; CLAUDE.md Phase 2 step 3, ground rule 8).

Run on node0 as root, in the build's environment:
    sudo -E env PYTHONPATH=$PYTHONPATH LD_LIBRARY_PATH=$LD_LIBRARY_PATH \\
         python3 scripts/eval/wl.py <command> ...       (after `. /usr/local/lib/rv-env`)

RADOS objects
  rados-write   --pool P --prefix X --count N --size S [--seed K] [--ver V]
                [--names-from M.json] --out M.json
      Write N objects (or rewrite those named in M.json at version V) with
      seeded content; the manifest is what the client wrote, not a read-back.
  rados-modify  --pool P --manifest M.json --op overwrite|truncate|zero|append
                --fraction F [--off O --len L] [--seed K] --out M1.json
      A legitimate, acknowledged change to a fraction of the objects; M1 is
      the full expected state afterwards.
  rados-read    --pool P --manifest M.json [--pool-out Q] --out R.json
      Read back every object named in M (from pool P, or Q for a restore).

RBD images, with a guest filesystem (ext4 by default, as EVAL_CRITERIA_P0.md
specifies; xfs optional). Every RBD manifest also holds "image_objects": the
sha256 of every 4 MiB image object that is not all zeros, read through librbd
after the image is unmapped (EVAL_CRITERIA_P0.md, definition of M0 and M1).
  rbd-create    --pool P --image I --size G --files N [--file-size S] [--seed K]
                [--fs ext4|xfs] [--big-files 4 --big-size 12M] --out M0.json
      Create the image, map it (krbd), mkfs (ext4: inode tables and journal
      initialised up front, so nothing is written in the background later),
      write N files, fsync, freeze/thaw, unmap.
  rbd-modify    --pool P --image I --manifest M.json --fraction F | --files a,b
                [--off O --len L] [--seed K] --out M1.json
      Overwrite part of some files in place (O_DIRECT, fsync): a legitimate write.
  rbd-verify    --pool P --image I --out R.json [--keep-copy]
      For a restored image: hash its objects as restored; copy it (rbd cp)
      and on the copy: fsck -n (informational), mount rw to replay the
      journal, umount, fsck -fn (the criterion), mount ro, hash every file.
      The restored image itself is never written.
  rbd-extents   --pool P --image I --manifest M.json --out X.json
      Map every file's extents to RBD data objects and their acting sets:
      used by P0 to place writes that span objects with different primaries.

RGW objects (S3, boto3; credentials from /etc/ceph/rv-s3.json, root 0600,
written by scripts/eval/baselines/rgw-users.sh)
  rgw-write     --bucket B [--create] [--lock-days D] [--grant-read USER] --prefix X
                --count N --size S [--seed K] [--ver V] [--user U] --out M.json
  rgw-modify    --bucket B --manifest M.json --fraction F [--seed K] --out M1.json
      Overwrite whole objects (S3 has no partial writes): a legitimate write.
  rgw-read      --bucket B --manifest M.json [--endpoint URL] [--user U] --out R.json
  rgw-restore-versions --bucket B --manifest M.json --before T --out R.json
      B2: copy back the newest version before T of every key, then read it.

CephFS files (libcephfs, as client.admin; filesystem "cephfs")
  cephfs-write  --dir /D --count N --size S [--seed K] --out M.json
  cephfs-modify --dir /D --manifest M.json --fraction F [--seed K] --out M1.json
      Overwrite part of some files in place (fsync): a legitimate write.
  cephfs-read   --dir /D --manifest M.json [--fs NAME] --out R.json
Manifest item names are paths relative to the directory.

Checker
  check   --actual R.json --expect LABEL=M.json [--expect LABEL=M.json ...]
          [--destroyed NAMES.json] --out C.json
      Classify every item of the expected manifests in R: which expected
      manifests it matches exactly, or "neither", or "missing". For RBD,
      also whether the image as a whole matches exactly one manifest.

Every manifest records the fsid, the build, the node, wall and monotonic
time, and how it was produced (written by the client, or read back).
"""
import argparse
import hashlib
import json
import os
import random
import socket
import subprocess
import sys
import tempfile
import time

CONF = os.environ.get("RV_CEPH_CONF", "/etc/ceph/ceph.conf")
BLOCK = 4096
RBD_OBJ = 4 << 20


# ---------------------------------------------------------------- common

def now():
    return {"wall": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime()) + "Z",
            "unix": time.time(), "mono": time.monotonic()}


def build_info():
    for p in ("/opt/ceph/BUILDINFO", "/opt/ceph/share/BUILDINFO"):
        try:
            return open(p).read().strip()
        except OSError:
            pass
    return os.path.realpath("/opt/ceph")


def run(cmd, check=True, input=None):
    p = subprocess.run(cmd, input=input, capture_output=True, text=True)
    if check and p.returncode != 0:
        sys.exit("command failed (%d): %s\n%s%s" % (p.returncode, " ".join(cmd), p.stdout, p.stderr))
    return p


def data_for(seed, name, ver, size):
    return random.Random("%s:%s:%s" % (seed, name, ver)).randbytes(size)


def sha(b):
    return hashlib.sha256(b).hexdigest()


def block_digests(data):
    return "".join(hashlib.blake2b(data[i:i + BLOCK], digest_size=8).hexdigest()
                   for i in range(0, len(data), BLOCK))


def manifest(kind, target, source, items, cluster, extra=None):
    m = {"kind": kind, "target": target, "source": source, "time": now(),
         "fsid": cluster.get_fsid() if cluster else None, "build": build_info(),
         "node": socket.gethostname(), "items": items}
    if extra:
        m.update(extra)
    return m


def save(m, path):
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(m, f, indent=1, sort_keys=True)
        f.write("\n")
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def load(path):
    with open(path) as f:
        return json.load(f)


def connect():
    """A connected cluster handle that is shut down cleanly at exit: every ioctx it opened
    is closed, then the handle. Without this, Python finalized while librados threads were
    still running, and rados-write segfaulted (SIGSEGV in safe_timer) after its manifest
    was saved (c2/s3/r4, first attempt)."""
    import atexit
    import rados

    class Cluster(rados.Rados):
        def open_ioctx(self, *a, **kw):
            io = super().open_ioctx(*a, **kw)
            self._ioctxs.append(io)
            return io

    c = Cluster(conffile=CONF)
    c._ioctxs = []
    c.connect()

    def _shutdown():
        for io in reversed(c._ioctxs):
            try:
                io.close()
            except Exception:
                pass
        try:
            c.shutdown()
        except Exception:
            pass
    atexit.register(_shutdown)
    return c


# ---------------------------------------------------------------- RADOS

def obj_item(data, ver=None):
    it = {"exists": True, "size": len(data), "sha256": sha(data), "blocks": block_digests(data)}
    if ver is not None:
        it["ver"] = ver
    return it


def cmd_rados_write(a):
    c = connect()
    io = c.open_ioctx(a.pool)
    if a.names_from:
        names = sorted(load(a.names_from)["items"])
    else:
        names = ["%s%06d" % (a.prefix, i) for i in range(a.count)]
    items = {}
    t0 = now()
    for n in names:
        d = data_for(a.seed, n, a.ver, a.size)
        io.write_full(n, d)
        items[n] = obj_item(d, a.ver)
    save(manifest("rados", {"pool": a.pool}, "writer", items, c,
                  {"started": t0, "seed": a.seed}), a.out)
    print("wrote %d objects of %d bytes to %s" % (len(items), a.size, a.pool))


def cmd_rados_modify(a):
    c = connect()
    io = c.open_ioctx(a.pool)
    base = load(a.manifest)
    rng = random.Random("%s:modify:%s" % (a.seed, a.op))
    names = sorted(n for n, it in base["items"].items() if it["exists"])
    k = max(1, int(round(len(names) * a.fraction))) if a.fraction > 0 else 0
    chosen = sorted(rng.sample(names, k))
    items = json.loads(json.dumps(base["items"]))
    changes = []
    t0 = now()
    for n in chosen:
        old = io.read(n, base["items"][n]["size"] + 1)
        if sha(old) != base["items"][n]["sha256"]:
            sys.exit("%s does not match the base manifest before the change" % n)
        size = len(old)
        off = a.off if a.off is not None else rng.randrange(0, max(1, size))
        ln = a.len if a.len is not None else min(65536, size - off) or 1
        if a.op == "overwrite":
            patch = data_for(a.seed, n, "ow%d" % off, ln)
            io.write(n, patch, off)
            new = old[:off] + patch + old[off + ln:]
        elif a.op == "zero":
            io.zero(n, off, ln) if hasattr(io, "zero") else io.write(n, bytes(ln), off)
            new = old[:off] + bytes(ln) + old[off + ln:]
        elif a.op == "truncate":
            io.trunc(n, off)
            new = old[:off]
        elif a.op == "append":
            patch = data_for(a.seed, n, "ap", ln)
            io.append(n, patch)
            new = old + patch
        else:
            sys.exit("unknown op " + a.op)
        got = io.read(n, len(new) + 1)
        if got != new:
            sys.exit("%s: read-back after %s does not match" % (n, a.op))
        items[n] = obj_item(new, "%s@%d+%d" % (a.op, off, ln))
        changes.append({"name": n, "op": a.op, "off": off, "len": ln, "acked": now()})
    save(manifest("rados", {"pool": a.pool}, "writer", items, c,
                  {"started": t0, "base": os.path.basename(a.manifest), "changes": changes}), a.out)
    print("%s on %d of %d objects" % (a.op, len(changes), len(names)))


def cmd_rados_read(a):
    import rados
    c = connect()
    exp = load(a.manifest)
    try:
        io = c.open_ioctx(a.pool_out or a.pool)
    except rados.ObjectNotFound:   # the pool itself is gone: every object is lost
        save(manifest("rados", {"pool": a.pool_out or a.pool}, "readback",
                      {n: {"exists": False, "error": "no pool"} for n in exp["items"]}, c), a.out)
        print("pool %s does not exist: 0 of %d objects present" % (a.pool_out or a.pool, len(exp["items"])))
        return
    items = {}
    for n, it in sorted(exp["items"].items()):
        try:
            size, _ = io.stat(n)
            d = io.read(n, size + 1) if size else b""
            items[n] = obj_item(d)
        except rados.ObjectNotFound:
            items[n] = {"exists": False}
    save(manifest("rados", {"pool": a.pool_out or a.pool}, "readback", items, c), a.out)
    present = sum(1 for it in items.values() if it["exists"])
    print("%d of %d objects present" % (present, len(items)))


# ---------------------------------------------------------------- RBD

class Mapped:
    """krbd map/unmap, and mount/umount of the guest filesystem."""

    def __init__(self, pool, image, snap=None, ro=False):
        spec = "%s/%s%s" % (pool, image, "@" + snap if snap else "")
        cmd = ["rbd", "device", "map", spec]
        if ro or snap:
            cmd.append("--read-only")
        self.dev = run(cmd).stdout.strip()
        self.mnt = None

    def fstype(self):
        return run(["blkid", "-o", "value", "-s", "TYPE", self.dev], check=False).stdout.strip() or None

    def mount(self, opts=None):
        self.mnt = tempfile.mkdtemp(prefix="rvwl.")
        cmd = ["mount"] + (["-o", opts] if opts else []) + [self.dev, self.mnt]
        p = run(cmd, check=False)
        if p.returncode:
            os.rmdir(self.mnt)
            self.mnt = None
            return p.stderr.strip() or "mount failed"
        return None

    def umount(self):
        if self.mnt:
            run(["umount", self.mnt])
            os.rmdir(self.mnt)
            self.mnt = None

    def close(self):
        self.umount()
        run(["rbd", "device", "unmap", self.dev])


def walk_files(root):
    items = {}
    for d, dirs, files in os.walk(root):
        dirs[:] = sorted(x for x in dirs if not (d == root and x == "lost+found"))
        for f in sorted(files):
            p = os.path.join(d, f)
            rel = os.path.relpath(p, root)
            h = hashlib.sha256()
            n = 0
            with open(p, "rb") as fh:
                while True:
                    b = fh.read(1 << 20)
                    if not b:
                        break
                    h.update(b)
                    n += len(b)
            items[rel] = {"exists": True, "size": n, "sha256": h.hexdigest()}
    return items


def image_info(pool, image):
    return json.loads(run(["rbd", "info", "--format", "json", "%s/%s" % (pool, image)]).stdout)


def image_objects(cluster, pool, image):
    """sha256 of every image object that holds anything but zeros, keyed by object number
    in hex (the suffix of rbd_data.<id>.<objno>). All-zero and unallocated objects are
    omitted: they read the same."""
    import rbd
    io = cluster.open_ioctx(pool)
    out = {}
    with rbd.Image(io, image, read_only=True) as img:
        size = img.size()
        osz = 1 << img.stat()["order"]
        alloc = set()
        img.diff_iterate(0, size, None, lambda off, ln, ex: alloc.update(
            range(off // osz, (off + ln - 1) // osz + 1)) if ex else None)
        for o in sorted(alloc):
            d = img.read(o * osz, min(osz, size - o * osz))
            if d.count(0) != len(d):
                out["%016x" % o] = sha(d)
    io.close()
    return out


def fs_check(dev, fstype):
    cmd = ["e2fsck", "-fn", dev] if fstype.startswith("ext") else ["xfs_repair", "-n", dev]
    p = run(cmd, check=False)
    return {"cmd": " ".join(cmd[:2]), "rc": p.returncode, "clean": p.returncode == 0,
            "tail": (p.stdout + p.stderr).strip().splitlines()[-5:]}


def write_direct(path, off, data):
    """Overwrite in place, bypassing the page cache, then fsync."""
    fd = os.open(path, os.O_WRONLY | os.O_DIRECT)
    try:
        import mmap
        buf = mmap.mmap(-1, len(data))
        buf.write(data)
        os.pwritev(fd, [buf], off) if hasattr(os, "pwritev") else os.pwrite(fd, data, off)
        os.fsync(fd)
    finally:
        os.close(fd)


def freeze_thaw(mnt):
    run(["fsfreeze", "-f", mnt])
    run(["fsfreeze", "-u", mnt])


def cmd_rbd_create(a):
    c = connect()
    run(["rbd", "create", "--size", a.size, "%s/%s" % (a.pool, a.image)])
    m = Mapped(a.pool, a.image)
    try:
        if a.fs == "ext4":
            run(["mkfs.ext4", "-q", "-E", "lazy_itable_init=0,lazy_journal_init=0", m.dev])
        else:
            run(["mkfs.xfs", "-q", m.dev])
        err = m.mount()
        if err:
            sys.exit(err)
        items = {}
        names = [("d%02d/f%05d" % (i % 16, i), a.file_size) for i in range(a.files)]
        names += [("big/b%03d" % i, a.big_size) for i in range(a.big_files)]
        for rel, fsize in names:
            p = os.path.join(m.mnt, rel)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            d = data_for(a.seed, rel, 0, fsize)
            with open(p, "wb") as f:
                f.write(d)
                f.flush()
                os.fsync(f.fileno())
            items[rel] = {"exists": True, "size": len(d), "sha256": sha(d), "ver": 0}
        run(["sync", "-f", m.mnt])
        freeze_thaw(m.mnt)
        t = now()
    finally:
        m.close()
    save(manifest("rbd", {"pool": a.pool, "image": a.image}, "writer", items, c,
                  {"flushed": t, "seed": a.seed, "fs": a.fs, "image_info": image_info(a.pool, a.image),
                   "image_objects": image_objects(c, a.pool, a.image)}), a.out)
    print("created %s/%s with %d files" % (a.pool, a.image, len(items)))


def cmd_rbd_modify(a):
    c = connect()
    base = load(a.manifest)
    items = json.loads(json.dumps(base["items"]))
    rng = random.Random("%s:rbdmod" % a.seed)
    if a.files:
        chosen = a.files.split(",")
    else:
        names = sorted(items)
        chosen = sorted(rng.sample(names, max(1, int(round(len(names) * a.fraction)))))
    changes = []
    m = Mapped(a.pool, a.image)
    try:
        err = m.mount()
        if err:
            sys.exit(err)
        for rel in chosen:
            p = os.path.join(m.mnt, rel)
            with open(p, "rb") as f:
                old = f.read()
            if sha(old) != items[rel]["sha256"]:
                sys.exit("%s does not match the base manifest before the change" % rel)
            off = a.off if a.off is not None else rng.randrange(0, len(old) // BLOCK) * BLOCK
            ln = a.len if a.len is not None else min(65536, len(old) - off)
            if off % BLOCK or ln % BLOCK or off + ln > len(old):
                sys.exit("%s: offset and length must be 4 KiB aligned and inside the file" % rel)
            patch = data_for(a.seed, rel, "ow%d" % off, ln)
            write_direct(p, off, patch)
            new = old[:off] + patch + old[off + ln:]
            items[rel] = {"exists": True, "size": len(new), "sha256": sha(new),
                          "ver": "ow@%d+%d" % (off, ln)}
            changes.append({"name": rel, "off": off, "len": ln, "acked": now()})
        run(["sync", "-f", m.mnt])
        freeze_thaw(m.mnt)
        t = now()
    finally:
        m.close()
    save(manifest("rbd", {"pool": a.pool, "image": a.image}, "writer", items, c,
                  {"flushed": t, "base": os.path.basename(a.manifest), "changes": changes,
                   "fs": base.get("fs"), "image_objects": image_objects(c, a.pool, a.image)}), a.out)
    print("overwrote part of %d files" % len(changes))


def cmd_rbd_verify(a):
    c = connect()
    if run(["rbd", "info", "%s/%s" % (a.pool, a.image)], check=False).returncode != 0:
        save(manifest("rbd", {"pool": a.pool, "image": a.image}, "readback", {}, c,
                      {"verify": {"opens": False, "fsck_clean": False, "error": "no image"}, "image_objects": {}}), a.out)
        print("opens=False: %s/%s does not exist" % (a.pool, a.image))
        return
    res = {}
    t0 = time.monotonic()
    objs = image_objects(c, a.pool, a.image)
    res["hash_objects_seconds"] = time.monotonic() - t0
    copy = a.image + ".verify"
    run(["rbd", "cp", "--no-progress", "%s/%s" % (a.pool, a.image), "%s/%s" % (a.pool, copy)])
    res["copy_seconds"] = time.monotonic() - t0 - res["hash_objects_seconds"]
    m = Mapped(a.pool, copy)
    items = {}
    try:
        fst = m.fstype()
        res["fstype"] = fst
        if fst:
            res["fsck_before_replay"] = fs_check(m.dev, fst)
            err = m.mount()
            res["mount_rw"] = err or "ok"
            if err is None:
                m.umount()
                res["fsck"] = fs_check(m.dev, fst)
                err = m.mount("ro")
                res["mount_ro"] = err or "ok"
                if err is None:
                    items = walk_files(m.mnt)
        res["opens"] = res.get("mount_ro") == "ok"
        res["fsck_clean"] = res.get("fsck", {}).get("clean", False)
    finally:
        m.close()
        if not a.keep_copy:
            run(["rbd", "rm", "--no-progress", "%s/%s" % (a.pool, copy)])
    res["verify_seconds"] = time.monotonic() - t0
    save(manifest("rbd", {"pool": a.pool, "image": a.image}, "readback", items, c,
                  {"verify": res, "image_objects": objs}), a.out)
    print("opens=%s fsck_clean=%s files=%d objects=%d" % (res["opens"], res["fsck_clean"], len(items), len(objs)))


def cmd_rbd_extents(a):
    c = connect()
    info = image_info(a.pool, a.image)
    prefix = info["block_name_prefix"]
    objsize = 1 << info["order"]
    base = load(a.manifest)
    m = Mapped(a.pool, a.image, ro=True)
    out = {}
    try:
        fst = m.fstype() or ""
        err = m.mount("ro,noload" if fst.startswith("ext") else "ro,norecovery")
        if err:
            sys.exit(err)
        import re
        for rel in sorted(base["items"]):
            # filefrag -v: "   0:   lo..   hi:   plo..   phi:   len: ..." in filesystem blocks
            p = run(["filefrag", "-v", os.path.join(m.mnt, rel)]).stdout
            bs = int(re.search(r"blocks of (\d+) bytes", p).group(1))
            ext = []
            for mo in re.finditer(r"^\s*\d+:\s*(\d+)\.\.\s*(\d+):\s*(\d+)\.\.\s*(\d+):", p, re.M):
                lo, hi, plo, _ = (int(x) for x in mo.groups())
                ext.append({"file_off": lo * bs, "dev_off": plo * bs, "len": (hi - lo + 1) * bs})
            out[rel] = ext
    finally:
        m.close()
    def span(e):
        return range(e["dev_off"] // objsize, (e["dev_off"] + e["len"] - 1) // objsize + 1)
    objs = sorted({o for es in out.values() for e in es for o in span(e)})
    acting = {}
    for o in objs:
        name = "%s.%016x" % (prefix, o)
        j = json.loads(run(["ceph", "osd", "map", a.pool, name, "--format", "json"]).stdout)
        acting[o] = {"name": name, "pgid": j["pgid"], "acting": j["acting"],
                     "primary": j["acting_primary"]}
    for es in out.values():
        for e in es:
            e["objects"] = list(span(e))
    save(manifest("rbd-extents", {"pool": a.pool, "image": a.image}, "readback", out, c,
                  {"object_size": objsize, "objects": {str(k): v for k, v in acting.items()}}), a.out)
    print("%d files, %d data objects" % (len(out), len(acting)))


# ---------------------------------------------------------------- RGW

S3_CREDS = "/etc/ceph/rv-s3.json"


def s3(user="wl", endpoint=None):
    import boto3
    from botocore.config import Config
    cr = load(S3_CREDS)
    u = cr["users"][user]
    return boto3.client("s3", endpoint_url=endpoint or cr["endpoint"],
                        aws_access_key_id=u["access_key"], aws_secret_access_key=u["secret_key"],
                        region_name="default",
                        config=Config(s3={"addressing_style": "path"}, retries={"max_attempts": 3}))


def cmd_rgw_write(a):
    cl = s3(a.user)
    if a.create:
        kw = {"Bucket": a.bucket}
        if a.lock_days:
            kw["ObjectLockEnabledForBucket"] = True
        cl.create_bucket(**kw)
        if a.lock_days:
            cl.put_object_lock_configuration(Bucket=a.bucket, ObjectLockConfiguration={
                "ObjectLockEnabled": "Enabled",
                "Rule": {"DefaultRetention": {"Mode": "COMPLIANCE", "Days": a.lock_days}}})
        if a.grant_read:
            pol = {"Version": "2012-10-17", "Statement": [{
                "Effect": "Allow", "Principal": {"AWS": ["arn:aws:iam:::user/%s" % a.grant_read]},
                "Action": ["s3:GetObject", "s3:GetObjectVersion", "s3:ListBucket",
                           "s3:ListBucketVersions", "s3:GetBucketLocation"],
                "Resource": ["arn:aws:s3:::%s" % a.bucket, "arn:aws:s3:::%s/*" % a.bucket]}]}
            cl.put_bucket_policy(Bucket=a.bucket, Policy=json.dumps(pol))
    if a.names_from:
        names = sorted(load(a.names_from)["items"])
    else:
        names = ["%s%06d" % (a.prefix, i) for i in range(a.count)]
    items = {}
    t0 = now()
    for n in names:
        d = data_for(a.seed, n, a.ver, a.size)
        md5 = hashlib.md5(d).digest()
        import base64
        r = cl.put_object(Bucket=a.bucket, Key=n, Body=d, ContentMD5=base64.b64encode(md5).decode())
        it = obj_item(d, a.ver)
        it.pop("blocks")
        it["version_id"] = r.get("VersionId")
        it["acked"] = time.time()
        items[n] = it
    save(manifest("rgw", {"bucket": a.bucket}, "writer", items, None,
                  {"started": t0, "seed": a.seed}), a.out)
    print("wrote %d objects of %d bytes to bucket %s" % (len(items), a.size, a.bucket))


def cmd_rgw_modify(a):
    import base64
    cl = s3(a.user)
    base = load(a.manifest)
    items = json.loads(json.dumps(base["items"]))
    rng = random.Random("%s:rgwmod" % a.seed)
    names = sorted(n for n, it in items.items() if it["exists"])
    chosen = sorted(rng.sample(names, max(1, int(round(len(names) * a.fraction)))))
    changes = []
    for n in chosen:
        d = data_for(a.seed, n, "ow", items[n]["size"])
        r = cl.put_object(Bucket=a.bucket, Key=n, Body=d,
                          ContentMD5=base64.b64encode(hashlib.md5(d).digest()).decode())
        items[n] = {"exists": True, "size": len(d), "sha256": sha(d), "ver": "ow",
                    "version_id": r.get("VersionId"), "acked": time.time()}
        changes.append({"name": n, "acked": now()})
    save(manifest("rgw", {"bucket": a.bucket}, "writer", items, None,
                  {"base": os.path.basename(a.manifest), "changes": changes}), a.out)
    print("overwrote %d objects" % len(changes))


def cmd_rgw_restore_versions(a):
    """B2's restore path (baselines-verification.md, B2): per key of M, the newest version
    (not a delete marker) last modified before --before, copied back as the current version
    (CopySource with its VersionId), then read back. A key with no such version, or a bucket
    that is gone, counts as lost."""
    cl = s3(a.user)
    exp = load(a.manifest)
    items, src = {}, {}
    try:
        vers = []
        for pg in cl.get_paginator("list_object_versions").paginate(Bucket=a.bucket):
            vers += pg.get("Versions", [])
    except Exception as e:
        if "NoSuchBucket" not in str(e):
            raise
        for n in exp["items"]:
            items[n] = {"exists": False, "error": "NoSuchBucket"}
        vers = None
    t0 = time.time()
    if vers is not None:
        by = {}
        for v in vers:
            if v["LastModified"].timestamp() <= a.before:
                by.setdefault(v["Key"], []).append(v)
        for n in sorted(exp["items"]):
            vs = sorted(by.get(n, []), key=lambda v: v["LastModified"])
            if not vs:
                items[n] = {"exists": False}
                continue
            v = vs[-1]
            try:
                cl.copy_object(Bucket=a.bucket, Key=n, CopySource={"Bucket": a.bucket, "Key": n, "VersionId": v["VersionId"]})
                d = cl.get_object(Bucket=a.bucket, Key=n)["Body"].read()
                it = obj_item(d)
                it.pop("blocks")
                items[n] = it
                src[n] = {"version_id": v["VersionId"], "source_time": v["LastModified"].timestamp()}
            except Exception as e:
                items[n] = {"exists": False, "error": str(e)[:200]}
    save(manifest("rgw", {"bucket": a.bucket, "restore": "b2-versions", "before": a.before,
                          "restore_seconds": time.time() - t0, "sources": src}, "readback", items, None), a.out)
    print("%d of %d objects restored from versions" % (sum(1 for it in items.values() if it["exists"]), len(items)))


def cmd_rgw_read(a):
    cl = s3(a.user, a.endpoint)
    exp = load(a.manifest)
    items = {}
    for n in sorted(exp["items"]):
        try:
            d = cl.get_object(Bucket=a.bucket, Key=n)["Body"].read()
            it = obj_item(d)
            it.pop("blocks")
            items[n] = it
        except cl.exceptions.NoSuchKey:
            items[n] = {"exists": False}
        except Exception as e:  # bucket gone, access denied: every object counts as lost
            if "NoSuchBucket" in str(e) or "AccessDenied" in str(e):
                items[n] = {"exists": False, "error": str(e)[:200]}
            else:
                raise
    save(manifest("rgw", {"bucket": a.bucket, "endpoint": a.endpoint}, "readback", items, None), a.out)
    print("%d of %d objects present" % (sum(1 for it in items.values() if it["exists"]), len(items)))


# ---------------------------------------------------------------- CephFS

def cephfs_mount(name="cephfs"):
    import cephfs
    fs = cephfs.LibCephFS(conffile=CONF)
    fs.mount(filesystem_name=name.encode())
    return fs


def cfs_write(fs, path, data, off=0, trunc=True):
    fd = fs.open(path.encode(), "w" if trunc else "r+", 0o644)
    fs.write(fd, data, off)
    fs.fsync(fd, 0)
    fs.close(fd)


def cfs_read(fs, path):
    st = fs.stat(path.encode())
    fd = fs.open(path.encode(), "r", 0)
    out, off = [], 0
    while off < st.st_size:
        b = fs.read(fd, off, min(4 << 20, st.st_size - off))
        if not b:
            break
        out.append(b)
        off += len(b)
    fs.close(fd)
    return b"".join(out)


def cmd_cephfs_write(a):
    fs = cephfs_mount()
    fs.mkdirs(a.dir.encode(), 0o755)
    items = {}
    t0 = now()
    for i in range(a.count):
        rel = "d%02d/f%05d" % (i % 8, i)
        fs.mkdirs(("%s/d%02d" % (a.dir, i % 8)).encode(), 0o755)
        d = data_for(a.seed, rel, 0, a.size)
        cfs_write(fs, "%s/%s" % (a.dir, rel), d)
        items[rel] = {"exists": True, "size": len(d), "sha256": sha(d), "ver": 0}
    fs.unmount()
    save(manifest("cephfs", {"dir": a.dir}, "writer", items, None, {"started": t0, "seed": a.seed}), a.out)
    print("wrote %d files to %s" % (len(items), a.dir))


def cmd_cephfs_modify(a):
    fs = cephfs_mount()
    base = load(a.manifest)
    items = json.loads(json.dumps(base["items"]))
    rng = random.Random("%s:cfsmod" % a.seed)
    names = sorted(n for n, it in items.items() if it["exists"])
    chosen = sorted(rng.sample(names, max(1, int(round(len(names) * a.fraction)))))
    changes = []
    for rel in chosen:
        p = "%s/%s" % (a.dir, rel)
        old = cfs_read(fs, p)
        if sha(old) != items[rel]["sha256"]:
            sys.exit("%s does not match the base manifest before the change" % rel)
        off = rng.randrange(0, max(1, len(old)))
        ln = min(65536, len(old) - off) or 1
        patch = data_for(a.seed, rel, "ow%d" % off, ln)
        cfs_write(fs, p, patch, off, trunc=False)
        new = old[:off] + patch + old[off + ln:]
        if cfs_read(fs, p) != new:
            sys.exit("%s: read-back after the overwrite does not match" % rel)
        items[rel] = {"exists": True, "size": len(new), "sha256": sha(new), "ver": "ow@%d+%d" % (off, ln)}
        changes.append({"name": rel, "off": off, "len": ln, "acked": now()})
    fs.unmount()
    save(manifest("cephfs", {"dir": a.dir}, "writer", items, None,
                  {"base": os.path.basename(a.manifest), "changes": changes}), a.out)
    print("overwrote part of %d files" % len(changes))


def cmd_cephfs_read(a):
    import cephfs
    fs = cephfs_mount(a.fs)
    exp = load(a.manifest)
    items = {}
    for rel in sorted(exp["items"]):
        try:
            d = cfs_read(fs, "%s/%s" % (a.dir, rel))
            items[rel] = {"exists": True, "size": len(d), "sha256": sha(d)}
        except cephfs.ObjectNotFound:
            items[rel] = {"exists": False}
    fs.unmount()
    save(manifest("cephfs", {"dir": a.dir, "fs": a.fs}, "readback", items, None), a.out)
    print("%d of %d files present" % (sum(1 for it in items.values() if it["exists"]), len(items)))


# ---------------------------------------------------------------- checker

def cmd_check(a):
    act = load(a.actual)
    exps = []
    for e in a.expect:
        label, path = e.split("=", 1)
        exps.append((label, load(path)))
    names = sorted(set().union(*(set(m["items"]) for _, m in exps)))
    destroyed = set(load(a.destroyed)) if a.destroyed else None
    per = {}
    counts = {}
    for n in names:
        got = act["items"].get(n)
        if not got or not got.get("exists"):
            cls = ["missing"]
        else:
            cls = [lab for lab, m in exps
                   if m["items"].get(n, {}).get("exists")
                   and m["items"][n]["sha256"] == got["sha256"] and m["items"][n]["size"] == got["size"]]
            if not cls:
                cls = ["neither"]
        key = "+".join(cls)
        per[n] = key
        counts[key] = counts.get(key, 0) + 1
    extra = sorted(set(act["items"]) - set(names))
    whole = {}
    for lab, m in exps:
        want = {n for n, it in m["items"].items() if it.get("exists")}
        have = {n for n, it in act["items"].items() if it.get("exists")}
        whole[lab] = (want == have and all(lab in per[n].split("+") for n in want))
    res = {"actual": a.actual, "expected": {lab: p.split("=", 1)[1] for lab, p in zip([x for x, _ in exps], a.expect)},
           "time": now(), "items": len(names), "counts": counts,
           "matches_exactly": [lab for lab, ok in whole.items() if ok],
           "extra_items": extra, "per_item": per}
    if destroyed is not None:
        dset = sorted(destroyed & set(names))
        dc = {}
        for n in dset:
            dc[per[n]] = dc.get(per[n], 0) + 1
        res["destroyed"] = {"count": len(dset), "counts": dc}
    if "image_objects" in act and all("image_objects" in m for _, m in exps):
        keys = sorted(set(act["image_objects"]).union(*(set(m["image_objects"]) for _, m in exps)))
        oc, oper = {}, {}
        for k in keys:
            got = act["image_objects"].get(k)
            cls = [lab for lab, m in exps if m["image_objects"].get(k) == got]
            key = "+".join(cls) if cls else "neither"
            oper[k] = key
            oc[key] = oc.get(key, 0) + 1
        res["image_objects"] = {"count": len(keys), "counts": oc, "per_object": oper,
                                "matches_exactly": [lab for lab, m in exps if m["image_objects"] == act["image_objects"]]}
    if act.get("verify"):
        res["verify"] = {k: act["verify"][k] for k in ("opens", "fsck_clean") if k in act["verify"]}
    save(res, a.out)
    print(json.dumps({k: res[k] for k in ("items", "counts", "matches_exactly")}
                     | ({"destroyed": res["destroyed"]} if destroyed is not None else {})
                     | ({"verify": res["verify"]} if "verify" in res else {})
                     | ({"image_objects": {k: v for k, v in res["image_objects"].items() if k != "per_object"}}
                        if "image_objects" in res else {})))


# ---------------------------------------------------------------- main

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="cmd", required=True)

    p = sp.add_parser("rados-write")
    p.add_argument("--pool", required=True)
    p.add_argument("--prefix", default="wl.")
    p.add_argument("--count", type=int, default=100)
    p.add_argument("--size", type=int, default=65536)
    p.add_argument("--seed", default="0")
    p.add_argument("--ver", default="0")
    p.add_argument("--names-from")
    p.add_argument("--out", required=True)
    p.set_defaults(fn=cmd_rados_write)

    p = sp.add_parser("rados-modify")
    p.add_argument("--pool", required=True)
    p.add_argument("--manifest", required=True)
    p.add_argument("--op", choices=["overwrite", "truncate", "zero", "append"], required=True)
    p.add_argument("--fraction", type=float, default=0.1)
    p.add_argument("--off", type=int)
    p.add_argument("--len", type=int)
    p.add_argument("--seed", default="0")
    p.add_argument("--out", required=True)
    p.set_defaults(fn=cmd_rados_modify)

    p = sp.add_parser("rados-read")
    p.add_argument("--pool", required=True)
    p.add_argument("--pool-out")
    p.add_argument("--manifest", required=True)
    p.add_argument("--out", required=True)
    p.set_defaults(fn=cmd_rados_read)

    p = sp.add_parser("rbd-create")
    p.add_argument("--pool", required=True)
    p.add_argument("--image", required=True)
    p.add_argument("--size", default="1G")
    p.add_argument("--files", type=int, default=64)
    p.add_argument("--file-size", type=int, default=1 << 20)
    p.add_argument("--fs", choices=["ext4", "xfs"], default="ext4")
    p.add_argument("--big-files", type=int, default=4,
                   help="files of --big-size under big/: each spans several RBD objects (P0's spanning writes)")
    p.add_argument("--big-size", type=int, default=12 << 20)
    p.add_argument("--seed", default="0")
    p.add_argument("--out", required=True)
    p.set_defaults(fn=cmd_rbd_create)

    p = sp.add_parser("rbd-modify")
    p.add_argument("--pool", required=True)
    p.add_argument("--image", required=True)
    p.add_argument("--manifest", required=True)
    p.add_argument("--fraction", type=float, default=0.1)
    p.add_argument("--files")
    p.add_argument("--off", type=int)
    p.add_argument("--len", type=int)
    p.add_argument("--seed", default="1")
    p.add_argument("--out", required=True)
    p.set_defaults(fn=cmd_rbd_modify)

    p = sp.add_parser("rbd-verify")
    p.add_argument("--pool", required=True)
    p.add_argument("--image", required=True)
    p.add_argument("--keep-copy", action="store_true")
    p.add_argument("--out", required=True)
    p.set_defaults(fn=cmd_rbd_verify)

    p = sp.add_parser("rbd-extents")
    p.add_argument("--pool", required=True)
    p.add_argument("--image", required=True)
    p.add_argument("--manifest", required=True)
    p.add_argument("--out", required=True)
    p.set_defaults(fn=cmd_rbd_extents)

    p = sp.add_parser("rgw-write")
    p.add_argument("--bucket", required=True)
    p.add_argument("--create", action="store_true")
    p.add_argument("--lock-days", type=int)
    p.add_argument("--grant-read")
    p.add_argument("--prefix", default="wl.")
    p.add_argument("--count", type=int, default=100)
    p.add_argument("--size", type=int, default=65536)
    p.add_argument("--seed", default="0")
    p.add_argument("--ver", default="0")
    p.add_argument("--names-from")
    p.add_argument("--user", default="wl")
    p.add_argument("--out", required=True)
    p.set_defaults(fn=cmd_rgw_write)

    p = sp.add_parser("rgw-modify")
    p.add_argument("--bucket", required=True)
    p.add_argument("--manifest", required=True)
    p.add_argument("--fraction", type=float, default=0.1)
    p.add_argument("--seed", default="1")
    p.add_argument("--user", default="wl")
    p.add_argument("--out", required=True)
    p.set_defaults(fn=cmd_rgw_modify)

    p = sp.add_parser("rgw-read")
    p.add_argument("--bucket", required=True)
    p.add_argument("--manifest", required=True)
    p.add_argument("--endpoint")
    p.add_argument("--user", default="wl")
    p.add_argument("--out", required=True)
    p.set_defaults(fn=cmd_rgw_read)

    p = sp.add_parser("rgw-restore-versions")
    p.add_argument("--bucket", required=True)
    p.add_argument("--manifest", required=True)
    p.add_argument("--before", type=float, required=True, help="incident start, wall time")
    p.add_argument("--user", default="wl")
    p.add_argument("--out", required=True)
    p.set_defaults(fn=cmd_rgw_restore_versions)

    p = sp.add_parser("cephfs-write")
    p.add_argument("--dir", required=True)
    p.add_argument("--count", type=int, default=100)
    p.add_argument("--size", type=int, default=65536)
    p.add_argument("--seed", default="0")
    p.add_argument("--out", required=True)
    p.set_defaults(fn=cmd_cephfs_write)

    p = sp.add_parser("cephfs-modify")
    p.add_argument("--dir", required=True)
    p.add_argument("--manifest", required=True)
    p.add_argument("--fraction", type=float, default=0.1)
    p.add_argument("--seed", default="1")
    p.add_argument("--out", required=True)
    p.set_defaults(fn=cmd_cephfs_modify)

    p = sp.add_parser("cephfs-read")
    p.add_argument("--dir", required=True)
    p.add_argument("--fs", default="cephfs", help="filesystem name (a recovered one for RV's restore)")
    p.add_argument("--manifest", required=True)
    p.add_argument("--out", required=True)
    p.set_defaults(fn=cmd_cephfs_read)

    p = sp.add_parser("check")
    p.add_argument("--actual", required=True)
    p.add_argument("--expect", action="append", required=True, metavar="LABEL=PATH")
    p.add_argument("--destroyed")
    p.add_argument("--out", required=True)
    p.set_defaults(fn=cmd_check)

    a = ap.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()
