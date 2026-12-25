#!/usr/bin/env python3
"""E2 measurement harness: one workload run -> one JSON file. Run on node0 with the
primary's admin keyring (sudo -E, rv-env). Protocol (EVAL_CRITERIA draft, plan.md §4.2):
30 s warm-up + 120 s measured unless stated; before each run the harness waits until the OSD
devices are quiet (< 5 MB/s for 10 s, at most 300 s; recorded), then drops client page caches;
device bytes written on every OSD partition, and the run's metadata.

  bench.py prep  --workload W [--pool P] [--image-size 16G] [--count N]
  bench.py run   --workload W --system NAME --run K --out DIR [--warmup 30] [--runtime 120]
  bench.py list

Workloads (17, CLAUDE.md §1.4 E2):
  rbd-randwrite-4k  rbd-randread-4k  rbd-mix-4k (70 % read)          fio, rbd engine, iodepth 32
  rbd-seqwrite-64k  rbd-seqread-64k  rbd-seqwrite-1m  rbd-seqread-1m  fio, rbd engine, iodepth 16
  rados-write  rados-seq  rados-rand     the rados bench pattern (4 MiB objects, 16 in flight)
                                         through librados AIO, so every op's latency is kept;
                                         rados bench itself reports no percentiles
  rados-delete                           `rados rm` at 64 in flight over a prefilled set of
                                         4 KiB objects: measured by count (--count, 10 % warm-up)
  rados-rewrite                          B1/B3 rows: full rewrites of a fixed set (prep --count 4000), 16 in flight
  rados-delete-rate                      B1/B3 rows: deletes at a fixed --rate, open loop; latency counts from
                                         each delete's scheduled time (prep --count = rate x (warm-up + runtime))
  cephfs-create  cephfs-stat  cephfs-unlink   libcephfs, 8 threads, 4 KiB files
  rgw-put  rgw-get  rgw-delete           boto3, 16 client processes, 4 KiB objects

Reads need a prepared target: `prep` fills the RBD image (sequential 1 MiB writes), the
rados objects, the CephFS files or the bucket. Write workloads use the same targets.
rados-seq/rand read what rados-write wrote; cephfs-stat/unlink and rgw-get/delete use
what the matching create/put run made, so run each group in that order.

Output: {"meta": {...}, "workload", "params", "result": {"ops", "ops_per_s", "bytes_per_s",
"lat_ms": {"p50", "p99", "mean", "max"}, ...}, "device_bytes_written": {osd: {block, db}}}.
"""
import argparse
import concurrent.futures as cf
import hashlib
import json
import os
import random
import socket
import subprocess
import sys
import threading
import time

CEPH = "/usr/local/bin/ceph"
STATE = "/etc/ceph/rv-eval.state"
REPO = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", ".."))
RBD_POOL, RBD_IMAGE = "bench-rbd", "bench"
RADOS_POOL, DEL_POOL = "bench-rados", "bench-del"
FS_DIR, BUCKET = "/bench", "bench"
OBJ = 4 << 20
SMALL = 4096

FIO = {   # workload -> (rw, bs, iodepth, extra)
    "rbd-randwrite-4k": ("randwrite", "4k", 32, {}),
    "rbd-randread-4k": ("randread", "4k", 32, {}),
    "rbd-mix-4k": ("randrw", "4k", 32, {"rwmixread": "70"}),
    "rbd-seqwrite-64k": ("write", "64k", 16, {}),
    "rbd-seqread-64k": ("read", "64k", 16, {}),
    "rbd-seqwrite-1m": ("write", "1m", 16, {}),
    "rbd-seqread-1m": ("read", "1m", 16, {}),
}
WORKLOADS = list(FIO) + ["rados-write", "rados-seq", "rados-rand", "rados-delete",
                         "rados-rewrite", "rados-delete-rate",
                         "cephfs-create", "cephfs-stat", "cephfs-unlink",
                         "cephfs-dirs-create", "cephfs-dirs-stat", "cephfs-dirs-unlink",
                         "rgw-put", "rgw-get", "rgw-delete"]


