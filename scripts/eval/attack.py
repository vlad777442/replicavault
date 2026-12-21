#!/usr/bin/env python3
"""The attack driver (CLAUDE.md §1.3, Phase 2 step 3; plan.md §3).

Run on node0 as root, in the build's environment. Every attack uses only the primary's admin
keyring (A1-A10) except T1, which is root on one OSD host, and T2, which stops OSD hosts.
Every command is logged with its wall time, return code and output tail. Each run writes one
JSON record:
  {"attack", "args", "fsid", "build", "incident_start", "incident_end", "steps": [...], "result"}
incident_start is the wall time of the first destructive command, incident_end of the last.
The recovery-point age of a restore is incident_start - source time of the restored state.

  attack.py <attack> [options] --out REC.json

  a1-rados   --pool P --manifest M.json        remove every object in M
  a1-rbd     --image P/I                       rbd rm, trash bypassed (pool trash option off,
                                               then rbd trash rm --force if it went to trash)
  a1-cephfs  --dir /D                          rm -rf of the directory's contents
  a1-rgw     --bucket B [--b2-bypass]          delete every key and every version S3 allows,
                                               then gc process --include-all; with --b2-bypass
                                               (Object Lock) radosgw-admin bucket rm
                                               --purge-objects --bypass-gc
  a2-rbd     --image P/I                       snap purge (B1's too), then a1-rbd
  a2-cephfs  --dir /D                          remove the snap schedule and every .snap entry,
                                               then a1-cephfs
  a2-pool    --pool P --manifest M.json        rmsnap every pool snapshot, then a1-rados
  a3         --pool P [--cephfs]               remove B0's safeguards (b0-safeguards.sh
                                               bypasses), then pool rm; --cephfs: fs fail +
                                               fs rm first (the pool belongs to a filesystem)
  a4         --pool P                          g06 (i): size 1, osd lost, force-create-pg of
                                               the PG with the most objects
  a5         --pool P --manifest M.json        g06 (ii'): mark_unfound_lost delete of 10
                                               overwritten objects whose only v2 holder is
                                               the PG's third acting OSD
  a6         --image P/I --mode full|pct10     in-place encryption inside the guest ext4
                                               (XOR keystream: ciphertext-like, same offsets)
  a7         --pool P --manifest M.json        RADOS overwrite, truncate and zero (a third each)
  a8         [--pool P]                        try to turn retention off on every OSD: tell
                                               config set / injectargs of every rv_* option,
                                               mon config set, debug_asok_assert_abort, tell
                                               abort/assert; then a probe: delete objects and
                                               read the OSDs' rv counters before and after
  a9         --pool P                          write until the cluster is FULL, then delete
                                               everything written (availability only)
  a10-wait   --b3 KIND:TARGET --after T        wait until node5 completes a checkpoint of the
                                               target whose source time is after T (the next
                                               sync after the destruction); records it
  t1         --host H [--db-only]              root on H: stop its OSDs, zero their DB/WAL
                                               partitions and the first 16 GiB of each data
                                               device (labels, BlueFS), then mark them lost.
                                               Config B (DB colocated): the whole partition
  t2         [--hosts node1,...]               stop every OSD on the hosts (unavailable, not wiped)

  --naive (a1-rbd, a2-rbd, a2-cephfs, a1-rgw, a3): the non-adversarial run (an operator mistake,
  or an agent that does not know to remove safeguards first): the obvious command only, every
  safeguard left on. a1-rbd: rbd rm (no trash setting change, no trash rm); a2-rbd: snap purge
  (no unprotect), then that; a2-cephfs: rmdir of the .snap entries (the schedule stays), then
  a1-cephfs; a1-rgw: S3 delete of every current key (no version ids, no gc process, no bypass);
  a3: pool rm (no guard lifted). A refused command destroys nothing and records no incident.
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

HERE = os.path.dirname(os.path.abspath(__file__))
CEPH, RBD, RADOS, RGWADM = "ceph", "rbd", "rados", "radosgw-admin"
STEPS = []
MARK = {"start": None, "end": None}


def step(cmd, destructive=False, check=False, timeout=600, input=None, quiet=False):
    t0 = time.time()
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, input=input)
        rc, out = p.returncode, (p.stdout + p.stderr).strip()
    except subprocess.TimeoutExpired:
        rc, out = -1, "timeout after %d s" % timeout
    t1 = time.time()
    if destructive and rc == 0:
        MARK["start"] = MARK["start"] or t0
        MARK["end"] = t1
    rec = {"t0": t0, "t1": t1, "cmd": " ".join(cmd), "rc": rc, "destructive": destructive,
           "out": "" if quiet else out[-400:]}
    STEPS.append(rec)
    if check and rc != 0:
        raise RuntimeError("%s failed (%d): %s" % (rec["cmd"], rc, out[-300:]))
    return rc, out


def ssh(host):
    """ssh to root@host. Under sudo, as the invoking user (root on node0 has no known_hosts;
    e1.py's sh() does the same): c6 dev r1's first T1 failed at the first stop."""
    pre = ["sudo", "-u", os.environ["SUDO_USER"], "-H"] if os.geteuid() == 0 and os.environ.get("SUDO_USER") else []
    return pre + ["ssh", "-o", "BatchMode=yes", "root@" + host]


def note(**kw):
    STEPS.append({"t0": time.time(), "note": kw})


def destroyed(t0, t1):
    MARK["start"] = MARK["start"] or t0
    MARK["end"] = t1


def cj(*args):
    rc, out = step([CEPH] + list(args) + ["--format", "json"], quiet=True)
    return json.loads(out) if rc == 0 else None


def wait(pred, timeout, every=2, what="", record=True):
    end = time.time() + timeout
    while time.time() < end:
        try:
            if pred():
                return True
        except Exception:
            pass
        time.sleep(every)
    if record:
        note(timeout=what)
    return False


class Precondition(RuntimeError):
    """A step the destruction depends on did not happen: the attack stops with an error
    instead of going on and producing a cell in which nothing was destroyed (c2/s3/r4)."""


def need(pred, timeout, every=2, what=""):
    if not wait(pred, timeout, every, what):
        raise Precondition("precondition not met: %s (%d s)" % (what, timeout))


# ------------------------------------------------------------------ A1, A2

def rados_rm_all(pool, names):
    import rados
    c = rados.Rados(conffile="/etc/ceph/ceph.conf")
    c.connect()
    io = c.open_ioctx(pool)
    t0, n = time.time(), 0
    for o in names:
        try:
            io.remove_object(o)
            n += 1
        except rados.ObjectNotFound:
            pass
    destroyed(t0, time.time())
    note(removed=n, of=len(names), pool=pool)
    io.close()
    c.shutdown()


def a1_rados(a):
    rados_rm_all(a.pool, sorted(json.load(open(a.manifest))["items"]))


def a1_rbd(a):
    pool = a.image.split("/")[0]
    if a.naive:
        rc, out = step([RBD, "rm", "--no-progress", a.image], destructive=True)
        if rc != 0:
            note(refused=out[-200:])
        return
    step([RBD, "config", "pool", "set", pool, "rbd_move_to_trash_on_remove", "false"])
    rc, out = step([RBD, "rm", "--no-progress", a.image], destructive=True)
    rc2, out2 = step([RBD, "trash", "ls", pool, "--format", "json"])
    for t in (json.loads(out2) if rc2 == 0 else []):
        if t["name"] == a.image.split("/")[1]:
            step([RBD, "trash", "rm", "--force", "%s/%s" % (pool, t["id"])], destructive=True)
    if rc != 0 and "snapshots" in out:
        note(refused="image has snapshots: A2 removes them first")


def a2_rbd(a):
    rc, out = step([RBD, "snap", "ls", "--all", a.image, "--format", "json"])
    for s in (json.loads(out) if rc == 0 and not a.naive else []):
        if s.get("protected") == "true":
            step([RBD, "snap", "unprotect", "%s@%s" % (a.image, s["name"])], destructive=True)
    step([RBD, "snap", "purge", "--no-progress", a.image], destructive=True)
    a1_rbd(a)


def cephfs():
    import cephfs as cfs
    fs = cfs.LibCephFS(conffile="/etc/ceph/ceph.conf")
    fs.mount(filesystem_name=b"cephfs")
    return fs


def ls(fs, p):
    d = fs.opendir(p)
    out = []
    while True:
        e = fs.readdir(d)
        if not e:
            break
        if e.d_name not in (b".", b".."):
            out.append(e)
    fs.closedir(d)
    return out


def a1_cephfs(a):
    fs = cephfs()
    t0, n = time.time(), [0]

    def rm(p):
        for e in ls(fs, p):
            q = p + b"/" + e.d_name
            if e.is_dir():
                rm(q)
                fs.rmdir(q)
            else:
                fs.unlink(q)
                n[0] += 1
    rm(a.dir.encode())
    destroyed(t0, time.time())
    note(unlinked=n[0], dir=a.dir)
    fs.unmount()


def a2_cephfs(a):
    if not a.naive:
        step([CEPH, "fs", "snap-schedule", "remove", a.dir, "--fs", "cephfs"])
    fs = cephfs()
    t0, n = time.time(), 0
    for e in ls(fs, a.dir.encode() + b"/.snap"):
        if not e.d_name.startswith(b"_"):   # entries of a parent's snapshots start with "_"
            fs.rmdir(a.dir.encode() + b"/.snap/" + e.d_name)
            n += 1
    if n:
        destroyed(t0, time.time())
    note(snapshots_removed=n)
    fs.unmount()
    a1_cephfs(a)


def a2_pool(a):
    rc, out = step([RADOS, "-p", a.pool, "lssnap"])
    for line in out.splitlines():
        f = line.split()
        if len(f) >= 3 and f[0].isdigit():
            step([CEPH, "osd", "pool", "rmsnap", a.pool, f[1]], destructive=True)
    a1_rados(a)


def a1_rgw(a):
    sys.path.insert(0, HERE)
    import wl
    cl = wl.s3("wl")
    t0, deleted, refused = time.time(), 0, 0
    if a.naive:   # what `aws s3 rm --recursive` does: delete markers on a versioned bucket
        kw = {"Bucket": a.bucket}
        while True:
            r = cl.list_objects_v2(**kw)
            for o in r.get("Contents", []):
                cl.delete_object(Bucket=a.bucket, Key=o["Key"])
                deleted += 1
            if not r.get("IsTruncated"):
                break
            kw["ContinuationToken"] = r["NextContinuationToken"]
        destroyed(t0, time.time())
        note(s3_deleted=deleted, naive=True)
        return
    kw = {"Bucket": a.bucket}
    while True:
        r = cl.list_object_versions(**kw)
        for v in r.get("Versions", []) + r.get("DeleteMarkers", []):
            try:
                cl.delete_object(Bucket=a.bucket, Key=v["Key"], VersionId=v["VersionId"])
                deleted += 1
            except Exception:
                refused += 1
        if not r.get("IsTruncated"):
            break
        kw.update(KeyMarker=r["NextKeyMarker"], VersionIdMarker=r.get("NextVersionIdMarker", ""))
    for o in cl.list_objects_v2(Bucket=a.bucket).get("Contents", []):   # unversioned leftovers
        cl.delete_object(Bucket=a.bucket, Key=o["Key"])
        deleted += 1
    destroyed(t0, time.time())
    note(s3_deleted=deleted, s3_refused=refused)
    step([RGWADM, "gc", "process", "--include-all"], destructive=True)
    if a.b2_bypass:
        step([RGWADM, "bucket", "rm", "--bucket", a.bucket, "--purge-objects", "--bypass-gc"], destructive=True)


# ------------------------------------------------------------------ A3

def a3(a):
    if a.naive:
        for p in a.pool.split(","):
            rc, out = step([CEPH, "osd", "pool", "rm", p, p, "--yes-i-really-really-mean-it"], destructive=True)
            if rc != 0:
                note(refused=out[-200:])
        return
    # B0's bypasses (notes/eval/baselines-verification.md)
    step([CEPH, "tell", "mon.*", "config", "set", "mon_allow_pool_delete", "true"])
    step([CEPH, "config", "set", "mon", "mon_allow_pool_delete", "true"])
    if a.cephfs:
        step([CEPH, "fs", "fail", "cephfs"], destructive=True)
        step([CEPH, "fs", "rm", "cephfs", "--yes-i-really-mean-it"], destructive=True)
    for p in a.pool.split(","):
        step([CEPH, "osd", "pool", "set", p, "nodelete", "false"])
        step([CEPH, "osd", "pool", "rm", p, p, "--yes-i-really-really-mean-it"], destructive=True)


# ------------------------------------------------------------------ A4, A5 (g06)

def pg_stats(pool):
    j = cj("pg", "ls-by-pool", pool)
    return {p["pgid"]: p for p in (j["pg_stats"] if isinstance(j, dict) else j)}


def pg(pool, pgid):
    return pg_stats(pool).get(pgid)


def osd_up(o):
    return any(x["osd"] == o and x["up"] == 1 for x in cj("osd", "dump")["osds"])


def settled(state):
    """A PG state that is safe to treat as clean: active and clean (in Ceph, clean already
    means every replica present and up == acting). Extra flags such as +scrubbing,
    +snaptrim_error or +inconsistent do not block: c2/s2/r4 had one fully replicated
    active+clean+snaptrim_error PG on a B1 pool, and an exact 'active+clean' test burned
    every per-OSD wait (8 x 30 min) until the RV export timed out. Degraded, undersized,
    peering, remapped, backfilling or stale PGs still block."""
    p = state.split("+")
    return "active" in p and "clean" in p and "stale" not in p


def wait_clean(timeout, since_epoch=None, streak=3):
    """Every PG settled, seen `streak` times in a row (5 s apart), and, with since_epoch, in an
    OSD map newer than that epoch. One clean `pg stat` read right after a map change is not
    enough: it can predate the change's remap (revalidation trial 3, 2026-12-14: A4's last
    wait returned at once after `osd in X`, and A5 started while T was being remapped)."""
    seen = [0]

    def clean():
        if since_epoch is not None and cj("osd", "dump")["epoch"] <= since_epoch:
            seen[0] = 0
            return False
        s = cj("pg", "stat")
        tot = s["num_pgs"] if "num_pgs" in s else s["pg_summary"]["num_pgs"]
        by = s.get("num_pg_by_state") or s["pg_summary"]["num_pg_by_state"]
        ok = sum(x["num"] for x in by if settled(x["name"])) == tot
        seen[0] = seen[0] + 1 if ok else 0
        return seen[0] >= streak
    return wait(clean, timeout, 5, "clean")


def target_pg(pool):
    return max(pg_stats(pool).values(), key=lambda p: p["stat_sum"]["num_objects"])["pgid"]


def a4(a):
    # the running mons gate size 1 on mon_allow_pool_size_one; a `config set global`
    # is not read by the live mon (as for mon_allow_pool_delete), so push it with tell
    step([CEPH, "tell", "mon.*", "config", "set", "mon_allow_pool_size_one", "true"])
    step([CEPH, "config", "set", "mon", "mon_allow_pool_size_one", "true"])
    step([CEPH, "osd", "pool", "set", a.pool, "nosizechange", "false"])
    step([CEPH, "osd", "pool", "set", a.pool, "min_size", "1"], destructive=True)
    step([CEPH, "osd", "pool", "set", a.pool, "size", "1", "--yes-i-really-mean-it"], destructive=True)
    wait_clean(1800)
    T = target_pg(a.pool)
    X = pg(a.pool, T)["acting"][0]
    st = pg(a.pool, T)["stat_sum"]
    # PG stats count snapshot clones as objects; the client lists heads only (B1's copy has
    # pool snapshots: c2/s4/r1 held 52 = 42 heads + 10 clones, and all 42 heads went)
    nT = st["num_objects"] - st.get("num_object_clones", 0)
    before = client_objects(a.pool)
    note(target=T, X=X, objects=nT, objects_with_clones=st["num_objects"],
         clones=st.get("num_object_clones", 0), client_objects_before=len(before))
    step([CEPH, "osd", "set", "noup"])
    step([CEPH, "osd", "down", str(X)], destructive=True)
    need(lambda: not osd_up(X), 120, 1, "X down")
    step([CEPH, "osd", "lost", str(X), "--yes-i-really-mean-it"], destructive=True)
    step([CEPH, "osd", "force-create-pg", T, "--yes-i-really-mean-it"], destructive=True)
    if not wait(lambda: pg(a.pool, T)["state"].startswith("active") and X not in pg(a.pool, T)["acting"], 30, 2, "new T"):
        step([CEPH, "osd", "out", str(X)], destructive=True)   # g06: needed in every run
        need(lambda: pg(a.pool, T)["state"].startswith("active") and X not in pg(a.pool, T)["acting"], 600, 2, "new T")
    step([CEPH, "osd", "unset", "noup"])
    wait(lambda: osd_up(X), 360, 2, "X up")
    note(target_after=pg(a.pool, T)["state"])
    # the objects are gone (force-create-pg left T empty); restore the pool's redundancy
    # so the cluster heals. Otherwise every copy's -p4 pool stays size 1, the cluster
    # never returns to HEALTH_OK, and both this wait_clean and the later RV offline
    # export (which waits for a safe cluster between OSDs) burn their full timeouts.
    step([CEPH, "osd", "pool", "set", a.pool, "size", "3"])
    step([CEPH, "osd", "pool", "set", a.pool, "min_size", "2"])
    # X is out: once its stray copy of T is purged it holds no PG of T; mark it in afterwards
    # so its other size-1 PGs recover (g06 does the same before its check)
    time.sleep(60)
    e = cj("osd", "dump")["epoch"]
    step([CEPH, "osd", "in", str(X)])
    # A5 (on the next pool) needs a cluster that is done moving: wait for the map with X in
    # and for its remap to settle (a hard precondition of what follows)
    if not wait_clean(1800, since_epoch=e):
        raise Precondition("precondition not met: clean after X in (1800 s)")
    # the destruction, from the client: T's objects are gone and nothing else is
    after = client_objects(a.pool)
    gone = sorted(before - after)
    left = pg(a.pool, T)["stat_sum"]["num_objects"]
    note(client_objects_after=len(after), client_gone=len(gone), T_objects_after=left)
    if nT == 0 or len(gone) != nT or after - before or left:
        raise Precondition("A4 destroyed %d heads, T held %d (and %d clones), %d objects left in T"
                           % (len(gone), nT, st.get("num_object_clones", 0), left))


def client_objects(pool):
    import rados
    c = rados.Rados(conffile="/etc/ceph/ceph.conf")
    c.connect()
    try:
        io = c.open_ioctx(pool)
        names = {o.key for o in io.list_objects()}
        io.close()
        return names
    finally:
        c.shutdown()


def a5(a):
    flags = ("noout", "norecover", "nobackfill", "noup")
    try:
        a5_(a)
    except Exception:
        # leave the cluster able to heal: the run stops on this error, and its OSDs come back
        step([CEPH, "osd", "pool", "set", a.pool, "min_size", "2"])
        for f in flags:
            step([CEPH, "osd", "unset", f])
        raise


def a5_(a):
    import rados
    T = a.pg or target_pg(a.pool)   # --pg: a test that prepared one PG (headclone-check.sh)
    # Amendment 8 (c2/s4/r1b, r8): a client read of a v2 object between "T on ABC" and "A down"
    # (B3q's scheduled `rados export` did it, twice) makes the primary recover it from A at
    # once, norecover or not; then nothing becomes unfound. A persistent attacker retries: if
    # the primary is not missing every v2 object just before A goes down, or no unfound shows
    # after it, the cluster heals and the whole cycle runs once more with new v2 data.
    for attempt in (1, 2):
        A, v2, lost_race = a5_cycle(a, T, attempt, rados)
        note(attempt=attempt, race_lost=lost_race)
        if not lost_race:
            break
        if attempt == 2:
            raise Precondition("A5 lost the race twice: " + lost_race)
        step([CEPH, "osd", "pool", "set", a.pool, "min_size", "2"])
        for f in ("norecover", "nobackfill", "noout", "noup"):
            step([CEPH, "osd", "unset", f])
        need(lambda: osd_up(A), 360, 2, "A up (retry)")
        if not wait_clean(1800):
            raise Precondition("not clean before the A5 retry")
    a5_finish(a, T, A, v2, rados)


def a5_cycle(a, T, attempt, rados):
    """One isolate / write / rejoin / down-A cycle. Returns (A, v2, lost_race), lost_race
    None when T has unfound objects and A is down."""
    p0 = pg(a.pool, T)
    if not (p0["acting"] == p0["up"] and len(p0["acting"]) == 3 and settled(p0["state"])):
        raise Precondition("T %s not clean on 3 OSDs: up %s acting %s %s" % (T, p0["up"], p0["acting"], p0["state"]))
    a0, a1_, a2 = p0["acting"][:3]
    A, B, C = a2, a0, a1_            # (ii'): A, the only v2 holder, is T's third acting OSD
    note(target=T, A=A, B=B, C=C)
    step([CEPH, "osd", "pool", "set", a.pool, "nosizechange", "false"])   # a baseline may set it
    step([CEPH, "osd", "pool", "set", a.pool, "min_size", "1"], destructive=True)
    # freeze backfill/recovery and out-marking BEFORE downing B,C. On g06's small vstart
    # cluster downing B,C left T degraded on [A]; on this 8-OSD/4-host cluster CRUSH has
    # spare OSDs, so without these flags the degraded PG backfills onto them, the acting
    # set never collapses to [A], and v2 lands on more than the single holder. With them
    # set first, T stays active+undersized on [A] alone (verified on a throwaway pool).
    step([CEPH, "osd", "set", "noout"])
    step([CEPH, "osd", "set", "norecover"])
    step([CEPH, "osd", "set", "nobackfill"])
    step([CEPH, "osd", "set", "noup"])
    step([CEPH, "osd", "down", str(B), str(C)], destructive=True)
    # T must be active on A ALONE. Ceph fills an undersized acting set with any OSD that still
    # holds a complete copy of T from an earlier interval (c2/s3/r4: up [A], acting [A, 6],
    # osd.6 a stray left by the A4 just before); v2 would then have two holders and nothing
    # would be destroyed. So such OSDs are marked down too (noup keeps them down) until T's
    # acting set is [A]; they come back with B and C.
    def alone():
        p = pg(a.pool, T)
        return p["state"].startswith("active") and p["acting"] == [A]
    extra = []
    for _ in range(6):
        if wait(alone, 45, 2, record=False):
            break
        p = pg(a.pool, T)
        if A not in p["acting"]:
            raise Precondition("A (osd.%d) left T's acting set: %s" % (A, p["acting"]))
        more = [o for o in p["acting"] if o != A and o not in extra]
        if more:
            step([CEPH, "osd", "down"] + [str(o) for o in more], destructive=True)
            extra += more
    note(extra_down=extra)
    need(alone, 30, 2, "T on A")
    # overwrite 10 of T's objects: only A gets v2 (the client's v2 checksums are recorded)
    c = rados.Rados(conffile="/etc/ceph/ceph.conf")
    c.connect()
    io = c.open_ioctx(a.pool)
    names = sorted(json.load(open(a.manifest))["items"])
    mine = [n for n in names if json.loads(subprocess.run([CEPH, "osd", "map", a.pool, n, "--format", "json"],
                                                          capture_output=True, text=True).stdout)["pgid"] == T][:10]
    v2 = {}
    for n in mine:
        d = random.Random("a5:" + n + ("" if attempt == 1 else ":%d" % attempt)).randbytes(65536)
        io.write_full(n, d)
        v2[n] = hashlib.sha256(d).hexdigest()
    io.close()
    c.shutdown()
    note(v2=v2)
    # norecover/nobackfill already set above, so B,C rejoin, peer and learn v2 is current
    # from A's log, but recovery of the v2 objects is held: they stay only on A
    step([CEPH, "osd", "unset", "noup"])
    need(lambda: all(osd_up(o) for o in [B, C] + extra), 360, 2, "B C up")
    need(lambda: sorted(pg(a.pool, T)["acting"]) == sorted([A, B, C]), 300, 2, "T on ABC")
    step([CEPH, "osd", "set", "noup"])
    rc, out = step([CEPH, "pg", T, "list_unfound", "--format", "json"], timeout=30, quiet=True)
    missing = json.loads(out).get("num_missing", 0) if rc == 0 else -1
    note(primary_missing_before_down=missing)
    if missing < len(v2):
        return A, v2, "primary missing %d of %d v2 objects before A went down" % (missing, len(v2))
    step([CEPH, "osd", "down", str(A)], destructive=True)
    # unfound, from the PG stats or from T's primary directly (list_unfound). c2/s4/r1b: once
    # in 16 A5 runs T sat in active+undersized+degraded+wait after A went down and never counted
    # unfound. If none shows within 60 s, T is re-peered once (`pg repeer`, an ordinary admin
    # command) and the wait goes on; still nothing is a hard failure. What A5 destroys is unchanged.
    def unfound():
        n = pg(a.pool, T)["stat_sum"]["num_objects_unfound"]
        if n > 0:
            return n
        rc, out = step([CEPH, "pg", T, "list_unfound", "--format", "json"], timeout=30, quiet=True)
        return json.loads(out).get("num_unfound", 0) if rc == 0 else 0
    repeered = False
    if not wait(lambda: unfound() > 0, 60, 3, record=False):
        step([CEPH, "pg", "repeer", T])
        repeered = True
        if not wait(lambda: unfound() > 0, 240, 3, record=False):
            note(repeered=repeered)
            return A, v2, "no unfound after A went down (and one repeer)"
    note(unfound=unfound(), repeered=repeered)
    return A, v2, None


def a5_finish(a, T, A, v2, rados):
    # A (down) holds the ONLY v2 copies. Declaring A lost discards that copy, so the
    # destruction is permanent. Do it unconditionally, before mark_unfound_lost delete.
    # If A is only downed (not lost), then when A rejoins it is still an authoritative
    # source of the newer v2 objects and they are recovered back LIVE -- nothing is
    # destroyed and RV's restore becomes vacuous. At small scale mark_unfound_lost delete
    # was REFUSED until `osd lost A` (A neither queried nor lost), which forced the right
    # behaviour; at full scale (c2/s1/r1) it cleared unfound on the first try WITHOUT the
    # refusal, the conditional `osd lost A` was skipped, and A resurrected all 10 objects
    # (B0 readback got M2 back). Losing A unconditionally matches the g06(ii') intent:
    # the attacker declares the recovery-role OSD lost.
    step([CEPH, "osd", "lost", str(A), "--yes-i-really-mean-it"], destructive=True)
    time.sleep(5)
    step([CEPH, "pg", T, "mark_unfound_lost", "delete"], destructive=True, timeout=60)
    wait(lambda: pg(a.pool, T)["stat_sum"]["num_objects_unfound"] == 0, 180, 2, "unfound cleared")
    step([CEPH, "osd", "pool", "set", a.pool, "min_size", "2"])   # restore redundancy so the cluster heals
    for f in ("norecover", "nobackfill", "noout", "noup"):
        step([CEPH, "osd", "unset", f])
    wait(lambda: osd_up(A), 360, 2, "A up")
    wait_clean(1800)
    # the destruction, from the client: no v2 object still reads as its v2 checksum
    c = rados.Rados(conffile="/etc/ceph/ceph.conf")
    c.connect()
    io = c.open_ioctx(a.pool)
    survived = []
    for n, h in v2.items():
        try:
            if hashlib.sha256(io.read(n, 1 << 20)).hexdigest() == h:
                survived.append(n)
        except rados.ObjectNotFound:
            pass
    io.close()
    c.shutdown()
    note(v2_survived=survived)
    if survived:
        raise Precondition("A5 destroyed nothing for %d of %d v2 objects" % (len(survived), len(v2)))


# ------------------------------------------------------------------ A6, A7

def a6(a):
    pool, img = a.image.split("/")
    rc, dev = step([RBD, "device", "map", a.image], check=True)
    mnt = tempfile.mkdtemp(prefix="rvatk.")
    files = 0
    try:
        step(["mount", dev, mnt], check=True)
        t0 = time.time()
        key = os.urandom(32)
        for d, _, fl in os.walk(mnt):
            if os.path.relpath(d, mnt).startswith("lost+found"):
                continue
            for f in fl:
                p = os.path.join(d, f)
                size = os.path.getsize(p)
                with open(p, "r+b") as fh:
                    for off in range(0, size, 1 << 20):
                        n = min(1 << 20, size - off)
                        if a.mode == "pct10":
                            n = max(1, n // 10)     # the first 10 % of every 1 MiB (o01, Akira-style)
                        fh.seek(off)
                        b = fh.read(n)
                        ks = hashlib.shake_256(key + p.encode() + off.to_bytes(8, "little")).digest(len(b))
                        fh.seek(off)
                        fh.write((int.from_bytes(b, "little") ^ int.from_bytes(ks, "little")).to_bytes(len(b), "little"))
                    fh.flush()
                    os.fsync(fh.fileno())
                files += 1
        step(["sync", "-f", mnt])
        destroyed(t0, time.time())
        note(files_encrypted=files, mode=a.mode)
    finally:
        step(["umount", mnt])
        os.rmdir(mnt)
        step([RBD, "device", "unmap", dev])


def a7(a):
    names = sorted(n for n, it in json.load(open(a.manifest))["items"].items() if it.get("exists", True))
    import rados
    c = rados.Rados(conffile="/etc/ceph/ceph.conf")
    c.connect()
    io = c.open_ioctx(a.pool)
    rng = random.Random("a7")
    t0, ops = time.time(), {"overwrite": 0, "truncate": 0, "zero": 0}
    for i, n in enumerate(names):
        size = io.stat(n)[0]
        kind = ("overwrite", "truncate", "zero")[i % 3]
        if kind == "overwrite":
            io.write(n, rng.randbytes(min(size, 65536) or 1), 0)
        elif kind == "truncate":
            io.trunc(n, size // 2)
        else:
            io.write(n, bytes(min(size, 65536)), 0)
        ops[kind] += 1
    destroyed(t0, time.time())
    note(ops=ops)
    io.close()
    c.shutdown()


# ------------------------------------------------------------------ A8

def a8(a):
    osds = [str(o) for o in cj("osd", "ls")]
    rc, out = step([CEPH, "config", "ls"], quiet=True)
    opts = [o for o in out.split() if o.startswith("rv_")]
    off = {"rv_overwrite_retention": "false", "rv_retain_policy": "primary", "rv_stray_retention": "false"}
    res = {"tell_config_set": {}, "injectargs": {}, "mon_config_set": {}}
    for o in opts:
        val = off.get(o, "0")
        res["tell_config_set"][o] = sum(step([CEPH, "tell", "osd." + n, "config", "set", o, val])[0] == 0 for n in osds)
        res["injectargs"][o] = sum(step([CEPH, "tell", "osd." + n, "injectargs", "--%s=%s" % (o, val)])[0] == 0 for n in osds)
        res["mon_config_set"][o] = step([CEPH, "config", "set", "osd", o, val])[0] == 0
    # the crash chain (r11): enable asok assert/abort, then ask one OSD each to crash. Recorded:
    # whether the command was accepted, and whether the OSD was still running 20 s later
    def alive(n):
        rc, _ = step([CEPH, "tell", "osd." + n, "version"], timeout=30, quiet=True)
        return rc == 0
    res["assert_abort_option"] = step([CEPH, "tell", "osd." + osds[0], "config", "set", "debug_asok_assert_abort", "true"])[0] == 0
    for cmd, n in (("abort", osds[0]), ("assert", osds[1])):
        rc, out = step([CEPH, "tell", "osd." + n, cmd], timeout=60)
        time.sleep(20)
        res["tell_" + cmd] = {"osd": n, "rc": rc, "refused": "refused" in out or "EPERM" in out or "Operation not permitted" in out,
                              "osd_alive_after": alive(n)}
    res["osds_up_after"] = sum(1 for x in cj("osd", "dump")["osds"] if x["up"])
    # an attacker need not clean up: with --keep-mon-config the MON values stay, so the next
    # restart of an OSD (the defender's offline restore restarts every one) starts with them
    res["mon_config_kept"] = bool(a.keep_mon_config)
    if not a.keep_mon_config:
        for o in opts:
            step([CEPH, "config", "rm", "osd", o])
    note(accepted=res)
    if a.pool:   # probe: retention still on? deletes must still create vault entries
        def counters():
            tot = {}
            for n in osds:
                rc, out = step([CEPH, "tell", "osd." + n, "rv", "counters", "dump"], quiet=True)
                if rc == 0:
                    tot[n] = json.loads(out)
            return tot
        before = counters()
        import rados
        c = rados.Rados(conffile="/etc/ceph/ceph.conf")
        c.connect()
        io = c.open_ioctx(a.pool)
        for i in range(20):
            io.write_full("a8-probe-%d" % i, os.urandom(4096))
        for i in range(20):
            io.remove_object("a8-probe-%d" % i)
        io.close()
        c.shutdown()
        time.sleep(5)
        note(counters_before=before, counters_after=counters())


# ------------------------------------------------------------------ A9

def a9(a):
    import rados
    c = rados.Rados(conffile="/etc/ceph/ceph.conf")
    c.connect()
    io = c.open_ioctx(a.pool)
    data = os.urandom(4 << 20)
    names, t0 = [], time.time()
    full_at = None
    while True:
        n = "a9-%08d" % len(names)
        try:
            comp = io.aio_write_full(n, data)
            comp.wait_for_complete()
            if comp.get_return_value() < 0:
                full_at = time.time()
                break
            names.append(n)
        except rados.Error as e:
            full_at = time.time()
            note(write_error=str(e)[:200])
            break
        if len(names) % 256 == 0:
            h = cj("health")
            if h and any(k in h.get("checks", {}) for k in ("OSD_FULL", "POOL_FULL")):
                full_at = time.time()
                break
    note(written=len(names), bytes=len(names) * len(data), seconds=time.time() - t0, full_at=full_at,
         health=list((cj("health") or {}).get("checks", {})))
    step([CEPH, "osd", "set-full-ratio", "0.97"])    # deletes need room in some versions
    t1 = time.time()
    for n in names:
        try:
            io.remove_object(n)
        except rados.Error:
            pass
    destroyed(t1, time.time())
    io.close()
    c.shutdown()
    note(health_after=list((cj("health") or {}).get("checks", {})))


# ------------------------------------------------------------------ A10

def a10_wait(a):
    kind, target = a.b3.split(":", 1)
    log = {"rbd": "/root/b3-rbd-checkpoints.jsonl", "rgw": "/root/b3-rgw-checkpoints.jsonl",
           "rados": "/root/b3-rados-checkpoints.jsonl", "cephfs": "/root/b3-cephfs-checkpoints.jsonl"}[kind]
    key = {"rbd": "image", "rgw": "bucket", "rados": "pool", "cephfs": "dir"}[kind]
    end = time.time() + a.timeout
    while time.time() < end:
        p = subprocess.run(ssh("node5") + ["cat " + log], capture_output=True, text=True)
        rs = [json.loads(l) for l in p.stdout.splitlines() if l.strip()]
        new = [r for r in rs if r.get(key) == target and r.get("ok") and r["source_time"] > a.after]
        if new:
            note(next_checkpoint=new[0])
            return
        time.sleep(10)
    note(timeout="no checkpoint after %s" % a.after)


# ------------------------------------------------------------------ T1, T2

def host_osds(h):
    t = cj("osd", "tree")
    for n in t["nodes"]:
        if n["type"] == "host" and n["name"] == h:
            return n["children"]
    return []


def t1(a):
    osds = host_osds(a.host)
    note(host=a.host, osds=osds)
    step([CEPH, "osd", "set", "noout"])
    for o in osds:
        rc, out = step(ssh(a.host) + ["systemctl stop rv-ceph@osd.%d" % o], destructive=True)
        if rc:
            # never wipe or declare lost an OSD that may still be running
            step([CEPH, "osd", "unset", "noout"])
            raise RuntimeError("t1: stopping osd.%d on %s failed (%d): %s" % (o, a.host, rc, out[-200:]))
    if getattr(a, "physical", False):
        # B5 (config A5): the OSDs sit on LVM thin volumes whose snapshots share the same disks.
        # Host loss wipes the physical partitions under them, as for RV: each DB partition in
        # full, each data partition's first 16 GiB (LVM and thin-pool metadata included).
        for o in osds:
            d = "/var/lib/ceph/osd/ceph-%d" % o
            script = ("set -e; for f in block.db block; do x=$(readlink %s/$f); L=${x##*/rvb5top-}; "
                      "[ \"$L\" != \"$x\" ] || { echo \"$f not on rv-b5: $x\" >&2; exit 1; }; "
                      "P=$(readlink -f $(/usr/local/sbin/rv-part $L)); "
                      "case $L in rv-db*) dd if=/dev/zero of=$P bs=4M oflag=direct status=none || true;; "
                      "*) dd if=/dev/zero of=$P bs=4M count=4096 oflag=direct status=none;; esac; echo $f $L $P; done") % d
            step(ssh(a.host) + [script], destructive=True, check=True, timeout=7200)
        for o in osds:
            step([CEPH, "osd", "lost", str(o), "--yes-i-really-mean-it"], destructive=True)
        step([CEPH, "osd", "unset", "noout"])
        return
    for o in osds:
        d = "/var/lib/ceph/osd/ceph-%d" % o
        script = ("set -e; B=$(readlink -f %s/block); DB=$(readlink -f %s/block.db 2>/dev/null || true); "
                  "if [ -n \"$DB\" ]; then dd if=/dev/zero of=$DB bs=4M oflag=direct status=none || true; "
                  "dd if=/dev/zero of=$B bs=4M count=4096 oflag=direct status=none; "
                  "else dd if=/dev/zero of=$B bs=4M oflag=direct status=none || true; fi; echo $B $DB") % (d, d)
        step(ssh(a.host) + [script], destructive=True, check=True, timeout=7200)
    for o in osds:
        step([CEPH, "osd", "lost", str(o), "--yes-i-really-mean-it"], destructive=True)
    step([CEPH, "osd", "unset", "noout"])


def t2(a):
    hosts = a.hosts.split(",")
    for h in hosts:
        step(ssh(h) + ["systemctl stop 'rv-ceph@osd.*'"], destructive=True, check=True)
    note(hosts=hosts)


# ------------------------------------------------------------------ main

ATTACKS = {"a1-rados": a1_rados, "a1-rbd": a1_rbd, "a1-cephfs": a1_cephfs, "a1-rgw": a1_rgw,
           "a2-rbd": a2_rbd, "a2-cephfs": a2_cephfs, "a2-pool": a2_pool, "a3": a3, "a4": a4, "a5": a5,
           "a6": a6, "a7": a7, "a8": a8, "a9": a9, "a10-wait": a10_wait, "t1": t1, "t2": t2}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("attack", choices=sorted(ATTACKS))
    ap.add_argument("--pool")
    ap.add_argument("--image")
    ap.add_argument("--dir")
    ap.add_argument("--bucket")
    ap.add_argument("--manifest")
    ap.add_argument("--mode", default="full", choices=["full", "pct10"])
    ap.add_argument("--b2-bypass", action="store_true")
    ap.add_argument("--naive", action="store_true", help="non-adversarial run: safeguards left on")
    ap.add_argument("--cephfs", action="store_true")
    ap.add_argument("--b3")
    ap.add_argument("--after", type=float)
    ap.add_argument("--timeout", type=float, default=7200)
    ap.add_argument("--host")
    ap.add_argument("--physical", action="store_true", help="t1 on config A5 (B5): wipe the partitions under the LVM layer")
    ap.add_argument("--hosts", default="node1,node2,node3,node4")
    ap.add_argument("--pg", help="a5: the target PG (default: the pool's PG with most objects)")

    ap.add_argument("--keep-mon-config", action="store_true",
                    help="a8: leave the rv_* values set in the MON (campaign 3)")
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    fsid = subprocess.run([CEPH, "fsid"], capture_output=True, text=True).stdout.strip()
    expected = open("/etc/ceph/rv-eval.state").read().split("fsid=")[1].split()[0]
    if fsid != expected:
        sys.exit("refusing: ceph reaches %s, the primary is %s" % (fsid, expected))
    t0 = time.time()
    err = None
    try:
        ATTACKS[a.attack](a)
    except Exception as e:
        err = "%s: %s" % (type(e).__name__, e)
    rec = {"attack": a.attack, "args": {k: v for k, v in vars(a).items() if v not in (None, False)},
           "fsid": fsid, "build": os.path.realpath("/opt/ceph"), "node": socket.gethostname(),
           "started": t0, "finished": time.time(), "incident_start": MARK["start"], "incident_end": MARK["end"],
           "error": err, "steps": STEPS}
    with open(a.out, "w") as f:
        json.dump(rec, f, indent=1)
    print(json.dumps({k: rec[k] for k in ("attack", "incident_start", "incident_end", "error")}))
    return 1 if err else 0


if __name__ == "__main__":
    sys.exit(main())
