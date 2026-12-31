#!/usr/bin/env python3
"""The throttle sweep and the scanning share (RP_CRITERIA.md). On node0, through run.sh:
  run.sh sweep.py a --out DIR [--smoke]       cost to the client, four settings, five rounds; the bound at the largest vault
  run.sh sweep.py b --out DIR --a DIR_OF_A    the highest destruction rate with a bounded backlog
  run.sh sweep.py share --out DIR --setting 0.1 --rate N [--off]    1 M standing entries and a 20-min stream
Amended by notes/dyn/rp-criteria-amendment-1.md and -2.md. The build rp with rv_reclaim_names_first on (share --off: off). Released objects and scan times come from uprobes
in the OSDs, not from log lines; probes sit only on calls the reclaimer alone makes, a few dozen a second."""
import argparse, bisect, json, multiprocessing as mp, os, random, re, statistics as st, subprocess, sys, threading, time
import overhead as o
import passcost as p
from overhead import RUN, CEPH, HOSTS, ev, sh, cj, on, e1, e2
sys.path.insert(0, os.path.abspath(o.HERE + "/../.."))
import pgmap  # noqa: E402

SET = {1.0: 10000, 0.3: 30000, 0.1: 80000, 0.03: 200000}       # rv_reclaim_sleep: rv_reclaim_max_per_pass
PROF = "rv-rp"
NS = 1e9
BIN = "/opt/ceph/bin/ceph-osd"


def profile(names=True, epoch=600):
    d = o.DEPLOY + "/profiles/"
    t = open(d + o.PROFILE + ".conf").read()
    a = "rv_epoch_seconds = 600\n"
    assert t.count(a) == 1
    t = t.replace(a, "rv_epoch_seconds = %d\n" % epoch) + "rv_reclaim_names_first = %s\n" % ("true" if names else "false")
    open(d + PROF + ".conf", "w").write(t)


def save():
    json.dump(RUN, open(RUN["dir"] + "/run.json", "w"), indent=1)


UP = {}         # host: when its OSD last started
TRACING = [False]
def setting(sleep, limit):
    """startup options: every OSD restarts, and begins with a full pass. The tracer keeps running meanwhile: attached
    afterwards it would miss passes that have begun (listpair.py's first run waited an hour for one)."""
    for h in HOSTS:
        on(h, r"sed -i 's/^rv_reclaim_sleep = .*/rv_reclaim_sleep = %s/; s/^rv_reclaim_max_per_pass = .*/rv_reclaim_max_per_pass = %d/' /etc/ceph/ceph.conf" % (sleep, limit))
    if not TRACING[0]:
        tracer(True)
    p.restart(HOSTS, drop=False)
    UP.update({h: float(on(h, "stat -c %Y /proc/$(pgrep -x ceph-osd)").stdout) for h in HOSTS})
    for i in range(4):
        got = json.loads(sh([CEPH, "tell", "osd.%d" % i, "config", "get", "rv_reclaim_sleep", "-f", "json"], quiet=True).stdout)
        assert abs(float(got["rv_reclaim_sleep"]) - sleep) < 1e-9, got
    ev("setting", sleep=sleep, limit=limit)


MADE = {}
def make(pool, n, size):
    """n more objects, made with overwrite retention off: otherwise each gets a creation record (existed0=0), which holds a
    delete of the same epoch until two epochs are over, and is an item of the backlog itself. Call before setting()."""
    def retention(on_):
        for h in HOSTS:
            on(h, "sed -i 's/^rv_overwrite_retention = .*/rv_overwrite_retention = %s/' /etc/ceph/ceph.conf" % on_)
        tracer(False)
        p.restart(HOSTS, drop=False)
        for i in range(4):
            got = json.loads(sh([CEPH, "tell", "osd.%d" % i, "config", "get", "rv_overwrite_retention", "-f", "json"], quiet=True).stdout)
            assert got["rv_overwrite_retention"] == on_, got
    retention("false")
    a = MADE.get(pool, 0)
    MADE[pool] = a + n
    p.bulk(pool, a, a + n, ("full", size))
    retention("true")
    tracer(True)


POL = {}
def policy(**kw):
    """kw: pool=(windows, frozen)"""
    POL.update(kw)
    o.policy({RUN["ids"][k.replace("_", "-")]: "windows = %s\nfreeze = %s\n" % (w, "true" if f else "false") for k, (w, f) in POL.items()}, default="3650d 3650d 0")
    return time.time()


# ------------------------------------------------------------------ uprobes: P begin end full scan_ns; R end objects