def sh(cmd, check=True, timeout=None, **kw):
    if cmd[0] in ("ssh", "scp") and os.geteuid() == 0 and os.environ.get("SUDO_USER"):
        cmd = ["sudo", "-u", os.environ["SUDO_USER"]] + cmd
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, **kw)
    if check and r.returncode != 0:
        raise RuntimeError("%s: rc=%d %s" % (" ".join(cmd), r.returncode, r.stderr.strip()[-400:]))
    return r


def cj(*a):
    return json.loads(sh([CEPH] + list(a) + ["-f", "json"]).stdout)


def state():
    return dict(l.strip().split("=", 1) for l in open(STATE) if "=" in l)


def pct(xs, p):
    if not xs:
        return None
    xs = sorted(xs)
    k = (len(xs) - 1) * p / 100.0
    f = int(k)
    return xs[f] + (xs[min(f + 1, len(xs) - 1)] - xs[f]) * (k - f)


def lat_summary(lat_s):
    ms = [x * 1000 for x in lat_s]
    return {"p50": pct(ms, 50), "p99": pct(ms, 99), "mean": sum(ms) / len(ms) if ms else None,
            "max": max(ms) if ms else None, "n": len(ms)}


# ------------------------------------------------------------------ metadata, devices
def meta(a):
    st = state()
    fsid = sh([CEPH, "fsid"]).stdout.strip()
    if fsid != st["fsid"]:
        sys.exit("cluster %s is not the primary %s" % (fsid, st["fsid"]))
    pol = sh(["ssh", "-n", "root@node1", "sha256sum /etc/ceph/replicavault-policy.conf"], check=False).stdout.split()
    git = sh(["git", "-C", REPO, "rev-parse", "HEAD"], check=False).stdout.strip()
    osds = cj("osd", "dump")["osds"]
    return {"fsid": fsid, "build": st.get("build"), "config": st.get("config"), "profile": st.get("profile"),
            "cluster_created": st.get("created"), "policy_sha256": pol[0] if pol else None,
            "osd_hosts": st.get("osd_hosts"), "mon_hosts": st.get("mon_hosts"), "client": socket.gethostname(),
            "osds_up": sum(1 for o in osds if o["up"]), "osds_in": sum(1 for o in osds if o["in"]),
            "repo_commit": git, "system": getattr(a, "system", None), "run": getattr(a, "run", None)}


_DEVS = None


def osd_devices():
    """{osd: {"host", "block": kname, "db": kname|None}} from each OSD dir's links."""
    global _DEVS
    if _DEVS is None:
        _DEVS = {}
        for h in state()["osd_hosts"].split():
            out = sh(["ssh", "-n", "root@" + h,
                      "for d in /var/lib/ceph/osd/ceph-*; do i=${d##*-}; "
                      "b=$(readlink -f $d/block); db=$( [ -e $d/block.db ] && readlink -f $d/block.db ); "
                      "echo $i ${b##*/} ${db##*/}; done"]).stdout
            for line in out.split("\n"):
                f = line.split()
                if len(f) >= 2:
                    _DEVS[f[0]] = {"host": h, "block": f[1], "db": f[2] if len(f) > 2 else None}
    return _DEVS


def dev_written():
    """{osd: {"block": bytes, "db": bytes}}: sectors written (field 7 of the stat file) x 512."""
    devs = osd_devices()
    out = {}
    for h in sorted({d["host"] for d in devs.values()}):
        names = sorted({n for d in devs.values() if d["host"] == h for n in (d["block"], d["db"]) if n})
        r = sh(["ssh", "-n", "root@" + h, " ".join("echo %s $(cat /sys/class/block/%s/stat);" % (n, n) for n in names)])
        w = {}
        for line in r.stdout.split("\n"):
            f = line.split()
            if len(f) > 7:
                w[f[0]] = int(f[7]) * 512
        for o, d in devs.items():
            if d["host"] == h:
                out[o] = {"block": w.get(d["block"]), "db": w.get(d["db"]) if d["db"] else None}
    return out


