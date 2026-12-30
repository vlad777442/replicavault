#!/usr/bin/env python3
"""What a reclaimer pass costs (notes/dyn/pass-cost-protocol.md). On node0:
  run.sh passcost.py --out DIR [--smoke]
Pools get the ids 2 to 8, one digit, which the tracer relies on. Windows are 24 h: nothing is released."""
import argparse, json, multiprocessing as mp, os, re, subprocess, threading, time
import overhead as o
from overhead import RUN, CEPH, HOSTS, ev, sh, cj, on, e1, e2
PC = "/build/p5/passcost"
POOLS = (("pdel", 64), ("prec128", 32), ("prec512", 16), ("prec16", 64), ("ret100k", 16), ("ret1m", 32), ("bench-rbd", 64))
PROF = "rv-passcost"
EPOCH = 120
OFFLINE = "node2"


def profile(retain):
    d = o.DEPLOY + "/profiles/"
    t = open(d + o.PROFILE + ".conf").read()
    for a, b in (("rv_reclaim_interval = 60\n", "rv_reclaim_interval = 86400\n"), ("rv_epoch_seconds = 600\n", "rv_epoch_seconds = %d\n" % EPOCH),
                 ("rv_overwrite_retention = true\n", "rv_overwrite_retention = %s\n" % retain)):
        assert t.count(a) == 1, a
        t = t.replace(a, b)
    open(d + PROF + ".conf", "w").write(t)