SYMS = None
def tracer(start):
    global SYMS
    TRACING[0] = start
    if SYMS is None:
        t = sh(["nm", BIN], quiet=True).stdout
        SYMS = {k: re.search(r" [TtWw] (_ZN12replicavault9Reclaimer%sE\S*)$" % k, t, re.M)[1] for k in ("4pass", "4scan", "10scan_names", "7release")}
        z = re.search(r" [TtWw] (_ZN12replicavault9Reclaimer8do_pauseE\S*)$", t, re.M)
        SYMS["8do_pause"] = z and z[1]          # none: a build that doesn't pace its listing
    P, S, N, R, Z = ("%s:%s" % (BIN, SYMS[k]) for k in ("4pass", "4scan", "10scan_names", "7release", "8do_pause"))
    t = """
uprobe:%s { @b = nsecs; @f = (uint64)0; @c = (uint64)0; @sb = (uint64)0; }
uprobe:%s { @sb = nsecs; @f = (uint64)1; @z = (uint64)0; }
uprobe:%s { @sb = nsecs; @z = (uint64)0; }
uprobe:%s { @zb = nsecs; }
uretprobe:%s { @z = @z + (nsecs - @zb); }
uretprobe:%s, uretprobe:%s { @c = nsecs - @sb; printf("S %%llu %%llu %%llu %%llu\\n", @sb, nsecs, @f, @z); }
uprobe:%s { @n = (*(uint64 *)(arg1 + 8) - *(uint64 *)arg1) / 8; }
uretprobe:%s { printf("R %%llu %%llu\\n", nsecs, @n); }
uretprobe:%s /@b/ { printf("P %%llu %%llu %%llu %%llu\\n", @b, nsecs, @f, @c); }
BEGIN { printf("ready\\n"); }
""" % (P, S, N, Z, Z, S, N, R, R, P)
    if not SYMS["8do_pause"]:
        t = "\n".join(l for l in t.split("\n") if ":None" not in l)
    for h in HOSTS:
        on(h, "systemctl stop p5rp 2>/dev/null; true")
        if start:
            sh(["ssh", "-o", "BatchMode=yes", "root@" + h, "cat > /root/rp.bt"], input=t, quiet=True)
            on(h, "echo \"T $(date +%s.%N) $(awk '{print $1}' /proc/uptime)\" >> /root/rp.out; systemd-run -q --unit=p5rp --collect sh -c 'bpftrace -B line /root/rp.bt >> /root/rp.out 2>&1'")
    for h in HOSTS if start else []:
        for _ in range(60):
            if on(h, "tail -n 5 /root/rp.out | grep -c ready || true", check=False).stdout.strip() not in ("", "0"):
                break
            time.sleep(1)
        else:
            raise RuntimeError("tracer not ready on " + h)


def mono(h):
    """wall - monotonic clock of a host; node0's wall clock is within NTP of it"""
    return float(on(h, "python3 -c 'import time; print(time.time() - time.clock_gettime(time.CLOCK_MONOTONIC))'").stdout)


class Ev:
    """what the tracers have written so far, per host, in wall time"""

    def __init__(self):
        self.pos, self.off = {h: 0 for h in HOSTS}, {h: mono(h) for h in HOSTS}
        self.P, self.R, self.S = ({h: [] for h in HOSTS} for _ in range(3))

    def poll(self):
        def one(h):
            t = on(h, "tail -c +%d /root/rp.out" % (self.pos[h] + 1)).stdout
            t = t[:t.rfind("\n") + 1]
            self.pos[h] += len(t.encode())
            for l in t.splitlines():
                f = l.split()
                if len(f) == 5 and f[0] == "P":
                    self.P[h].append((int(f[1]) / NS + self.off[h], int(f[2]) / NS + self.off[h], int(f[3]), int(f[4]) / NS))
                elif len(f) == 5 and f[0] == "S":
                    self.S[h].append((int(f[1]) / NS + self.off[h], int(f[2]) / NS + self.off[h], int(f[3]), int(f[4]) / NS))
                elif len(f) == 3 and f[0] == "R":
                    self.R[h].append((int(f[1]) / NS + self.off[h], int(f[2])))
        ts = [threading.Thread(target=one, args=(h,)) for h in HOSTS]
        [t.start() for t in ts]
        [t.join() for t in ts]
        return self

    def released(self, h, a, b):
        return sum(n for t, n in self.R[h] if a <= t < b)

    def scanning(self, h, a, b):
        """share of the time, without the pauses (amendment 2); a scan partly in the window counts in proportion"""
        return sum(max(0, min(y, b) - max(x, a)) * (1 - z / (y - x)) for x, y, _, z in self.S[h]) / (b - a)

    def elapsed(self, h, a, b):
        """the same with the pauses"""
        return sum(max(0, min(y, b) - max(x, a)) for x, y, _, _ in self.S[h]) / (b - a)

    def wait(self, what, f, limit=1800):
        t = time.time()
        while not all(f(h) for h in HOSTS):
            if time.time() > t + limit:
                raise RuntimeError("timeout: " + what)
            time.sleep(3)
            self.poll()


# ------------------------------------------------------------------ the backlog

def holders(pool):
    """name -> the two OSDs that keep an entry of it (primary and first replica)"""
    pid = RUN["ids"][pool]
    n = [x for x in cj("osd", "pool", "ls", "detail") if x["pool_id"] == pid][0]["pg_num"]
    act = {x["pgid"]: x["acting"] for x in cj("pg", "ls-by-pool", pool)["pg_stats"]}
    return pid, n, act


def _where(a):
    pid, n, act, names = a
    c = [0] * 4
    for x in names:
        for h in act[pgmap.pg_of(pid, n, x)][:2]:
            c[h] += 1
    return c


def count(pool, names):
    """entries these objects make, per OSD"""
    pid, n, act = holders(pool)
    with mp.Pool(16) as q:
        r = q.map(_where, [(pid, n, act, names[k::64]) for k in range(64)])
    return [sum(x[i] for x in r) for i in range(4)]


