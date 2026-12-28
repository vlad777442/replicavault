#!/usr/bin/env python3
"""Phase 5, the census on config B (notes/dyn/phase5-protocol.md): how long it takes over many
objects, what it costs, and what a client sees meanwhile.   run.sh census.py --out DIR [--smoke]
Pool "census" holds N objects of 4 KiB; switching it from fixed to dynamic starts a census on every
OSD. The client load is E2's 4 KiB random write on bench-rbd, which stays in fixed mode."""
import argparse, json, os, re, sys, threading, time
import overhead as o
from overhead import RUN, CEPH, ev, sh, cj, on, HOSTS, e1, e2
import datetime


def fill(pool, a, b):
    import rados
    c = rados.Rados(conffile="/etc/ceph/ceph.conf"); c.connect()
    io, data, sem, bad = c.open_ioctx(pool), os.urandom(4096), threading.Semaphore(256), []
    def done(x):
        if x.get_return_value() < 0:
            bad.append(x.get_return_value())
        sem.release()
    for i in range(a, b):
        sem.acquire()
        # 1,000 groups of the rbd form, so that the per-group part of the census is exercised too
        io.aio_write_full("rbd_data.%012x.%016x" % (i % 1000, i // 1000), data, oncomplete=done)
    for _ in range(256):
        sem.acquire()
    io.close(); c.shutdown()
    if bad:
        raise RuntimeError("%d writes failed" % len(bad))


def census_lines(since):
    """per host: start (the pool is counted), end and objects read of the census since a wall time"""
    out = {}
    for h, ls in o.osd_log("counted per|census read|census of pool").items():
        r = {}
        for l in ls:
            t = datetime.datetime.strptime(l.split()[0], "%Y-%m-%dT%H:%M:%S.%f%z").timestamp()
            if t < since:
                continue
            if "counted per" in l:
                r = {"start": t}
            elif "census read" in l and "start" in r:
                r.update(end=t, objects=int(re.search(r"census read (\d+)", l)[1]), seconds=t - r["start"])
        out[h] = r
    return out


def settle_then(fn):
    e2.bench  # E2's settle runs inside bench.py; here the devices settle before the switch
    import bench
    bench.settle(5.0, 300)
    return fn()


def policy(sections):
    # 24 h, so that nothing falls due and is released during the test
    o.policy(sections, default="24h 24h 0")


def reclaimer_idle(limit=1800):
    """wait until no OSD's reclaimer thread has used 0.1 s of CPU over 15 s: no pass, no census"""
    t = time.time()
    def rcl():
        return [json.loads(on(h, "tail -1 /root/p5-cpu.jsonl").stdout)["rcl"] for h in HOSTS]
    while True:
        a = rcl()
        time.sleep(15)
        if all(y - x < 0.1 for x, y in zip(a, rcl())):
            return ev("reclaimer_idle", waited_s=round(time.time() - t))
        if time.time() > t + limit:
            raise RuntimeError("the reclaimer is still busy")


def load(k, tag, smoke):
    r = e2.bench("run", "--workload", "rbd-randwrite-4k", "--system", tag, "--run", k, "--out", RUN["dir"], "--settle-max", 5,
                 *(["--warmup", 2, "--runtime", 10] if smoke else ["--warmup", 30, "--runtime", 120]))
    j = json.load(open("%s/%s-rbd-randwrite-4k-run%d.json" % (RUN["dir"], tag, k)))
    return {"t0": j["meta"]["wall_start"], "t1": j["meta"]["wall_end"], "iops": j["result"]["ops_per_s"], "lat": j["result"]["lat_ms"]}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--smoke", action="store_true")
    ap.add_argument("--objects", default="1000000,4000000")
    a = ap.parse_args()
    d = os.path.abspath(a.out)
    os.makedirs(d)                                   # a new directory every time
    RUN.update(dir=d, experiment="P5-census", smoke=a.smoke, started=time.time(), rounds=[])
    ids = o.fresh("dyn", None, pools=(("bench-rbd", "rbd"), ("census", "rados")), profile=o.NP)
    policy({})
    o.sampler(True)
    e2.bench("prep", "--workload", "rbd-randwrite-4k", "--image-size", "2G" if a.smoke else "50G")
    dyn = {ids["census"]: "windows = 2h 2h 0\ngroup = rbd\n" + o.DYN}
    have = 0
    for n in ((20000,) if a.smoke else [int(x) for x in a.objects.split(",")]):
        t = time.time()
        fill("census", have, n)
        have = n
        ev("filled", objects=n, seconds=round(time.time() - t))
        time.sleep(60)
        for k in range(1, (1 if a.smoke else 5) + 1):
            r = {"objects": n, "round": k}
            for mode in (("fixed", "census") if k % 2 else ("census", "fixed")):
                reclaimer_idle()
                tag = "%s%dk" % (mode, n // 1000)
                if mode == "fixed":
                    r[mode] = settle_then(lambda: load(k, tag, a.smoke))
                    continue
                # before the policy is written: an OSD can load it at once
                t = settle_then(lambda: (time.time(), policy(dyn))[0])
                while not all("start" in x for x in census_lines(t).values()):
                    if time.time() > t + 180:
                        raise RuntimeError("no census started")
                    time.sleep(2)
                r[mode] = load(k, tag, a.smoke)
                while True:
                    c = census_lines(t)
                    if all("end" in x for x in c.values()):
                        break
                    if time.time() > t + 7200:
                        raise RuntimeError("census not finished: %s" % c)
                    time.sleep(5)
                r["census_log"] = c
                # the load counts only if every OSD's census covered all of it
                r["covered"] = all(x["start"] <= r[mode]["t0"] and x["end"] >= r[mode]["t1"] for x in c.values())
                policy({})                         # drops the counts, so that the next switch starts a new one
                time.sleep(45)
            RUN["rounds"].append(r)
            ev("round", n=n, k=k, covered=r["covered"], census_s=[round(x["seconds"]) for x in r["census_log"].values()],
               objects=[x["objects"] for x in r["census_log"].values()], iops=[round(r[m]["iops"]) for m in ("fixed", "census")],
               p99=[r[m]["lat"]["p99"] for m in ("fixed", "census")])
    o.sampler(False)
    RUN["df"] = cj("osd", "df")
    RUN["final_fsck"] = e2.fsck_all()
    if not RUN["final_fsck"]["all_clean"]:
        raise RuntimeError("fsck")
    RUN["ended"] = time.time()
    ev("CENSUSDONE", minutes=round((RUN["ended"] - RUN["started"]) / 60))


if __name__ == "__main__":
    main()