def _worker(pool, items, job, q, res):
    """job: ("full", size) | ("delete",) | ("blocks", n): overwrite n blocks of 4 KiB, every other one"""
    import rados
    c = rados.Rados(conffile="/etc/ceph/ceph.conf"); c.connect()
    io, sem, bad = c.open_ioctx(pool), threading.Semaphore(q), []
    data, blk = os.urandom(job[1]) if job[0] == "full" else b"", os.urandom(4096)
    def done(x):
        if x.get_return_value() < 0:
            bad.append(x.get_return_value())
        sem.release()
    for i in items:
        n = "rbd_data.%012x.%016x" % (i % 1000, i // 1000)
        sem.acquire()
        if job[0] == "full":
            io.aio_write_full(n, data, oncomplete=done)
        elif job[0] == "delete":
            io.aio_remove(n, oncomplete=done)
        else:
            with rados.WriteOpCtx() as op:
                for b in range(job[1]):
                    op.write(blk, b * 8192)
                io.operate_aio_write_op(op, n, oncomplete=done)
    for _ in range(q):
        sem.acquire()
    io.close(); c.shutdown()
    res.put(len(bad))


def bulk(pool, a, b, job, procs=8, q=32):
    t, res = time.time(), mp.Queue()
    ps = [mp.Process(target=_worker, args=(pool, range(a + k, b, procs), job, q, res)) for k in range(procs)]
    [p.start() for p in ps]
    bad = sum(res.get() for _ in ps)
    [p.join() for p in ps]
    if bad:
        raise RuntimeError("%s: %d operations failed" % (pool, bad))
    ev("bulk", pool=pool, a=a, b=b, job=job, seconds=round(time.time() - t))


def restart(hosts, drop=True, before=None):
    sh([CEPH, "osd", "set", "noout"])
    for h in hosts:
        i = HOSTS.index(h)
        on(h, "systemctl stop rv-ceph@osd.%d; while pgrep -x ceph-osd >/dev/null; do sleep 1; done; %s" % (i, "sync; echo 3 > /proc/sys/vm/drop_caches" if drop else "true"))
        if before:
            before(h, i)
        on(h, "systemctl reset-failed rv-ceph@osd.%d 2>/dev/null; systemctl start rv-ceph@osd.%d" % (i, i))
        for _ in range(120):
            if cj("osd", "stat")["num_up_osds"] == 4:
                break
            time.sleep(2)
        e1.wait_clean()
    sh([CEPH, "osd", "unset", "noout"])


VER = [0.9]
def touch():
    """a changed policy file starts a pass at the next check (30 s); the windows stay"""
    VER[0] = 0.9 if VER[0] != 0.9 else 0.91
    t = "[global]\nversion = 1\nfreeze = false\nvault_warn_ratio = %s\n\n[default]\nwindows = 24h 24h 0\n" % VER[0]
    for h in HOSTS:
        sh(["ssh", "-o", "BatchMode=yes", "root@" + h, "cat > /etc/ceph/.p.new && chown root:root /etc/ceph/.p.new && chmod 644 /etc/ceph/.p.new && "
            "mv /etc/ceph/.p.new /etc/ceph/replicavault-policy.conf"], input=t)


def tracer(full):
    t = open(o.HERE + "/passcost.bt.in").read().replace("BIN", "/opt/ceph-dyn/bin/ceph-osd")
    # light: without the maps that only the per-call probes fill
    t = t.replace("//FULL\n", "") if full else re.sub(r"(print|clear)\(@\w+\); ", "", t.split("//FULL\n")[0])
    for h in HOSTS:
        on(h, "systemctl stop p5bt 2>/dev/null; true")
        sh(["ssh", "-o", "BatchMode=yes", "root@" + h, "cat > /root/p.bt"], input=t)
        on(h, "rm -f /root/p.out; systemd-run -q --unit=p5bt --collect sh -c 'bpftrace -B line /root/p.bt > /root/p.out 2>&1'")
    for h in HOSTS:
        for _ in range(60):
            if "\nready" in "\n" + on(h, "grep -x ready /root/p.out", check=False).stdout:
                break
            time.sleep(1)
        else:
            raise RuntimeError("tracer not ready on " + h)


def traced(what, stage, start, full=True, limit=2400):
    """start a pass on every OSD with the tracer attached and read what it printed"""
    tracer(full)
    t0 = time.time()
    start()
    out = {}
    for h in HOSTS:
        while '"ev":"end"' not in (x := on(h, "sed '1,/^ready$/d' /root/p.out").stdout):
            if time.time() > t0 + limit:
                raise RuntimeError("no pass on %s: %s" % (h, x[-300:]))
            time.sleep(3)
        out[h] = x
    for h in HOSTS:
        on(h, "systemctl stop p5bt; true")
    res = {}
    for h, x in out.items():
        r = {"raw": x}
        for l in x[:x.index('"ev":"end"')].splitlines():
            if l.startswith('{"ev":"pass"'):
                r.update({k: v / 1e9 if k not in ("batches", "start") else v for k, v in json.loads(l).items() if k != "ev"})
            elif l.startswith('{"ev":"scan'):
                j = json.loads(l); r[j["ev"]] = j["s"] / 1e9
            elif m := re.match(r"@(\w+)\[(-?\d+)\]: count (\d+), average \d+, total (\d+)", l):
                r.setdefault(m[1], {})[m[2]] = [int(m[3]), int(m[4]) / 1e9]
        res[h] = r
    RUN["live"].append({"stage": stage, "what": what, "full": full, "hosts": res})
    ev("pass", stage=stage, what=what, full=full, **{h: {"pass": round(r["s"], 1), "scan_meta": round(r.get("scan_meta", 0), 1), "retired": round(r.get("scan_retired", 0), 1),
        "n": sum(v[0] for v in r.get("ga", {}).values()), "list": [round(v[1], 1) for v in r.get("ls", {}).values()],
        "getattrs": round(sum(v[1] for v in r.get("ga", {}).values()), 1), "stat": round(sum(v[1] for v in r.get("st", {}).values()), 1), "off": round(r["off"], 1)} for h, r in res.items()})


def offline(stage, modes=("list", "full", "s0", "s10")):
    def go(h, i):
        def run(m, drop):
            if drop:
                on(h, "sync; echo 3 > /proc/sys/vm/drop_caches")
            r = on(h, "/root/rvscan -i %d --setuser ceph --setgroup ceph --log-to-file=false --modes %s" % (i, m), timeout=7200)
            for l in r.stdout.splitlines():
                if l.startswith("{"):
                    j = json.loads(l)
                    RUN["offline"].append({"stage": stage, "host": h, "cold": drop, "modes": m, **j})
                    ev("offline", stage=stage, cold=drop, mode=j["mode"], wall=round(j["wall"], 2), cpu=round(j["cpu"], 2), entries=j["entries"], list_s=round(j["list"][0], 2), read=j["read"], errors=j["errors"], split=j["split"])
        for m in modes:
            run(m, True)
        run("list,list,full,full,s0,s1,s10,s100,contig" + (",retired" if stage[0] == "T" else ""), False)
    restart([OFFLINE], before=go)


def stage(name, load=False):
    time.sleep(60)
    RUN["counts"][name] = cj("osd", "df")
    traced("cold", name, lambda: [t.start() for t in [threading.Thread(target=restart, args=(HOSTS,))]])
    while cj("osd", "stat")["num_up_osds"] != 4 or "noout" in cj("osd", "dump")["flags"]:
        time.sleep(3)
    e1.wait_clean()
    for k in (1, 2, 3):
        traced("warm%d" % k, name, touch)
    traced("light", name, touch, full=False)
    if load:
        f = open(RUN["dir"] + "/load.txt", "w")
        p = subprocess.Popen([e1.RBD, "bench", "--io-type", "write", "--io-pattern", "rand", "--io-size", "4K", "--io-threads", "64", "--io-total", "4T", "bench-rbd/load"], stdout=f, stderr=f)
        time.sleep(90)
        RUN["load_t"] = [time.time()]
        traced("load", name, touch)
        RUN["load_t"].append(time.time())
        time.sleep(90)
        p.terminate(); p.wait()
        time.sleep(60)
    offline(name)
    json.dump(RUN, open(RUN["dir"] + "/run.json", "w"), indent=1)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--smoke", action="store_true")
    a = ap.parse_args()
    s = 100 if a.smoke else 1
    d = os.path.abspath(a.out)
    os.makedirs(d)
    RUN.update(dir=d, experiment="P5-passcost", smoke=a.smoke, started=time.time(), live=[], offline=[], counts={})
    o.PGS.update({p: str(n) for p, n in POOLS})
    profile("false")
    ids = o.fresh("dyn", None, pools=[(p, "rbd" if p == "bench-rbd" else "rados") for p, _ in POOLS], profile=PROF)
    assert [ids[p] for p, _ in POOLS] == list(range(2, 9)), ids
    touch()
    for h in HOSTS:
        sh(["scp", "-q", PC + "/rvscan", "root@%s:/root/" % h])
    o.sampler(True)
    N = 2000000 // s
    bulk("pdel", 0, N, ("full", 4096))
    bulk("prec128", 0, 50000 // s, ("full", 1 << 20), q=8)
    bulk("prec512", 0, 5000 // s, ("full", 4 << 20), q=4)
    bulk("prec16", 0, 250000 // s, ("full", 1 << 17), q=16)
    bulk("ret100k", 0, 133333 // s, ("full", 4096))
    bulk("ret1m", 0, 1200000 // s, ("full", 4096))
    sh([e1.RBD, "create", "--size", "20G", "bench-rbd/load"])
    sh([e1.RBD, "bench", "--io-type", "write", "--io-pattern", "seq", "--io-size", "4M", "--io-threads", "16", "--io-total", "1G" if a.smoke else "20G", "bench-rbd/load"], timeout=3600)

    bulk("pdel", 0, N // 10, ("delete",))
    stage("D100k")
    bulk("pdel", N // 10, N, ("delete",))
    stage("D1m", load=True)

    # retention on, by restart: the option is locked at run time
    for h in HOSTS:
        on(h, "sed -i 's/^rv_overwrite_retention = false/rv_overwrite_retention = true/' /etc/ceph/ceph.conf; grep -c '^rv_overwrite_retention = true' /etc/ceph/ceph.conf")
    restart(HOSTS, drop=False)

    def rounds(pool, n, blocks, k):
        for _ in range(k):
            t = time.time()
            bulk(pool, 0, n, ("blocks", blocks), q=8)
            time.sleep(max(0, t + EPOCH + 5 - time.time()))      # the next round starts in a later epoch
    rounds("prec128", 50000 // s, 128, 4)
    stage("R100k")
    rounds("prec512", 5000 // s, 512, 2)
    stage("Rbig")
    rounds("prec16", 250000 // s, 16, 8)
    stage("R1m")

    sh([CEPH, "config", "set", "mon", "mon_allow_pool_delete", "true"])
    for p, st in (("ret100k", "T100k"), ("ret1m", "T1m")):
        assert e1.state_get("fsid") == sh([CEPH, "fsid"]).stdout.strip()
        ev("delete_pool", pool=p, why="made for this measurement")
        sh([CEPH, "osd", "pool", "rm", p, p, "--yes-i-really-really-mean-it"])
        time.sleep(120)
        stage(st)
    o.sampler(False)
    RUN["df"] = [cj("df"), cj("osd", "df")]
    RUN["warnings"] = [l for l in sh([CEPH, "log", "last", "10000", "warn", "cluster"], check=False, quiet=True).stdout.splitlines()][-200:]
    RUN["final_fsck"] = e2.fsck_all()
    RUN["ended"] = time.time()
    json.dump(RUN, open(d + "/run.json", "w"), indent=1)
    ev("PASSCOSTDONE", clean=RUN["final_fsck"]["all_clean"], minutes=round((RUN["ended"] - RUN["started"]) / 60))


if __name__ == "__main__":
    main()