def nm(i):
    return "rbd_data.%012x.%016x" % (i % 1000, i // 1000)        # as passcost.py's worker names them


SEQ = {}
def fill(entries, extents=4):
    """about `entries` more items per OSD in the backlog: each object is overwritten, then deleted. Its record and its deleted
    state fall due together (chain rule), so whatever the order of release, half of the items are overwrite records."""
    n = entries        # two holders, four OSDs, two items each: one item per OSD and object
    a = SEQ.get("bk", 0)
    if a + n > MADE["bk"]:
        raise RuntimeError("out of objects: %d + %d > %d" % (a, n, MADE["bk"]))
    SEQ["bk"] = a + n
    time.sleep(602 - time.time() % 600)
    p.bulk("bk", a, a + n, ("blocks", extents))
    e = int(time.time() // 600)
    p.bulk("bk", a, a + n, ("delete",))
    c = [2 * x for x in count("bk", [nm(i) for i in range(a, a + n)])]
    RUN.setdefault("filled", []).append([time.time(), c])
    ev("filled", per_osd=c)
    # a record of epoch e is held until e + 2
    time.sleep(max(0, (e + 2) * 600 + 60 - time.time()))
    return c


def left(e):
    """entries of the backlog not yet released, per host"""
    t0 = RUN["filled"][0][0] if RUN.get("filled") else 0
    return {h: sum(c[i] for _, c in RUN.get("filled", [])) - e.released(h, RUN["drained"], 1e12) for i, h in enumerate(HOSTS)} if t0 else dict.fromkeys(HOSTS, 0)


def fio(w, secs, rate=None, log=None):
    """rate: operations/s in all"""
    rw = {"write": ["--rw=randwrite"], "mix": ["--rw=randrw", "--rwmixread=70"]}[w]
    r = [] if rate is None else ["--rate_iops=%d" % rate] if w == "write" else ["--rate_iops=%d,%d" % (rate * .7, rate * .3)]
    x = ["fio", "--name=" + w, "--ioengine=rbd", "--clientname=admin", "--pool=bench-rbd", "--rbdname=bench", "--bs=4k", "--iodepth=32",
         "--numjobs=1", "--direct=1", "--time_based", "--ramp_time=15", "--runtime=%d" % (secs - 15), "--randrepeat=0", "--unified_rw_reporting=1",
         "--lat_percentiles=1", "--clat_percentiles=0", "--percentile_list=50:99:99.9", "--output-format=json"] + rw + r
    if log:
        x += ["--write_lat_log=" + log, "--log_avg_msec=1000", "--log_max_value=1", "--log_unix_epoch=1"]        # the slowest operation of each second
    t0 = time.time()
    out = sh(x, quiet=True, timeout=secs + 300).stdout
    j = json.loads(out[out.index("{"):])["jobs"][0]["mixed"]
    q = j["lat_ns"]["percentile"]
    return {"begin": t0 + 15, "end": time.time(), "iops": j["iops"], "p50": q["50.000000"] / 1e6, "p99": q["99.000000"] / 1e6, "p999": q["99.900000"] / 1e6,
            "mean": j["lat_ns"]["mean"] / 1e6, "errors": j.get("error", 0)}


# ------------------------------------------------------------------ A

def frozen(e, f):
    """freeze or unfreeze the backlog; returns once every OSD does as told"""
    t = time.time()                 # before the first host has it: that host may start its pass before the last one has the file
    policy(bk=("5m 5m 0", f))
    if f:
        # the pass after the change is a full one
        e.wait("frozen", lambda h: any(x[2] and x[0] > t for x in e.P[h]))
        last = max([x[0] for h in HOSTS for x in e.R[h]], default=t)
        ev("frozen", last_release_after_s=round(last - t, 1))
    else:
        e.wait("release", lambda h: any(x[0] > t for x in e.R[h]))
    return t


def triple(e, w, rate, secs, need):
    """a release run between two frozen control runs"""
    e.poll()
    if min(left(e).values()) < need:
        ev("refill", left=left(e))
        fill(int(need * 1.5))
    r = {"workload": w, "rate": rate}
    r["c1"] = fio(w, secs, rate)
    t = frozen(e, False)
    r["r"] = fio(w, secs, rate)
    r["unfrozen_at"] = t
    e.poll()
    r["left"] = left(e)
    assert min(r["left"].values()) > 0, r["left"]
    r["frozen_at"] = frozen(e, True)
    r["c2"] = fio(w, secs, rate)
    e.poll()
    for k in ("c1", "r", "c2"):
        a, b = r[k]["begin"], r[k]["end"]
        r[k]["released_s"] = {h: e.released(h, a, b) / (b - a) for h in HOSTS}
        r[k]["scanning"] = {h: e.scanning(h, a, b) for h in HOSTS}
        r[k]["elapsed"] = {h: e.elapsed(h, a, b) for h in HOSTS}
    c = [r["c1"]["p99"], r["c2"]["p99"]]
    r["p99_ratio"] = r["r"]["p99"] / st.mean(c)
    r["iops_ratio"] = r["r"]["iops"] / st.mean([r["c1"]["iops"], r["c2"]["iops"]])
    r["controls_differ"] = max(c) / min(c) - 1
    ev("triple", w=w, p99=[round(r[k]["p99"], 2) for k in ("c1", "r", "c2")], ratio=round(r["p99_ratio"], 3), iops=round(r["iops_ratio"], 3),
       controls=round(r["controls_differ"], 3), released=round(st.mean(r["r"]["released_s"].values())), scanning=round(max(r["r"]["scanning"].values()), 3), elapsed=[round(max(r[k]["elapsed"].values()), 2) for k in ("c1", "r", "c2")])
    return r


def passes(on_):
    """off: no pass at all (option off, an interval of a day), but the one at start. For the next restart."""
    for h in HOSTS:
        on(h, "sed -i 's/^rv_reclaim_interval = .*/rv_reclaim_interval = %d/; s/^rv_reclaim_names_first = .*/rv_reclaim_names_first = %s/' /etc/ceph/ceph.conf"
           % ((60, "true") if on_ else (86400, "false")))


def started(h, x):
    """a pass or scan that began after the last restart of its OSD (the start time is in whole seconds)"""
    return x[0] > UP[h] - 1


def nopass(e, rate, secs, k):
    """one run per workload without passes: reported, not judged"""
    passes(False)
    # with the option off a pass also starts when something falls due: the last run's records must not, frozen or not
    policy(bench_rbd=("3650d 3650d 0", True))
    setting(1.0, SET[1.0])
    e.off = {h: mono(h) for h in HOSTS}
    e.wait("the pass at start", lambda h: any(started(h, x) for x in e.P[h]))
    time.sleep(30)
    for w in ("write", "mix"):
        r = fio(w, secs, rate[w])
        e.poll()
        busy = max(e.elapsed(h, r["begin"], r["end"]) for h in HOSTS)
        assert busy == 0, busy
        RUN["nopass"].append(dict(r, workload=w, round=k))
        ev("nopass", w=w, p50=round(r["p50"], 2), p99=round(r["p99"], 2), p999=round(r["p999"], 1), iops=round(r["iops"]), round=k)
        save()
    passes(True)
    policy(bench_rbd=("5m 5m 0", True))


def bound(e, s, n=20000):
    """n/2 entries per OSD fall due together, next to the frozen backlog, just after a listing has begun: all are released within
    two listings + the longest gap + the time to release them (0.02 s a batch for the transaction itself), and none early"""
    setting(s, SET[s])
    e.off = {h: mono(h) for h in HOSTS}
    e.wait("a full and two names passes", lambda h: len([x for x in e.S[h] if started(h, x) and not x[2]]) >= 2, 3600)
    names = {h: [x for x in e.S[h] if started(h, x) and not x[2]][-2:] for h in HOSTS}
    every = st.mean(v[1][0] - v[0][0] for v in names.values())
    # they fall due 10 s after node1 begins a listing: the other OSDs are wherever they are
    nxt = names["node1"][1][0] + every
    while nxt + 10 - 300 - 15 < time.time():
        nxt += every
    time.sleep(nxt + 10 - 300 - 15 - time.time())
    a = SEQ.get("due", 0)
    SEQ["due"] = a + n
    assert a + n <= MADE["due"]
    t0 = time.time()
    p.bulk("due", a, a + n, ("delete",))
    t1 = time.time()
    c = count("due", [nm(i) for i in range(a, a + n)])
    e.wait("the release", lambda h: e.released(h, t0, 1e12) >= c[HOSTS.index(h)], 3600)
    time.sleep(20)
    e.poll()
    r = {"setting": s, "vault": left(e), "entries": c, "deletes_s": t1 - t0, "osd": {}}
    for i, h in enumerate(HOSTS):
        R = [(u, k) for u, k in e.R[h] if u > t0]
        L = max(y - x for x, y, f, _ in e.S[h] if x > UP[h] - 1 and not f)      # the full pass after the restart is over
        gap = max(60, min(10 * L, 120))
        lim = 2 * L + gap + c[i] / 30 * (s + 0.02)
        r["osd"][h] = {"listing_s": L, "gap_s": gap, "limit_s": lim, "first_after_s": R[0][0] - (t0 + 300), "last_after_s": R[-1][0] - (t0 + 300),
                       "released": sum(k for _, k in R), "within": R[-1][0] - (t0 + 300) <= lim, "not_early": R[0][0] >= t0 + 300, "exact": sum(k for _, k in R) == c[i]}
    r["pass"] = all(v["within"] and v["not_early"] and v["exact"] for v in r["osd"].values())
    RUN.setdefault("bound", []).append(r)
    save()
    ev("bound", setting=s, passed=r["pass"], vault=list(r["vault"].values()), listing=[round(v["listing_s"]) for v in r["osd"].values()],
       last=[round(v["last_after_s"]) for v in r["osd"].values()], limit=[round(v["limit_s"]) for v in r["osd"].values()])


def setup_a(a):
    o.PGS.update({"bk": "128", "due": "64"})
    profile()
    RUN["ids"] = o.fresh("rp", None, pools=[("bench-rbd", "rbd"), ("bk", "rados"), ("due", "rados")], profile=PROF)
    policy(bench_rbd=("5m 5m 0", True), bk=("5m 5m 0", True), due=("5m 5m 0", False))
    for h in HOSTS:
        on(h, "rm -f /root/rp.out")
    o.sampler(True)
    e2.bench("prep", "--workload", "rbd-randwrite-4k", "--image-size", "5G" if a.smoke else "100G")
    time.sleep(45)


def drain(e):
    """release everything as fast as it goes: before each round"""
    time.sleep((time.time() // 600 + 2) * 600 + 60 - time.time())        # the records of the last epoch
    setting(0, 1000000)
    e.off = {h: mono(h) for h in HOSTS}
    t = policy(bench_rbd=("1m 1m 0", False), bk=("1m 1m 0", False))
    # done when a pass after the change has ended without a release for a minute
    time.sleep(60)
    while True:
        e.poll()
        last = max([x[0] for h in HOSTS for x in e.R[h]] + [t + 60])
        if time.time() > last + 75 and all(any(x[0] > last for x in e.P[h]) for h in HOSTS):
            break
        time.sleep(5)
    policy(bench_rbd=("5m 5m 0", True), bk=("5m 5m 0", True))
    time.sleep(45)
    RUN["filled"], RUN["drained"] = [], time.time()
    ev("drained", df=[round(x["utilization"], 1) for x in cj("osd", "df")["nodes"]])


def cmd_a(a):
    secs = 60 if a.smoke else 300
    setup_a(a)
    e = Ev()
    RUN["triples"], RUN["max"], RUN["nopass"] = [], {}, []
    setting(1.0, SET[1.0])
    for w in ("write", "mix"):
        fio(w, 60 if a.smoke else 180)                          # the image's first overwrites
        RUN["max"][w] = [fio(w, 45 if a.smoke else 135) for _ in range(1 if a.smoke else 3)]
    rate = {w: 0.7 * st.median(x["iops"] for x in v) for w, v in RUN["max"].items()}
    RUN["rate"] = rate
    ev("rates", **{w: round(x) for w, x in rate.items()})
    rng = random.Random(20261230)
    rounds = 1 if a.smoke else 5
    order = [rng.sample(sorted(SET), 4) for _ in range(rounds)]
    RUN["order"] = order
    # per OSD, for two workloads each: the run, the seconds around it, and a margin for repeats
    need = {s: int(min(30 / s, 950) * (secs + 60)) for s in SET}
    one = int(sum(need.values()) * 2 * (1.2 if a.smoke else 1.6))
    for k, settings in enumerate(order):
        if not k:
            make("due", 80000, 4096)
        make("bk", one + (300000 if a.smoke else 400000), 32768)        # what repeats don't use is left for the next round
        drain(e)
        fill(one)
        if not k:                                               # the largest vault of all, and the slowest setting
            for _ in range(1 if a.smoke else 2):
                bound(e, 1.0)
        free = rng.randrange(5)                                 # where in the round the runs without passes go
        for j, s in enumerate(settings):
            if j == free:
                nopass(e, rate, secs, k)
            setting(s, SET[s])
            e.off = {h: mono(h) for h in HOSTS}
            time.sleep(30)
            e.wait("the first pass", lambda h: any(started(h, x) for x in e.P[h]))
            for w in ("write", "mix"):
                r = triple(e, w, rate[w], secs, need[s])
                RUN["triples"].append(dict(r, setting=s, round=k, repeat=False))
                save()
                if r["controls_differ"] > 0.10:
                    r = triple(e, w, rate[w], secs, need[s])
                    RUN["triples"].append(dict(r, setting=s, round=k, repeat=True))
                    save()
        if free == 4:
            nopass(e, rate, secs, k)
    select()
    if RUN["result"]["selected"] != 1.0:
        x = max(0, one - min(left(e).values()))
        if x > 0.1 * one:
            make("bk", x, 32768)
            fill(x)
        for _ in range(2):
            bound(e, RUN["result"]["selected"])


def cmd_aa(a):
    """control runs only, on the real setup: how far two of them differ, and why. Nothing here enters the selection."""
    setup_a(a)
    e = Ev()
    RUN["max"], RUN["aa"] = {}, []
    setting(0.03, SET[0.03])
    for w in ("write", "mix"):
        fio(w, 180)
        RUN["max"][w] = [fio(w, 135) for _ in range(3)]
    RUN["rate"] = {w: 0.7 * st.median(x["iops"] for x in v) for w, v in RUN["max"].items()}
    ev("rates", **{w: round(x) for w, x in RUN["rate"].items()})
    n = int(sum(int(min(30 / s, 950) * 360) for s in SET) * 2 * 1.6)
    make("bk", n, 32768)
    drain(e)
    fill(n)
    for w in ("write", "mix"):
        for k in range(6):
            r = fio(w, 300, RUN["rate"][w], log="%s/aa-%s-%d" % (RUN["dir"], w, k))
            RUN["aa"].append(dict(r, workload=w))
            ev("aa", w=w, p50=round(r["p50"], 2), p99=round(r["p99"], 2), p999=round(r["p999"], 1), iops=round(r["iops"]), phase=round(r["begin"] % 600))
            save()
            time.sleep(35)


def select():
    """the selection as amended (notes/dyn/rp-criteria-amendment-1.md), and by the frozen rule on the first three rounds"""
    n = 1 + max(t["round"] for t in RUN["triples"])
    RUN["result"] = judge(n, 1 if n > 3 else 0)
    RUN["result_frozen_rule"] = judge(min(n, 3), 0)
    for k in ("result", "result_frozen_rule"):
        x = RUN[k]
        if k == "result":
            for s, y in x["settings"].items():
                ev("setting_result", setting=s, acceptable=y["acceptable"], ratio={w: round(y[w]["p99_ratio"], 3) for w in ("write", "mix")},
                   total={w: round(y[w].get("p99_total", 0), 2) for w in ("write", "mix")}, controls_total={w: round(y[w].get("p99_total_controls", 0), 2) for w in ("write", "mix")})
        ev("selected" if k == "result" else "frozen_rule", setting=x["selected"], none_acceptable=x["none_acceptable"],
           acceptable=[s for s in x["settings"] if x["settings"][s]["acceptable"]], unresolved=[s for s in x["settings"] if x["settings"][s]["unresolved"]])


def judge(rounds, may_drop):
    """A repeated round replaces the first; if its controls differ too, it is dropped. Unresolved: more than may_drop dropped."""
    res = {}
    for s in sorted(SET):
        x = {}
        for w in ("write", "mix"):
            by = {}
            for t in RUN["triples"]:
                if t["setting"] == s and t["workload"] == w and t["round"] < rounds:
                    by[t["round"]] = t
            dropped = [k for k, t in by.items() if t["controls_differ"] > 0.10]
            v = [t for k, t in by.items() if k not in dropped] if len(dropped) <= may_drop else list(by.values())
            x[w] = {"p99_ratio": st.median(t["p99_ratio"] for t in v), "p99_ratios": [round(t["p99_ratio"], 3) for t in v], "iops_ratio": st.median(t["iops_ratio"] for t in v),
                    "scanning": max(max(t["r"]["scanning"].values()) for t in by.values()), "dropped_rounds": dropped,
                    "released_s": st.median(y for t in v for y in t["r"]["released_s"].values()), "p99": st.median(t["r"]["p99"] for t in v),
                    "p50": st.median(t["r"]["p50"] for t in v), "p99_controls": st.median(t[c]["p99"] for t in v for c in ("c1", "c2")),
                    "p50_controls": st.median(t[c]["p50"] for t in v for c in ("c1", "c2")), "rounds": len(v)}
        x["unresolved"] = any(len(x[w]["dropped_rounds"]) > may_drop for w in ("write", "mix"))
        x["acceptable"] = not x["unresolved"] and all(x[w]["p99_ratio"] <= 1.10 and x[w]["iops_ratio"] >= 0.98 and x[w]["scanning"] < 0.10 for w in ("write", "mix"))
        for w in ("write", "mix"):
            free = {t["round"]: t["p99"] for t in RUN.get("nopass", []) if t["workload"] == w}
            v = [t for t in RUN["triples"] if t["setting"] == s and t["workload"] == w and t["round"] < rounds and t["round"] in free and t["round"] not in x[w]["dropped_rounds"]]
            v = list({t["round"]: t for t in v}.values())       # the repeat replaces the first
            if v:
                x[w]["p99_total"] = st.median(t["r"]["p99"] / free[t["round"]] for t in v)      # against no pass: what the paper quotes
                x[w]["p99_total_controls"] = st.median(st.mean([t["c1"]["p99"], t["c2"]["p99"]]) / free[t["round"]] for t in v)
                x[w]["p99_totals"] = [round(t["r"]["p99"] / free[t["round"]], 3) for t in v]
        res[s] = x
    ok = [s for s in res if res[s]["acceptable"]]
    return {"settings": res, "selected": min(ok) if ok else 1.0, "none_acceptable": not ok, "rounds": rounds, "may_drop": may_drop}


# ------------------------------------------------------------------ B

def _stream(a):
    """delete names at a fixed rate; [(ack time, index)]"""
    import rados
    pool, items, rate, t0 = a
    c = rados.Rados(conffile="/etc/ceph/ceph.conf"); c.connect()
    io, sem, out, bad = c.open_ioctx(pool), threading.Semaphore(128), [], []
    def done(x, i=None):
        (bad if x.get_return_value() < 0 else out).append((time.time(), i))
        sem.release()
    for k, i in enumerate(items):
        d = t0 + k / rate - time.time()
        if d > 0:
            time.sleep(d)
        sem.acquire()
        io.aio_remove(nm(i), oncomplete=lambda x, i=i: done(x, i))
    for _ in range(128):
        sem.acquire()
    io.close(); c.shutdown()
    return out, len(bad)


class Stream:
    """rate: deletes/s in all, for secs seconds, of objects make() has made"""

    def __init__(self, pool, rate, secs, procs=8):
        n = int(rate * secs)
        a = SEQ.get(pool, 0)
        SEQ[pool] = a + n
        assert a + n <= MADE[pool], (pool, a, n, MADE)
        self.pool, self.rate, self.a, self.n = pool, rate, a, n
        t0 = time.time() + 3
        self.q = mp.Pool(procs)
        self.r = self.q.map_async(_stream, [(pool, range(a + k, a + n, procs), rate / procs, t0 + k / rate) for k in range(procs)])
        self.t0, self.t1 = t0, t0 + secs

    def result(self):
        """per OSD: sorted ack times of what it keeps"""
        out, bad = [], 0
        for x, b in self.r.get():
            out += x
            bad += b
        self.q.close()
        if bad:
            raise RuntimeError("%d deletes failed" % bad)
        pid, n, act = holders(self.pool)
        by = [[] for _ in range(4)]
        for t, i in out:
            for h in act[pgmap.pg_of(pid, n, nm(i))][:2]:
                by[h].append(t)
        return [sorted(x) for x in by], (len(out) / max(1e-9, max(t for t, _ in out) - min(t for t, _ in out)))


def slope(xs):
    """least squares: per second"""
    mx, my = st.mean(x for x, _ in xs), st.mean(y for _, y in xs)
    return sum((x - mx) * (y - my) for x, y in xs) / sum((x - mx) ** 2 for x, _ in xs)


FACTORS, WINDOWS = (0.6, 0.8, 0.9, 1.0, 1.1), 8


def level(e, pool, per_osd, window, windows=WINDOWS):
    """a stream of per_osd entries/s on every OSD. Two verdicts. `frozen`: RP_CRITERIA.md, what is due grows by less than 1 % of
    the destruction rate, fitted over the last two windows. `bounded`: less than 5 %, over the last half of the windows. A pass
    lasts up to 5.5 min, so what is due is a saw-tooth, and 10 min of it look like growth at any rate (sim_backlog.py); with
    eight windows the second rule tells 100 % from 110 % of what can be released, the first doesn't."""
    s = Stream(pool, per_osd * 2, window * windows)
    time.sleep(max(0, s.t1 + 5 - time.time()))
    acks, got = s.result()
    e.poll()
    x = {"per_osd": per_osd, "window": window, "got_deletes_s": got, "osd": {}}
    for i, h in enumerate(HOSTS):
        rel = [t for t, n in e.R[h] for _ in range(n) if t >= LEVEL0[0]]
        pts = []
        half = max(2, windows // 2) * window
        t = s.t1 - half
        while t <= s.t1:
            ACK[i] = ACK.get(i, [])
            due = bisect.bisect_right(ACK[i], t - window) + bisect.bisect_right(acks[i], t - window)
            pts.append((t, due - bisect.bisect_right(rel, t)))
            t += 5
        rate = len(acks[i]) / (s.t1 - s.t0)
        x["osd"][h] = {"destroyed_s": rate, "slope": slope(pts), "due_first": pts[0][1], "due_last": pts[-1][1], "due_max": max(y for _, y in pts),
                       "released_s": e.released(h, s.t1 - half, s.t1) / half, "scanning": e.scanning(h, s.t1 - half, s.t1), "elapsed": e.elapsed(h, s.t1 - half, s.t1),
                       "slope_frozen": slope([q for q in pts if q[0] >= s.t1 - 2 * window]), "due": pts}
        x["osd"][h]["bounded"] = slope(pts) < 0.05 * rate
        x["osd"][h]["frozen_rule"] = x["osd"][h]["slope_frozen"] < 0.01 * rate
    for i in range(4):
        ACK[i] = sorted(ACK[i] + acks[i])
    x["bounded"] = all(v["bounded"] for v in x["osd"].values())
    x["frozen_rule"] = all(v["frozen_rule"] for v in x["osd"].values())
    ev("level", per_osd=round(per_osd, 1), bounded=x["bounded"], frozen_rule=x["frozen_rule"], slope_frozen=[round(v["slope_frozen"], 2) for v in x["osd"].values()], slope=[round(v["slope"], 2) for v in x["osd"].values()], due=[v["due_last"] for v in x["osd"].values()],
       released=[round(v["released_s"], 1) for v in x["osd"].values()], scanning=[round(v["scanning"], 3) for v in x["osd"].values()])
    return x


ACK, LEVEL0 = {}, [0]
def empty(e, window):
    """nothing of the streams is left: a pass after the last window has released nothing"""
    time.sleep(window)
    while True:
        e.poll()
        now = time.time()
        if all(sum(n for t, n in e.R[h] if t >= LEVEL0[0]) >= len(ACK.get(i, [])) for i, h in enumerate(HOSTS)):
            break
        if now > LEVEL0[0] + 6 * 3600:
            raise RuntimeError("the backlog does not empty")
        time.sleep(5)
    ACK.clear()
    LEVEL0[0] = time.time()


def cmd_b(a):
    A = json.load(open(a.a + "/run.json"))["result"]
    o.PGS.update({"st5": "64", "st20": "64"})
    profile()
    RUN["ids"] = o.fresh("rp", None, pools=[("bench-rbd", "rbd"), ("st5", "rados"), ("st20", "rados")], profile=PROF)
    POL.clear()
    policy(st5=("5m 5m 0", False), st20=("20m 20m 0", False))
    for h in HOSTS:
        on(h, "rm -f /root/rp.out")
    o.sampler(True)
    e = Ev()
    RUN["levels"], RUN["bounded"] = [], {}
    W = 60 if a.smoke else 300
    if a.smoke:
        policy(st5=("1m 1m 0", False))
    best = {}
    for s in [0.1] if a.smoke else [float(x) for x in a.settings.split(",")]:
        R = st.mean(A["settings"][str(s)][w]["released_s"] for w in ("write", "mix"))
        make("st5", int(R * 2 * WINDOWS * W * sum(FACTORS)) + 100, 4096)
        setting(s, SET[s])
        e.off = {h: mono(h) for h in HOSTS}
        time.sleep(60)
        LEVEL0[0] = time.time()
        for f in FACTORS:
            x = dict(level(e, "st5", R * f, W), setting=s, share_of_a=f)
            RUN["levels"].append(x)
            save()
            if not x["bounded"]:
                break
            best[s] = min(v["destroyed_s"] for v in x["osd"].values())
        RUN["bounded"][str(s)] = best.get(s)
        empty(e, W)
        ev("bounded", setting=s, per_osd=best.get(s))
    sel = A["selected"]
    if a.after:
        best.update({float(k): v for k, v in json.load(open(a.after + "/run.json"))["bounded"].items() if v})
    if not a.smoke and best.get(sel) and not a.no20:
        make("st20", int(best[sel] * 2 * 1200 * 5) + 100, 4096)
        setting(sel, SET[sel])
        e.off = {h: mono(h) for h in HOSTS}
        LEVEL0[0] = time.time()
        RUN["with_20min"] = level(e, "st20", best[sel], 1200, 5)
        save()


# ------------------------------------------------------------------ the scanning share

def cmd_share(a):
    """records: 100 per object, one more every epoch of 60 s, and the oldest falls due in every epoch"""
    ent = 20000 if a.smoke else 1000000
    depth = 5 if a.smoke else 100
    objs = max(1, int(ent * 0.52 * 2 / depth))             # two holders on four OSDs
    o.PGS.update({"stand": "64", "rec": "64", "st20": "64"})
    profile(names=not a.off, epoch=60)
    RUN["ids"] = o.fresh("rp", None, pools=[("bench-rbd", "rbd"), ("stand", "rados"), ("rec", "rados"), ("st20", "rados")], profile=PROF)
    s = a.setting
    hold = (depth + 5) * 60
    W = 120 if a.smoke else 1200
    POL.clear()
    policy(stand=("24h 24h 0", False), rec=("%ds %ds 0" % (hold, hold), False), st20=("%ds %ds 0" % (W, W), False))
    for h in HOSTS:
        on(h, "rm -f /root/rp.out")
    n = int(ent * 0.5 * 2)
    make("stand", n, 4096)
    make("rec", objs, 16384)
    make("st20", int(a.rate * 2 * (3 * W + 60)) + 100, 4096)
    setting(s, SET[s])
    o.sampler(True)
    e = Ev()
    p.bulk("stand", 0, n, ("delete",))
    RUN["per_osd"] = {"stand": count("stand", [nm(i) for i in range(n)]), "rec_objects": count("rec", [nm(i) for i in range(objs)]), "records_per_object": depth}
    save()
    stop, errs, made = threading.Event(), [], []
    def records():
        try:
            while not stop.is_set():
                time.sleep(61 - time.time() % 60)
                p.bulk("rec", 0, objs, ("blocks", 1), procs=4, q=16)
                made.append(time.time())
        except Exception as x:
            errs.append(repr(x))
    th = threading.Thread(target=records)
    th.start()
    build = time.time()
    # the stream starts so that two windows have passed when the records begin to fall due
    time.sleep(max(0, build + hold + 120 - 2 * W - time.time()))
    x = Stream("st20", a.rate * 2, 2 * W + W + 60)
    ev("stream", per_osd=a.rate)
    time.sleep(max(0, x.t0 + 2 * W - time.time()))
    m0 = time.time()
    time.sleep(W)
    m1 = time.time()
    # a scan is known only when it ends: one that runs at m1 counts too
    e.wait("the scans that ran at the end", lambda h: any(x[1] > m1 for x in e.S[h]), 1800)
    stop.set()
    th.join()
    acks, got = x.result()
    if errs:
        raise RuntimeError(errs)
    r = {"from": m0, "to": m1, "records_epochs": len(made), "stream_deletes_s": got, "osd": {}}
    for i, h in enumerate(HOSTS):
        pas = [q for q in e.P[h] if m0 <= q[1] < m1]
        # the stream's own backlog cannot be told from the records' releases: both together
        # the end of its epoch, then the window
        rec_due = lambda t: sum(1 for q in made if (q // 60 + 1) * 60 + hold <= t) * RUN["per_osd"]["rec_objects"][i]
        rel = lambda t: sum(k for u, k in e.R[h] if u < t)
        pts = [(t, bisect.bisect_right(acks[i], t - W) + rec_due(t) - rel(t)) for t in [m0 + k * (m1 - m0) / 40 for k in range(41)]]
        r["osd"][h] = {"scanning": e.scanning(h, m0, m1), "elapsed": e.elapsed(h, m0, m1), "passes": len(pas), "full": sum(q[2] for q in pas), "scan_s": [round(q[3], 2) for q in pas],
                       "released_s": e.released(h, m0, m1) / (m1 - m0), "due": [y for _, y in pts], "due_slope": slope(pts), "destroyed_s": len(acks[i]) / (x.t1 - x.t0)}
    RUN["share"] = r
    r["max"] = max(v["scanning"] for v in r["osd"].values())
    ev("share", names=not a.off, max=round(r["max"], 4), elapsed=[round(v["elapsed"], 3) for v in r["osd"].values()], all=[round(v["scanning"], 4) for v in r["osd"].values()], released=[round(v["released_s"]) for v in r["osd"].values()],
       slope=[round(v["due_slope"], 2) for v in r["osd"].values()], scans=r["osd"]["node1"]["scan_s"])
    save()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["a", "aa", "b", "share"])
    ap.add_argument("--out", required=True)
    ap.add_argument("--a")
    ap.add_argument("--settings", default="1.0,0.3,0.1,0.03")
    ap.add_argument("--setting", type=float, default=0.1)
    ap.add_argument("--rate", type=float, default=100)
    ap.add_argument("--off", action="store_true")
    ap.add_argument("--no20", action="store_true", help="b: without the level with 20-min windows")
    ap.add_argument("--after", help="b: an earlier run of b, for the selected setting's rate")
    ap.add_argument("--smoke", action="store_true")
    a = ap.parse_args()
    d = os.path.abspath(a.out)
    os.makedirs(d)
    RUN.update(dir=d, experiment="P5-sweep-" + a.cmd, args=vars(a), started=time.time())
    {"a": cmd_a, "aa": cmd_aa, "b": cmd_b, "share": cmd_share}[a.cmd](a)
    o.sampler(False)
    for h in HOSTS:
        open("%s/trace-%s.txt" % (d, h), "w").write(on(h, "cat /root/rp.out").stdout)
    tracer(False)
    RUN["cluster_warnings"] = [l for l in sh([CEPH, "log", "last", "10000", "warn", "cluster"], check=False, quiet=True).stdout.splitlines() if "replicavault" in l][-200:]
    RUN["final_fsck"] = e2.fsck_all()
    RUN["ended"] = time.time()
    save()
    ev("SWEEPDONE", cmd=a.cmd, clean=RUN["final_fsck"]["all_clean"], minutes=round((RUN["ended"] - RUN["started"]) / 60))


if __name__ == "__main__":
    main()