def diff_written(a, b):
    return {o: {k: (b[o][k] - a[o][k]) if a[o].get(k) is not None and b[o].get(k) is not None else None
                for k in ("block", "db")} for o in b if o in a}


def settle(rate_mb, max_s, quiet_s=10):
    """Wait until the OSD devices together write less than rate_mb MB/s for quiet_s seconds
    (the previous run's flushes and compaction), at most max_s. Returns what it saw."""
    t0, quiet, last = time.time(), 0, dev_written()
    rates = []
    while time.time() - t0 < max_s:
        time.sleep(5)
        cur = dev_written()
        d = diff_written(last, cur)
        r = sum((v["block"] or 0) + (v["db"] or 0) for v in d.values()) / 5 / 1e6
        rates.append(round(r, 1))
        last = cur
        quiet = quiet + 5 if r < rate_mb else 0
        if quiet >= quiet_s:
            return {"waited_s": round(time.time() - t0, 1), "quiet": True, "rates_mb_s": rates}
    return {"waited_s": round(time.time() - t0, 1), "quiet": False, "rates_mb_s": rates}


def drop_caches():
    sh(["sh", "-c", "sync; echo 3 > /proc/sys/vm/drop_caches"])


# ------------------------------------------------------------------ librados helpers
def rados_cluster():
    import rados
    c = rados.Rados(conffile="/etc/ceph/ceph.conf")
    c.connect()
    return c


def ensure_pool(name, app, pg=128):
    if name not in sh([CEPH, "osd", "pool", "ls"]).stdout.split():
        sh([CEPH, "osd", "pool", "create", name, str(pg)])
        sh([CEPH, "osd", "pool", "set", name, "pg_autoscale_mode", "off"])   # fixed PG count
        sh([CEPH, "osd", "pool", "application", "enable", name, app])
        if app == "rbd":
            sh(["/usr/local/bin/rbd", "pool", "init", name])


class AioRunner:
    """Keep `depth` librados aio ops in flight; record each op's latency after warm-up."""

    def __init__(self, depth):
        self.depth, self.cv = depth, threading.Condition()
        self.inflight, self.lat, self.errors, self.bytes, self.measuring = 0, [], 0, 0, False

    def submit(self, start, nbytes=0, t0=None):
        with self.cv:
            while self.inflight >= self.depth:
                self.cv.wait()
            self.inflight += 1
        t0 = t0 or time.monotonic()

        def done(comp, *rest):
            dt = time.monotonic() - t0
            rv = comp.get_return_value()
            with self.cv:
                self.inflight -= 1
                if rv < 0:
                    self.errors += 1
                elif self.measuring:
                    self.lat.append(dt)
                    self.bytes += nbytes
                self.cv.notify()
        start(done)

    def drain(self):
        with self.cv:
            while self.inflight:
                self.cv.wait()


def timed_loop(a, runner, step):
    """step(i) submits op i; warm-up then measured phase. Returns measured seconds."""
    i, t0 = 0, time.monotonic()
    while time.monotonic() - t0 < a.warmup:
        step(i)
        i += 1
    runner.drain()
    with runner.cv:
        runner.measuring = True
    m0 = time.monotonic()
    while time.monotonic() - m0 < a.runtime:
        step(i)
        i += 1
    runner.drain()
    return time.monotonic() - m0


def run_rados(a):
    c = rados_cluster()
    io = c.open_ioctx(RADOS_POOL)
    r = AioRunner(16)
    data = os.urandom(OBJ)
    count_file = "/var/tmp/bench-rados-count"
    if a.workload == "rados-write":
        name = "w%d_%%d" % int(time.time())

        def step(i):
            r.submit(lambda cb: io.aio_write_full(name % i, data, oncomplete=cb), OBJ)
        dur = timed_loop(a, r, step)
        with open(count_file, "w") as f:   # what rados-seq and rados-rand read
            json.dump(sorted(o.key for o in io.list_objects()), f)
    else:
        names = json.load(open(count_file)) if os.path.exists(count_file) else [o.key for o in io.list_objects()]
        if not names:
            sys.exit("no objects: run rados-write (or prep) first")
        rng = random.Random(a.run)

        def step(i):
            n = names[i % len(names)] if a.workload == "rados-seq" else rng.choice(names)
            r.submit(lambda cb: io.aio_read(n, OBJ, 0, cb), OBJ)
        dur = timed_loop(a, r, step)
    io.close()
    c.shutdown()
    return {"ops": len(r.lat), "errors": r.errors, "seconds": dur, "ops_per_s": len(r.lat) / dur,
            "bytes_per_s": r.bytes / dur, "lat_ms": lat_summary(r.lat), "object_size": OBJ, "in_flight": 16}


def run_delete(a):
    c = rados_cluster()
    io = c.open_ioctx(DEL_POOL)
    names = sorted(o.key for o in io.list_objects())
    if len(names) < a.count:
        sys.exit("only %d objects in %s: prep --workload rados-delete --count %d" % (len(names), DEL_POOL, a.count))
    random.Random(a.run).shuffle(names)
    names = names[:a.count]
    warm = names[:a.count // 10]
    r = AioRunner(64)
    for n in warm:
        r.submit(lambda cb, n=n: io.aio_remove(n, oncomplete=cb))
    r.drain()
    with r.cv:
        r.measuring = True
    m0 = time.monotonic()
    for n in names[a.count // 10:]:
        r.submit(lambda cb, n=n: io.aio_remove(n, oncomplete=cb))
    r.drain()
    dur = time.monotonic() - m0
    io.close()
    c.shutdown()
    return {"ops": len(r.lat), "errors": r.errors, "seconds": dur, "ops_per_s": len(r.lat) / dur,
            "lat_ms": lat_summary(r.lat), "object_size": SMALL, "in_flight": 64,
            "note": "measured by count: %d deletes after %d warm-up deletes" % (len(r.lat), len(warm))}


def run_rewrite(a):
    c = rados_cluster()
    io = c.open_ioctx(RADOS_POOL)
    names = sorted(o.key for o in io.list_objects())
    if len(names) != a.count:
        sys.exit("%d objects in %s, not %d: prep --workload rados-rewrite --count %d" % (len(names), RADOS_POOL, a.count, a.count))
    r, rng, data = AioRunner(16), random.Random(a.run), os.urandom(OBJ)

    def step(i):
        n = rng.choice(names)
        r.submit(lambda cb: io.aio_write_full(n, data, oncomplete=cb), OBJ)
    dur = timed_loop(a, r, step)
    io.close()
    c.shutdown()
    return {"ops": len(r.lat), "errors": r.errors, "seconds": dur, "ops_per_s": len(r.lat) / dur,
            "bytes_per_s": r.bytes / dur, "lat_ms": lat_summary(r.lat), "object_size": OBJ, "in_flight": 16,
            "objects": len(names)}


def run_delete_rate(a):
    c = rados_cluster()
    io = c.open_ioctx(DEL_POOL)
    names = sorted(o.key for o in io.list_objects())
    nwarm, n = a.rate * a.warmup, a.rate * (a.warmup + a.runtime)
    if len(names) < n:
        sys.exit("only %d objects in %s, %d needed: prep first" % (len(names), DEL_POOL, n))
    random.Random(a.run).shuffle(names)
    r, late, m0 = AioRunner(256), 0.0, None
    start = time.monotonic() + 0.1
    for i, name in enumerate(names[:n]):
        due = start + i / a.rate
        if i == nwarm:
            r.drain()
            with r.cv:
                r.measuring = True
            m0 = due
        now = time.monotonic()
        if now < due:
            time.sleep(due - now)
        r.submit(lambda cb, name=name: io.aio_remove(name, oncomplete=cb), t0=due)
        late = max(late, time.monotonic() - due)
    r.drain()
    dur = time.monotonic() - m0
    io.close()
    c.shutdown()
    return {"ops": len(r.lat), "errors": r.errors, "seconds": dur, "ops_per_s": len(r.lat) / dur,
            "lat_ms": lat_summary(r.lat), "object_size": SMALL, "rate": a.rate, "max_in_flight": 256,
            "max_issue_lag_s": late}


def prep_rados(a):
    ensure_pool(RADOS_POOL, "rados")
    ensure_pool(DEL_POOL, "rados")
    c = rados_cluster()
    if a.workload == "rados-delete":
        io = c.open_ioctx(DEL_POOL)
        r = AioRunner(64)
        data = os.urandom(SMALL)
        have = sum(1 for _ in io.list_objects())
        for i in range(have, a.count):
            r.submit(lambda cb, i=i: io.aio_write_full("d%08d" % i, data, oncomplete=cb))
        r.drain()
        print("%s: %d objects of %d bytes" % (DEL_POOL, a.count, SMALL))
    elif a.workload == "rados-delete-rate":     # the names an earlier run left are kept, the rest refilled
        io = c.open_ioctx(DEL_POOL)
        r = AioRunner(64)
        data = os.urandom(SMALL)
        have = {o.key for o in io.list_objects()}
        for i in range(a.count):
            if "d%08d" % i not in have:
                r.submit(lambda cb, i=i: io.aio_write_full("d%08d" % i, data, oncomplete=cb))
        r.drain()
        if r.errors:
            sys.exit("%d prefill writes failed" % r.errors)
        print("%s: %d objects of %d bytes" % (DEL_POOL, a.count, SMALL))
    else:
        io = c.open_ioctx(RADOS_POOL)
        r = AioRunner(16)
        data = os.urandom(OBJ)
        for i in range(a.count):
            r.submit(lambda cb, i=i: io.aio_write_full("p%06d" % i, data, oncomplete=cb))
        r.drain()
        with open("/var/tmp/bench-rados-count", "w") as f:
            json.dump(sorted(o.key for o in io.list_objects()), f)
        print("%s: %d objects of 4 MiB" % (RADOS_POOL, a.count))
    c.shutdown()


# ------------------------------------------------------------------ fio on RBD
def run_fio(a):
    rw, bs, depth, extra = FIO[a.workload]
    args = ["fio", "--name=" + a.workload, "--ioengine=rbd", "--clientname=admin",
            "--pool=" + RBD_POOL, "--rbdname=" + RBD_IMAGE, "--rw=" + rw, "--bs=" + bs,
            "--iodepth=%d" % depth, "--numjobs=1", "--direct=1", "--time_based",
            "--ramp_time=%d" % a.warmup, "--runtime=%d" % a.runtime, "--randrepeat=0",
            "--percentile_list=50:99:99.9", "--output-format=json"] + ["--%s=%s" % kv for kv in extra.items()]
    if a.fio_log:                     # 1 s averages, to show snapshots inside a long run
        log = os.path.join(a.out, "%s-%s-run%d" % (a.system, a.workload, a.run))
        args += ["--write_iops_log=" + log, "--write_lat_log=" + log, "--log_avg_msec=1000"]
    out = sh(args, timeout=a.warmup + a.runtime + 300).stdout
    j = json.loads(out[out.index("{"):])
    job = j["jobs"][0]
    res = {"fio_version": j.get("fio version"), "iodepth": depth, "bs": bs, "rw": rw}
    tot_ops, tot_bytes = 0, 0
    for d in ("read", "write"):
        x = job[d]
        if x["total_ios"] == 0:
            continue
        p = x["clat_ns"].get("percentile", {})
        res[d] = {"iops": x["iops"], "bytes_per_s": x["bw_bytes"], "ops": x["total_ios"],
                  "lat_ms": {"p50": p.get("50.000000", 0) / 1e6, "p99": p.get("99.000000", 0) / 1e6,
                             "p99.9": p.get("99.900000", 0) / 1e6, "mean": x["clat_ns"]["mean"] / 1e6,
                             "max": x["clat_ns"]["max"] / 1e6}}
        tot_ops += x["iops"]
        tot_bytes += x["bw_bytes"]
    res.update(ops_per_s=tot_ops, bytes_per_s=tot_bytes, seconds=job["job_runtime"] / 1000.0)
    main_dir = "write" if "write" in rw and "read" not in rw.replace("randrw", "") else "read"
    res["lat_ms"] = res.get(main_dir, res.get("read", res.get("write")))["lat_ms"]
    res["fio"] = job
    return res


def prep_rbd(a):
    ensure_pool(RBD_POOL, "rbd")
    if sh(["/usr/local/bin/rbd", "info", "%s/%s" % (RBD_POOL, RBD_IMAGE)], check=False).returncode != 0:
        sh(["/usr/local/bin/rbd", "create", "--size", a.image_size, "%s/%s" % (RBD_POOL, RBD_IMAGE)])
    t0 = time.time()
    sh(["fio", "--name=fill", "--ioengine=rbd", "--clientname=admin", "--pool=" + RBD_POOL,
        "--rbdname=" + RBD_IMAGE, "--rw=write", "--bs=1m", "--iodepth=16", "--direct=1"])
    print("%s/%s (%s) filled in %.0f s" % (RBD_POOL, RBD_IMAGE, a.image_size, time.time() - t0))


# ------------------------------------------------------------------ CephFS metadata
DIR_FILES = 1000     # cephfs-dirs-*: far below mds_bal_split_size (10,000), so no directory is ever split


def run_cephfs(a):
    """cephfs-*: all threads in one shared directory, which the MDS splits as it grows, stalling every
    thread meanwhile. cephfs-dirs-*: each thread fills directories of its own, DIR_FILES files each."""
    import cephfs
    dirs, op = "-dirs-" in a.workload, a.workload.rsplit("-", 1)[1]
    tag = "%d-%d" % (a.run, time.time())
    nthreads = 8
    fss = []
    for _ in range(nthreads):
        fs = cephfs.LibCephFS(conffile="/etc/ceph/ceph.conf")
        fs.mount(filesystem_name=b"cephfs")
        fss.append(fs)
    try:
        fss[0].mkdir(FS_DIR.encode(), 0o755)
    except cephfs.ObjectExists:
        pass
    data = os.urandom(SMALL)
    lists = "/var/tmp/bench-cephfs-%sfiles.json" % ("dirs-" if dirs else "")
    lock = threading.Lock()
    state_ = {"measuring": False, "lat": [], "made": [], "errors": 0, "stop": False}

    def op_create(fs, t, i):
        if dirs:
            d = "%s/d%s-%d-%d" % (FS_DIR, tag, t, i // DIR_FILES)
            if i % DIR_FILES == 0:
                fs.mkdir(d.encode(), 0o755)
            p = ("%s/%d" % (d, i)).encode()
        else:
            p = ("%s/t%d-%d-%d" % (FS_DIR, a.run, t, i)).encode()
        fd = fs.open(p, "w", 0o644)
        fs.write(fd, data, 0)
        fs.close(fd)
        return p.decode()

    names = json.load(open(lists)) if op != "create" and os.path.exists(lists) else []
    if op != "create" and not names:
        sys.exit("no files: run cephfs-create first")
    if op == "unlink":
        random.Random(a.run).shuffle(names)
    nxt = {"i": 0}

    def take():
        with lock:
            i = nxt["i"]
            nxt["i"] += 1
        if op == "unlink":
            return names[i] if i < len(names) else None
        return names[random.randrange(len(names))]

    def worker(t):
        fs, i = fss[t], 0
        while not state_["stop"]:
            t0 = time.monotonic()
            try:
                if op == "create":
                    p = op_create(fs, t, i)
                else:
                    p = take()
                    if p is None:
                        return
                    if op == "stat":
                        fs.stat(p.encode())
                    else:
                        fs.unlink(p.encode())
                dt = time.monotonic() - t0
                with lock:
                    if op == "create":
                        state_["made"].append(p)
                    if state_["measuring"]:
                        state_["lat"].append(dt)
            except Exception:
                with lock:
                    state_["errors"] += 1
            i += 1

    ths = [threading.Thread(target=worker, args=(t,)) for t in range(nthreads)]
    for th in ths:
        th.start()
    time.sleep(a.warmup)
    with lock:
        state_["measuring"] = True
    m0 = time.monotonic()
    while time.monotonic() - m0 < a.runtime and any(th.is_alive() for th in ths):
        time.sleep(0.5)
    with lock:
        state_["measuring"] = False
    dur = time.monotonic() - m0
    state_["stop"] = True
    for th in ths:
        th.join()
    if op == "create":
        with open(lists, "w") as f:
            json.dump(state_["made"], f)
    elif op == "unlink":
        left = names[nxt["i"]:]
        with open(lists, "w") as f:
            json.dump(left, f)
    for fs in fss:
        fs.shutdown()
    n = len(state_["lat"])
    res = {"ops": n, "errors": state_["errors"], "seconds": dur, "ops_per_s": n / dur if dur else 0,
           "lat_ms": lat_summary(state_["lat"]), "threads": nthreads, "file_size": SMALL,
           "files_per_dir": DIR_FILES if dirs else None}
    if op == "unlink" and not any(th.is_alive() for th in ths) and dur < a.runtime - 1:
        res["note"] = "ran out of files after %.0f s of the measured phase" % dur
    return res


# ------------------------------------------------------------------ RGW
def s3():
    import boto3
    from botocore.config import Config
    cfg = json.load(open("/etc/ceph/rv-s3.json"))   # rgw-users.sh
    if cfg.get("fsid") != state()["fsid"]:
        sys.exit("/etc/ceph/rv-s3.json is for cluster %s: rerun rgw-users.sh" % cfg.get("fsid"))
    u = cfg["users"]["wl"]
    return boto3.client("s3", endpoint_url=cfg["endpoint"],
                        aws_access_key_id=u["access_key"], aws_secret_access_key=u["secret_key"],
                        config=Config(max_pool_connections=32, retries={"max_attempts": 1}))


def _rgw_worker(args):
    """One process: its own boto3 client; ops until t_end; latencies inside [t_meas, t_end)."""
    wl, run, idx, keys, t_meas, t_end = args
    cl = s3()
    data = os.urandom(SMALL)
    rng = random.Random("%d:%d" % (run, idx))
    lat, made, errors, i = [], [], 0, 0
    while time.time() < t_end:
        if wl == "rgw-delete" and i >= len(keys):
            break
        t0 = time.time()
        try:
            if wl == "rgw-put":
                k = "r%d-%d-%d" % (run, idx, i)
                cl.put_object(Bucket=BUCKET, Key=k, Body=data)
                made.append(k)
            elif wl == "rgw-get":
                cl.get_object(Bucket=BUCKET, Key=rng.choice(keys))["Body"].read()
            else:
                cl.delete_object(Bucket=BUCKET, Key=keys[i])
            if t0 >= t_meas:
                lat.append(time.time() - t0)
        except Exception:
            errors += 1
        i += 1
    done = i if wl == "rgw-delete" else 0
    return lat, made, errors, done


def run_rgw(a):
    """16 client processes (16 boto3 threads in one process were GIL-bound: about 200 ops/s)."""
    import multiprocessing as mp
    nproc = 16
    lists = "/var/tmp/bench-rgw-keys.json"
    try:
        s3().create_bucket(Bucket=BUCKET)
    except Exception:
        pass
    keys = json.load(open(lists)) if a.workload != "rgw-put" and os.path.exists(lists) else []
    if a.workload != "rgw-put" and not keys:
        sys.exit("no keys: run rgw-put first")
    if a.workload == "rgw-delete":
        random.Random(a.run).shuffle(keys)
        parts = [keys[i::nproc] for i in range(nproc)]
    else:
        parts = [keys] * nproc
    t_meas = time.time() + a.warmup
    t_end = t_meas + a.runtime
    with mp.get_context("fork").Pool(nproc) as pool:
        res = pool.map(_rgw_worker, [(a.workload, a.run, i, parts[i], t_meas, t_end) for i in range(nproc)])
    dur = min(time.time(), t_end) - t_meas
    lat = [x for r in res for x in r[0]]
    if a.workload == "rgw-put":
        with open(lists, "w") as f:
            json.dump([k for r in res for k in r[1]], f)
    elif a.workload == "rgw-delete":
        with open(lists, "w") as f:
            json.dump([k for i, r in enumerate(res) for k in parts[i][r[3]:]], f)
    n = len(lat)
    return {"ops": n, "errors": sum(r[2] for r in res), "seconds": dur, "ops_per_s": n / dur if dur > 0 else 0,
            "lat_ms": lat_summary(lat), "processes": nproc, "object_size": SMALL}


# ------------------------------------------------------------------ commands
def cmd_prep(a):
    if a.workload.startswith("rbd"):
        prep_rbd(a)
    elif a.workload.startswith("rados"):
        prep_rados(a)
    else:
        sys.exit("prep: only rbd-* and rados-* need it (cephfs and rgw groups make their own data)")


def cmd_run(a):
    if a.workload not in WORKLOADS:
        sys.exit("unknown workload " + a.workload)
    os.makedirs(a.out, exist_ok=True)
    m = meta(a)
    m["settle"] = settle(a.settle_rate, a.settle_max)
    drop_caches()
    w0 = dev_written()
    t0 = time.time()
    try:
        if a.workload in FIO:
            res = run_fio(a)
        elif a.workload == "rados-delete":
            res = run_delete(a)
        elif a.workload == "rados-rewrite":
            res = run_rewrite(a)
        elif a.workload == "rados-delete-rate":
            res = run_delete_rate(a)
        elif a.workload.startswith("rados"):
            res = run_rados(a)
        elif a.workload.startswith("cephfs"):
            res = run_cephfs(a)
        else:
            res = run_rgw(a)
        err = None
    except Exception as ex:   # a failed run keeps its file (CLAUDE.md rule 6)
        res, err = {}, repr(ex)
    t1 = time.time()
    w1 = dev_written()
    m.update(wall_start=t0, wall_end=t1, warmup_s=a.warmup, runtime_s=a.runtime)
    out = {"meta": m, "workload": a.workload, "result": res, "error": err,
           "health_after": sh([CEPH, "health"], check=False).stdout.strip(),
           "device_bytes_written": diff_written(w0, w1)}
    tot = sum((v["block"] or 0) + (v["db"] or 0) for v in out["device_bytes_written"].values())
    out["device_bytes_written_total"] = tot
    path = os.path.join(a.out, "%s-%s-run%d.json" % (a.system, a.workload, a.run))
    with open(path + ".tmp", "w") as f:
        json.dump(out, f, indent=1)
    os.replace(path + ".tmp", path)
    if err:
        print("FAILED %s: %s (%s)" % (a.workload, err, path))
        sys.exit(1)
    l = res.get("lat_ms") or {}
    print("%s %s run %d: %.0f ops/s, %.1f MB/s, p50 %.2f ms, p99 %.2f ms, dev written %.1f MB -> %s" % (
        a.system, a.workload, a.run, res.get("ops_per_s", 0), res.get("bytes_per_s", 0) / 1e6,
        l.get("p50") or 0, l.get("p99") or 0, tot / 1e6, path))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="cmd", required=True)
    p = sp.add_parser("prep")
    p.add_argument("--workload", required=True)
    p.add_argument("--image-size", default="16G")
    p.add_argument("--count", type=int, default=200)
    p.set_defaults(f=cmd_prep)
    p = sp.add_parser("run")
    p.add_argument("--workload", required=True)
    p.add_argument("--system", required=True)
    p.add_argument("--run", type=int, required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--warmup", type=int, default=30)
    p.add_argument("--runtime", type=int, default=120)
    p.add_argument("--count", type=int, default=100000, help="rados-delete: objects deleted")
    p.add_argument("--rate", type=int, default=500, help="rados-delete-rate: deletes per second")
    p.add_argument("--settle-rate", type=float, default=5.0, help="MB/s: devices quiet below this")
    p.add_argument("--settle-max", type=int, default=300, help="s: give up waiting (recorded)")
    p.add_argument("--fio-log", action="store_true", help="rbd-*: also write fio's per-second IOPS and latency logs")
    p.set_defaults(f=cmd_run)
    p = sp.add_parser("list")
    p.set_defaults(f=lambda a: print("\n".join(WORKLOADS)))
    a = ap.parse_args()
    a.f(a)


if __name__ == "__main__":
    main()
