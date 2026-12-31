#!/usr/bin/env python3
"""rp01..rp06 (RP_CRITERIA.md) on the vstart cluster, epochs of 60 s.

  py rp.py mode on|off               install the build of /data/ceph with the option set, restart every OSD
  py rp.py run DIR [rp01 ...]        results in DIR/<scenario>/
Evidence: offline scans of every OSD (rcexpiry.py), and uprobes in the OSDs for what a pass reads and when it
releases; never log lines. Pools without a section keep 3650 d, so nothing of earlier runs falls due."""
import random, threading
import rados as _rados
from dynlib import *

BIN = B + "/bin/ceph-osd"
HOUR = 3600


def names_on():
    v = {ceph("tell", "osd.%d" % o, "config", "get", "rv_reclaim_names_first", "-f", "json").strip() for o in osds()}
    assert len(v) == 1, v
    return "true" in v.pop()


def mode(on):
    t = re.sub(r"\n *rv_reclaim_names_first = .*", "", open(CONF).read())
    t = re.sub(r"(\n *)(rv_policy_check_interval = \d+)", r"\1\2\1rv_reclaim_names_first = %s" % ("true" if on else "false"), t)
    t = re.sub(r"rv_epoch_seconds = \d+", "rv_epoch_seconds = 60", t)
    open(CONF + ".new", "w").write(t)
    os.rename(CONF + ".new", CONF)
    print(run([HERE + "/use-build.sh", "dyn"]).stderr[-300:])
    assert names_on() == on
    print("option", on)


# ------------------------------------------------------------------ uprobes

SYM = {}
def sym(pat):
    if not SYM:
        for l in run(["nm", os.path.realpath(BIN)]).stdout.splitlines():
            f = l.split()
            if len(f) == 3 and f[1] in "TtWw":
                SYM[f[2]] = 1
    m = [s for s in SYM if re.match(pat + "$", s)]
    assert len(m) == 1, (pat, m)
    return "uprobe:%s:%s" % (BIN, m[0])


class Trace:
    """one line per pass: P pid begin end full(0/1) scan_ns getattrs stats; per release txc: R pid end objects"""

    def __init__(self, d):
        R = r"_ZN12replicavault9Reclaimer"
        p, s, n, r = (sym(R + x) for x in (r"4passE.*", r"4scanE.*", r"10scan_namesE.*", r"7releaseE.*"))
        g = sym(r"_ZN9BlueStore8getattrsERN5boost.*")
        st = sym(r"_ZN9BlueStore4statERN5boost.*")
        ret = lambda x: x.replace("uprobe:", "uretprobe:", 1)
        t = """
%s { @b[pid] = nsecs; @g[pid] = (uint64)0; @s[pid] = (uint64)0; @f[pid] = (uint64)0; @c[pid] = (uint64)0; }
%s /@b[pid]/ { @sb[pid] = nsecs; @f[pid] = (uint64)1; }
%s /@b[pid]/ { @sb[pid] = nsecs; }
%s, %s /@sb[pid]/ { @c[pid] = nsecs - @sb[pid]; }
%s /comm == "rv_reclaim"/ { @g[pid] = @g[pid] + 1; }
%s /comm == "rv_reclaim"/ { @s[pid] = @s[pid] + 1; }
%s { @n[pid] = (*(uint64 *)(arg1 + 8) - *(uint64 *)arg1) / 8; }
%s { printf("R %%d %%llu %%llu\\n", pid, nsecs, @n[pid]); }
%s /@b[pid]/ { printf("P %%d %%llu %%llu %%llu %%llu %%llu %%llu\\n", pid, @b[pid], nsecs, @f[pid], @c[pid], @g[pid], @s[pid]); delete(@b[pid]); }
BEGIN { printf("ready\\n"); }
""" % (p, s, n, ret(s), ret(n), g, st, r, ret(r), ret(p))
        self.f = d + "/trace.txt"
        open(d + "/trace.bt", "w").write(t)
        # nsecs is the monotonic clock's
        self.off = time.time() - time.clock_gettime(time.CLOCK_MONOTONIC)
        json.dump({"mono_to_wall": self.off}, open(d + "/trace.json", "w"))
        self.p = subprocess.Popen(["sudo", "-n", "bpftrace", "-B", "line", d + "/trace.bt"], stdout=open(self.f, "w"),
                                  stderr=open(d + "/trace.err", "w"))
        for _ in range(120):
            if "ready" in open(self.f).read():
                return
            time.sleep(1)
        raise RuntimeError("tracer: " + open(d + "/trace.err").read()[-400:])

    def passes(self):
        k = ("begin", "end", "full", "scan_s", "getattrs", "stats")
        out = []
        for l in open(self.f):
            f = l.split()
            if len(f) == 8 and f[0] == "P":
                x = dict(zip(k, map(int, f[2:])), pid=int(f[1]))
                x["begin"], x["end"] = x["begin"] / NS + self.off, x["end"] / NS + self.off
                x["scan_s"] /= NS
                out.append(x)
        return out

    def releases(self):
        return [(int(f[1]), int(f[2]) / NS + self.off, int(f[3])) for f in map(str.split, open(self.f)) if len(f) == 4 and f[0] == "R"]

    def stop(self):
        run(["sudo", "-n", "pkill", "-INT", "-f", "bpftrace -B line " + os.path.dirname(self.f)], check=False)
        self.p.wait(60)


def pids():
    return {int(ceph("tell", "osd.%d" % o, "status", "-f", "json") and run(["pgrep", "-f", "ceph-osd -i %d " % o]).stdout.split()[0]): o for o in osds()}


# ------------------------------------------------------------------ the client

class Client:
    def __init__(self):
        self.c = _rados.Rados(conffile=CONF)
        self.c.connect()
        self.io = {}

    def ctx(self, pool):
        if pool not in self.io:
            self.io[pool] = self.c.open_ioctx(pool)
        return self.io[pool]

    def many(self, pool, op, names, q=64):
        io, sem, bad = self.ctx(pool), threading.Semaphore(q), []
        big, small = os.urandom(16384), os.urandom(4096)
        def done(x):
            if x.get_return_value() < 0:
                bad.append(x.get_return_value())
            sem.release()
        for n in names:
            sem.acquire()
            if op == "full":
                io.aio_write_full(n, big, oncomplete=done)
            elif op == "over":
                io.aio_write(n, small, 0, oncomplete=done)
            else:
                io.aio_remove(n, oncomplete=done)
        for _ in range(q):
            sem.acquire()
        if bad:
            raise RuntimeError("%s %s: %d failed" % (pool, op, len(bad)))


def probe3(tag, d, part, fsck=False):
    """dynlib.probe() for several OSDs at once; the same files"""
    work = run(["mktemp", "-d", "/data/dyn/probe.XXXX"]).stdout.strip()
    cot = B + "/bin/ceph-objectstore-tool"
    ceph("osd", "set", "noout")
    recs = {}
    try:
        for o in part:
            recs[o] = {"osd": o, "tag": tag, "dump": early.clock(o), "stop_begin": time.time()}
            lib("kill_osd %d TERM" % o)
            recs[o]["stopped"] = time.time()

        def scan(o):
            out, path, rec = "%s/probe-%s-%d" % (d, tag, o), "%s/dev/osd%d" % (B, o), recs[o]
            with open(out + ".jsonl", "w") as f:
                r = subprocess.run(["python3", SCR + "/vault-scan.py", cot, path, str(o), "%s/m%d" % (work, o), "--retired",
                                    "--rv-clock", "--rv-dyn", "--list-only"], stdout=f, stderr=subprocess.PIPE, text=True)
            rec["scan_rc"], rec["scan_err"] = r.returncode, r.stderr[-400:]
            if fsck:
                r = run([B + "/bin/ceph-bluestore-tool", "fsck", "--path", path] + (["--deep", "true"] if fsck == "deep" else []), check=False)
                rec["fsck_rc"], rec["fsck"] = r.returncode, r.stdout[-300:] + r.stderr[-300:]
        ts = [threading.Thread(target=scan, args=(o,)) for o in part]
        [t.start() for t in ts]
        [t.join() for t in ts]
    finally:
        for o in part:
            if "stopped" in recs.get(o, {}):
                lib("restart_osd %d" % o)
                recs[o]["started"] = time.time()
        ceph("osd", "unset", "noout")
    wait_clean()
    for o, rec in recs.items():
        rec["clean"], rec["dump_after"] = True, early.clock(o)
        rec["obs_lo"] = rec["dump"]["vt_ns"]
        rec["obs_hi"] = rec["obs_lo"] + int(max(0, rec["stopped"] - rec["dump"]["wall1"]) * NS)
        early.save(rec, "%s/probe-%s-%d.json" % (d, tag, o))
        if rec.get("scan_rc") != 0:
            raise RuntimeError("scan osd.%d: %s" % (o, rec.get("scan_err")))
    log("probe %s osds %s: down %.0f s" % (tag, part, max(r["started"] - r["stop_begin"] for r in recs.values())))
    lib("rv_rm_work %s" % work, check=False)


class S:
    """one scenario"""

    def __init__(self, base, name):
        self.name, self.d = name, os.path.join(base, name)
        os.makedirs(self.d)
        self.t0, self.tags, self.pol, self.sec, self.ids = time.time(), [], {}, {}, {}
        self.drained_under = {}        # scan -> the policy that releases before it are judged by, if not the scan's own
        self.on = names_on()
        self.res = {"scenario": name, "option": self.on, **require("dyn"), "checks": {}, "events": []}
        self.c = Client()
        self.n = 0

    def ev(self, what, **kw):
        self.res["events"].append([time.time(), what, kw])
        log(self.name, what, kw or "")

    def pool(self, p, windows, pgs=32, **kw):
        n = "%s-%s-%d" % (self.name, p, self.t0)
        self.ids[p] = create_pool(n, pgs)
        self.sec[p] = dict(windows=windows, **kw)
        return n

    def nm(self, p):
        return "%s-%s-%d" % (self.name, p, self.t0)

    def policy(self, text=None):
        """install this scenario's policy; returns when the file changed"""
        self.n += 1
        path = "%s/policy-%d.conf" % (self.d, self.n)
        t = "[global]\nversion = 1\n[default]\nwindows = 3650d 3650d 0\n"
        for p, kv in self.sec.items():
            t += "[pool %d]\n" % self.ids[p] + "".join("%s = %s\n" % x for x in kv.items())
        open(path, "w").write(t if text is None else text)
        install_policy(path)
        now = time.time()
        if text is None:
            self.cur = path
        self.ev("policy", n=self.n)
        return now

    def names(self, k, n):
        return ["%s%06d" % (k, i) for i in range(n)]

    def fill(self, p, dels, overs):
        self.c.many(self.nm(p), "full", self.names("d", dels) + self.names("o", overs))

    def destroy(self, p, dels, overs):
        self.c.many(self.nm(p), "del", self.names("d", dels))
        self.c.many(self.nm(p), "over", self.names("o", overs))
        self.ev("destroyed", pool=p, deletes=dels, overwrites=overs)

    def epoch(self):
        """to the start of a new epoch: overwrites make a record of what is older"""
        time.sleep(62 - time.time() % 60)

    def probe(self, tag, busy=False, **kw):
        """busy: a client is at work, one OSD at a time; else three at a time"""
        self.ev("probe", tag=tag)
        self.tags.append(tag)
        self.pol[tag] = self.cur
        if busy:
            return probe(tag, self.d, **kw)
        for part in (osds()[0::2], osds()[1::2]):
            probe3(tag, self.d, part, **kw)

    def items(self, tag, p=None):
        """per OSD: what is in the vault of pool p (all of this scenario's pools)"""
        ids = {self.ids[p]} if p else set(self.ids.values())
        out = {}
        for o in osds():
            sc = lines(self.d, tag, o)
            out[o] = [i for i in items(sc) if i["pool"] in ids] + \
                     [x for x in sc if x.get("kind") == "retired_object" and int(x["pgid"].split(".")[0]) in ids]
        return out

    def left(self, tag, p=None):
        return sum(map(len, self.items(tag, p).values()))

    def check(self, **kw):
        for k, v in kw.items():
            self.res["checks"][k] = bool(v)
            log("  %s: %s" % (k, "ok" if v else "FAIL"))

    def judge(self, bound=600):
        early_n = late_n = 0
        rel = 0
        for a, b in zip([None] + self.tags, self.tags):
            for o in osds():
                r = rcexpiry(self.pol[b], a and "%s/probe-%s-%d.jsonl" % (self.d, a, o), "%s/probe-%s-%d.jsonl" % (self.d, b, o),
                             self.d, "%s-%d" % (b, o), bound=bound)
                if b in self.drained_under:
                    # frozen again since: rcexpiry would call every release of the drain early
                    x = rcexpiry(self.drained_under[b], "%s/probe-%s-%d.jsonl" % (self.d, a, o), "%s/probe-%s-%d.jsonl" % (self.d, b, o),
                                 self.d, "%s-%d-drain" % (b, o), bound=bound)
                    r.update(early=x["early"], early_sample=x["early_sample"], early_judged_under=os.path.basename(self.drained_under[b]))
                if r["late"] and a and self.pol[a] == self.pol[b]:
                    # rcexpiry sees only the second scan: an item that an older one held until shortly before it, the
                    # older one released since, looks due since its own window
                    n, worst = late_over_both(self.pol[b], "%s/probe-%s-%d.jsonl" % (self.d, a, o), "%s/probe-%s-%d.jsonl" % (self.d, b, o), bound)
                    self.res.setdefault("late_second_scan_only", []).append([b, o, r["late_all"], r["late_sample"], {"over_both": n, "longest_overdue_s": worst}])
                    r.update(late=n, longest_overdue_s=worst)
                early_n += r["early"]
                late_n += r["late"]
                rel += sum(r["released"].values())
                if r["early"] or r["late"]:
                    self.res.setdefault("bad", []).append([b, o, r])
        self.res.update(early=early_n, late=late_n, released=rel)
        self.check(nothing_early=early_n == 0, released_in_bound=late_n == 0, something_released=rel > 0)

    def finish(self):
        fs = [json.load(open("%s/probe-%s-%d.json" % (self.d, self.tags[-1], o))).get("fsck_rc") for o in osds()]
        self.res["fsck_rc"] = fs
        self.check(fsck_clean=all(x == 0 for x in fs))
        self.res["pass"] = all(self.res["checks"].values())
        self.res["minutes"] = (time.time() - self.t0) / 60
        self.res["cluster_log"] = cluster_log(self.t0)[:100]
        early.save(self.res, self.d + "/result.json")
        log(self.name, "PASS" if self.res["pass"] else "FAIL", "%.0f min" % self.res["minutes"])
        return self.res["pass"]


def late_over_both(policy, before, after, bound):
    """items of `after` past due by more than the bound, and the longest overdue (s), with rcexpiry.py's rules, but the
    chain rule over what is in either scan"""
    sys.path.insert(0, os.path.dirname(HERE))
    import rcexpiry as R
    pol = R.parse_policy(open(policy).read())
    (_, old), (clock, new) = R.load(before), R.load(after)
    h, legacy = clock["h"], clock.get("legacy_vt", 0)
    alone, both = R.build(new, pol, legacy), R.build({**old, **new}, pol, legacy)
    over = [h - max(alone[k]["due"], both[k]["due"]) for k in new if k in both and both[k]["due"] != R.NEVER]
    return sum(x >= bound * NS for x in over), round(max(over, default=0) / NS, 1)


def due_range(s, tag, window):
    """per OSD, the vault times (s) at which the first and the last item of a scan fall due"""
    r = {}
    for o, its in s.items(tag).items():
        vt = [i["vt"] / NS for i in its if i.get("vt")]
        r[o] = (min(vt) + window, max(vt) + window)
    return r


def split_passes(t, pid2osd):
    by = {}
    for x in t.passes():
        by.setdefault(pid2osd.get(x["pid"]), []).append(x)
    return by


def rp01(base):
    """nothing due: passes on schedule read no attributes; then all goes within the bound"""
    s = S(base, "rp01")
    N = 11000
    s.pool("a", "30m 30m 0", 64)
    s.policy()
    s.fill("a", N, N)
    s.epoch()
    s0 = stamp(s.d + "/b0-s0.json")
    s.destroy("a", N, N)
    stamp(s.d + "/b0-s1.json")
    s.probe("s0")
    s.res["entries"] = {o: len(x) for o, x in s.items("s0").items()}
    s.check(entries_5000=min(s.res["entries"].values()) >= 5000)
    due = due_range(s, "s0", 1800)
    t = Trace(s.d)
    p2o = pids()
    off = offsets()
    first = {o: due[o][0] - off[o] for o in due}      # wall time
    log("first due in", {o: round(x - time.time()) for o, x in first.items()})
    wait_vt({o: due[o][1] + 600 for o in due}, "the last to fall due, and the bound")
    s.probe("s1", fsck="deep")
    t.stop()
    s.judge()
    s.check(all_gone=s.left("s1") == 0)
    s.res["passes"] = {}
    for o, ps in split_passes(t, p2o).items():
        if o is None:
            continue
        quiet = [x for x in ps if x["end"] < first[o] - 5]
        gaps = [b["begin"] - a["end"] for a, b in zip(quiet, quiet[1:])]
        s.res["passes"][o] = {"quiet": len(quiet), "full": sum(x["full"] for x in quiet), "max_gap_s": max(gaps, default=0),
                              "min_gap_s": min(gaps, default=0), "getattrs": [x["getattrs"] for x in quiet],
                              "scan_s": [round(x["scan_s"], 4) for x in quiet],
                              "after_due": [[round(x["begin"] - first[o]), x["full"], x["getattrs"], round(x["scan_s"], 3)] for x in ps if x not in quiet]}
    pp = s.res["passes"].values()
    s.check(passes_on_schedule=len(pp) == len(osds()) and all(x["quiet"] >= 5 and x["max_gap_s"] < 125 for x in pp))
    if s.on:
        s.check(names_passes_read_nothing=all(sum(1 for g in x["getattrs"] if g) == 0 for x in pp), no_full_pass_in_between=all(x["full"] == 0 for x in pp))
    for k, kind in (("d", "delete"), ("o", "record")):
        json.dump(s.names(k, N), open(s.d + "/b0-names-%s.json" % k, "w"))
        early.cmd_expect(argparse.Namespace(pool=s.nm("a"), kind=kind, names=s.d + "/b0-names-%s.json" % k, nspace="", s0=s.d + "/b0-s0.json",
                                            s1=s.d + "/b0-s1.json", policy=s.cur, retain_policy="both", holders=None, out=s.d + "/b0-expect-%s.json" % k))
        e = judge_early(s.d + "/b0-expect-%s.json" % k, s.d, s.d + "/b0-early-%s.json" % k)
        s.res["rv_early_" + kind] = {x: e[x] for x in ("counts", "early", "never_seen")}
        s.check(**{"rv_early_" + kind: e["early"] == 0})
    return s.finish()


def rp02(base):
    """deletes and overwrites all the time, on three pools"""
    s = S(base, "rp02")
    for p, w in (("a", "10m 10m 0"), ("b", "30m 10m 0"), ("c", "30m 30m 0")):
        s.pool(p, w)
    s.policy()
    M = 600
    for p in "abc":
        s.c.many(s.nm(p), "full", s.names("x", M))
    s.epoch()
    stop, n, errs = threading.Event(), {"over": 0, "del": 0}, []

    def client():
        """per second and pool: 5 overwrites and 5 deletes, each rewritten 30 s later"""
        c, rnd, back = Client(), random.Random(1), []
        t = time.time()
        try:
            while not stop.is_set():
                for p in "abc":
                    gone = {x for _, q, x in back if q == p}
                    pick = rnd.sample([x for x in s.names("x", M) if x not in gone], 10)
                    c.many(s.nm(p), "over", pick[:5])
                    c.many(s.nm(p), "del", pick[5:])
                    n["over"] += 5
                    n["del"] += 5
                    back += [(time.time() + 30, p, x) for x in pick[5:]]
                while back and back[0][0] < time.time():
                    _, p, x = back.pop(0)
                    c.many(s.nm(p), "full", [x])
                t += 1
                time.sleep(max(0, t - time.time()))
        except Exception as e:
            errs.append(repr(e))
    t = Trace(s.d)
    p2o = pids()
    begin = time.time()
    th = threading.Thread(target=client)
    th.start()
    for tag, at in (("s1", 24), ("s2", 46)):
        time.sleep(max(0, begin + at * 60 - time.time()))
        s.probe(tag, busy=True)
        p2o.update(pids())
    time.sleep(max(0, begin + 3600 - time.time()))
    stop.set()
    th.join()
    s.res["ops"], s.res["client_errors"] = n, errs
    s.ev("stopped", **n)
    s.probe("s3")
    p2o.update(pids())
    vt = {o: x["vt_ns"] / NS for o, x in clocks().items()}
    wait_vt({o: v + 1800 + 120 + 600 for o, v in vt.items()}, "everything to be due, and the bound")
    s.probe("s4", fsck="deep")
    t.stop()
    s.judge()
    s.check(client_ok=not errs, all_gone=s.left("s4") == 0)
    s.res["passes"] = {o: {"n": len(ps), "full": sum(x["full"] for x in ps), "getattrs": sum(x["getattrs"] for x in ps),
                           "scan_s": round(sum(x["scan_s"] for x in ps), 2), "min_gap_s": min((b["begin"] - a["end"] for a, b in zip(ps, ps[1:])), default=0)}
                       for o, ps in split_passes(t, p2o).items() if o is not None}
    return s.finish()


def rp03(base):
    """root shortens a window, unfreezes, adds a section; and freezes during a drain"""
    s = S(base, "rp03")
    N = 1500
    s.pool("a", "3h 3h 0")
    s.pool("b", "5m 5m 0", freeze="true")
    s.pool("c", "3650d 3650d 0")
    s.pool("d", "5m 5m 0", 64, freeze="true")
    c_sec = s.sec.pop("c")
    s.policy()
    for p in "abc":
        s.fill(p, N, N)
    s.fill("d", 20000, 0)
    s.epoch()
    for p in "abc":
        s.destroy(p, N, N)
    s.destroy("d", 20000, 0)
    time.sleep(480)
    s.probe("s0")
    before = {p: s.left("s0", p) for p in "abcd"}
    s.res["entries"] = before
    t = Trace(s.d)
    p2o = pids()
    time.sleep(120)
    changed = {}
    s.sec["a"]["windows"] = "5m 5m 0"
    changed["a"] = s.policy()
    time.sleep(150)
    s.sec["b"].pop("freeze")
    changed["b"] = s.policy()
    time.sleep(150)
    s.sec["c"] = dict(windows="5m 5m 0")
    changed["c"] = s.policy()
    time.sleep(605)
    # the first OSD is stopped 10 min after the last change
    s.probe("s1")
    p2o.update(pids())
    s.check(**{"gone_" + p: s.left("s1", p) == 0 for p in "abc"}, frozen_kept=s.left("s1", "d") == before["d"])
    # the drain
    time.sleep(90)
    s.sec["d"].pop("freeze")
    u = s.policy()
    s.drained_under["s2"] = s.cur
    while not any(x[1] > u for x in t.releases()):
        time.sleep(1)
    time.sleep(60)
    s.sec["d"]["freeze"] = "true"
    f = s.policy()
    time.sleep(420)
    last = {}
    for pid, at, n in t.releases():
        if at > f:
            last[p2o.get(pid)] = max(last.get(p2o.get(pid), 0), at - f)
    s.res["freeze"] = {"unfrozen": u, "frozen": f, "last_release_after_s": last,
                       "released_before": sum(n for _, at, n in t.releases() if u < at <= f), "released_after": sum(n for _, at, n in t.releases() if at > f)}
    log("freeze", s.res["freeze"])
    s.probe("s2")
    left = s.left("s2", "d")
    s.res["freeze"]["left"] = left
    s.check(drain_was_cut=0 < left < before["d"] or not s.on)
    if s.on:
        # rv_policy_check_interval 30 s, one batch: sleep 1 s and its commit
        s.check(freeze_in_time=max(last.values(), default=0) <= 30 + 1 + 2)
    s.sec["d"].pop("freeze")
    s.policy()
    time.sleep(630)
    s.probe("s3", fsck="deep")
    t.stop()
    # rcexpiry knows one policy per scan: that in force then. The late check of s0..s2 needs the change times and is
    # made above, pool by pool; at s3 everything has been due for longer than the bound.
    s.judge()
    first = min(changed.values())
    s.res["released_before_first_change"] = sum(n for _, at, n in t.releases() if at < first)
    s.check(all_gone=s.left("s3") == 0, none_before_first_change=s.res["released_before_first_change"] == 0)
    s.sec["c"] = s.sec.get("c", c_sec)
    return s.finish()


def rp04(base):
    """SIGKILL between passes, five times; entries fall due while the OSD is down"""
    s = S(base, "rp04")
    s.pool("a", "10m 10m 0")
    s.pool("b", "10m 5m 0")
    s.policy()
    K = 24
    for p in "ab":
        for k in range(K):
            s.c.many(s.nm(p), "full", ["%s%02d-%04d" % (x, k, i) for x in "do" for i in range(120)])
    s.epoch()
    t = Trace(s.d)
    p2o = pids()
    stop, errs = threading.Event(), []

    def client():
        c = Client()
        t1 = time.time()
        try:
            for k in range(K):        # a burst every 2 min
                for p in "ab":
                    c.many(s.nm(p), "del", ["d%02d-%04d" % (k, i) for i in range(120)])
                    c.many(s.nm(p), "over", ["o%02d-%04d" % (k, i) for i in range(120)])
                time.sleep(max(0, t1 + (k + 1) * 120 - time.time()))
        except Exception as e:
            errs.append(repr(e))
    th = threading.Thread(target=client)
    th.start()
    time.sleep(540)
    s.probe("s0", busy=True)
    p2o.update(pids())
    kills = []
    ceph("osd", "set", "noout")
    try:
        for i in range(5):
            o = i % len(osds())
            pid = {v: k for k, v in pids().items()}[o]
            # between passes: the last thing seen of this OSD is the end of a pass, at least 5 s ago
            while True:
                x = [l.split() for l in open(t.f) if l.split()[1:2] == [str(pid)]]
                if x and x[-1][0] == "P" and time.time() - (int(x[-1][3]) / NS + t.off) > 5:
                    break
                time.sleep(1)
            c0 = early.clock(o)
            lib("kill_osd %d KILL" % o)
            down = time.time()
            time.sleep(150)
            lib("restart_osd %d" % o)
            wait_clean()
            p2o.update(pids())
            kills.append({"osd": o, "vt": c0["vt_ns"] / NS, "down_s": time.time() - down})
            s.ev("killed", **kills[-1])
            time.sleep(60)
    finally:
        ceph("osd", "unset", "noout")
    s.res["kills"] = kills
    th.join()
    s.res["client_errors"] = errs
    s.probe("s1")
    p2o.update(pids())
    # what fell due while an OSD was down: by the wall clock, but not by its vault clock
    vt = {o: x["vt_ns"] / NS for o, x in clocks().items()}
    wait_vt({o: v + 600 + 120 + 600 for o, v in vt.items()}, "everything to be due, and the bound")
    s.probe("s2", fsck="deep")
    t.stop()
    s.judge()
    s.check(client_ok=not errs, all_gone=s.left("s2") == 0, five_kills=len(kills) == 5)
    return s.finish()


def rp05(base):
    """an invalid policy file, then a valid one"""
    s = S(base, "rp05")
    s.pool("a", "5m 5m 0")
    s.policy()
    s.fill("a", 3000, 3000)
    s.epoch()
    s.destroy("a", 3000, 3000)
    s.policy("[global]\nversion = 1\nnonsense\n")
    time.sleep(780)
    t = Trace(s.d)
    s.probe("s0")
    n0 = s.left("s0")
    time.sleep(120)
    s.probe("s1")
    s.res["entries"] = n0
    s.check(nothing_released_while_invalid=s.left("s1") == n0 and n0 >= 6000 and not t.releases())
    s.policy()
    time.sleep(605)
    s.probe("s2", fsck="deep")
    t.stop()
    s.check(all_gone=s.left("s2") == 0)
    s.tags = ["s2"]
    for o in osds():
        r = rcexpiry(s.cur, "%s/probe-s1-%d.jsonl" % (s.d, o), "%s/probe-s2-%d.jsonl" % (s.d, o), s.d, "s2-%d" % o)
        s.res.setdefault("rcexpiry", {})[o] = r
    s.check(nothing_early=all(r["early"] == 0 for r in s.res["rcexpiry"].values()), released_in_bound=all(r["late"] == 0 for r in s.res["rcexpiry"].values()))
    return s.finish()


def retired_whole(s, tag, pool, names):
    """every object of the dropped pool has exactly three retired copies, on three OSDs. The vault also holds the
    creation records of those objects, and the pool the two objects that `rbd pool init` made; neither is a retired
    copy of a test object, so they are counted apart."""
    at, per = {}, {}
    for o in osds():
        r = [x for x in lines(s.d, tag, o) if x.get("kind") == "retired_object" and int(x["pgid"].split(".")[0]) == pool]
        per[o] = len(r)
        for x in r:
            at.setdefault(x["name"], []).append(o)
    other = sorted(set(at) - set(names))
    s.res["retired"] = per
    s.res["retired_other_names"] = other
    s.check(entries_20000=min(per.values()) >= 20000,
            all_retired=all(len(at.get(n, [])) == 3 and len(set(at[n])) == 3 for n in names) and set(other) <= {"rbd_info", "rbd_trash"})


def retention(on):
    """a startup option: every OSD restarts"""
    t, n = re.subn(r"rv_overwrite_retention = \w+", "rv_overwrite_retention = %s" % ("true" if on else "false"), open(CONF).read())
    assert n >= 1
    open(CONF + ".new", "w").write(t)
    os.rename(CONF + ".new", CONF)
    run([HERE + "/use-build.sh", "dyn"])
    v = {ceph("tell", "osd.%d" % o, "config", "get", "rv_overwrite_retention", "-f", "json").strip() for o in osds()}
    assert len(v) == 1 and ("true" in v.copy().pop()) == on, v


def rp06n(base):
    """rp06 once more without creation records: they fall due before the markers, and releasing one reads the retired
    copy in its hash group, which `not_listed_before_due` took for a listing of the collection"""
    retention(False)
    try:
        return rp06(base, "rp06n")
    finally:
        retention(True)


def rp06(base, name="rp06"):
    """a dropped pool with at least 20,000 retired objects per OSD"""
    s = S(base, name)
    N = 52000
    s.pool("a", "20m 20m 0", 64)
    s.policy()
    s.c.many(s.nm("a"), "full", s.names("d", N), q=256)
    for k in ("osd_delete_sleep_hybrid", "osd_delete_sleep_hdd", "osd_delete_sleep_ssd"):
        ceph("config", "set", "osd", k, "0.01")      # the walk before the marker, 30 objects a time
    t = Trace(s.d)
    p2o = pids()
    ceph("osd", "pool", "rm", s.nm("a"), s.nm("a"), "--yes-i-really-really-mean-it")
    s.ev("dropped")
    time.sleep(360)
    s.probe("s0")
    p2o.update(pids())
    s.res["entries"] = {o: len(x) for o, x in s.items("s0").items()}
    retired_whole(s, "s0", s.ids["a"], s.names("d", N))
    if name == "rp06n":
        s.check(no_records=sum(s.res["entries"].values()) == sum(s.res["retired"].values()))
    vt = {}
    for o in osds():
        m = [int(x["marker"]["vt"]) / NS for x in lines(s.d, "s0", o) if x.get("kind") == "retired_collection" and int(x["pgid"].split(".")[0]) == s.ids["a"]]
        vt[o] = (min(m), max(m))
    off = offsets()
    first = {o: vt[o][0] + 1200 - off[o] for o in vt}
    most = max(s.res["entries"].values())
    bound = 600 * (1 + (most - 1) // 10000)
    s.res["bound_s"] = bound
    wait_vt({o: vt[o][1] + 1200 + bound for o in vt}, "the bound for %d objects" % most)
    s.probe("s1", fsck="deep")
    t.stop()
    s.judge(bound)
    s.check(all_gone=s.left("s1") == 0)
    pre = {o: [x for x in ps if x["end"] < first[o]] for o, ps in split_passes(t, p2o).items() if o is not None}
    s.res["passes_before_due"] = {o: [[x["full"], x["stats"], round(x["scan_s"], 3)] for x in ps] for o, ps in pre.items()}
    if s.on:
        s.check(not_listed_before_due=all(x["stats"] == 0 for ps in pre.values() for x in ps if not x["full"]) and any(not x["full"] for ps in pre.values() for x in ps))
    return s.finish()


def rejudge03(d):
    """rp03's s2 scan was judged under the policy that froze the pool again; judge the same scans once more, right"""
    old = json.load(open(d + "/result.json"))
    assert not os.path.exists(d + "/result-first.json")
    s = S.__new__(S)
    pol = lambda n: "%s/policy-%d.conf" % (d, n)
    s.name, s.d, s.t0, s.on, s.tags = "rp03", d, time.time(), old["option"], ["s0", "s1", "s2", "s3"]
    s.pol, s.drained_under = {"s0": pol(1), "s1": pol(4), "s2": pol(6), "s3": pol(7)}, {"s2": pol(5)}
    s.res = {k: v for k, v in old.items() if k not in ("bad", "early", "late", "released")}
    s.judge()
    off = json.load(open(d + "/trace.json"))["mono_to_wall"]
    first = [e[0] for e in old["events"] if e[1] == "policy"][1]
    s.res["released_before_first_change"] = sum(int(f[3]) for f in (l.split() for l in open(d + "/trace.txt")) if len(f) == 4 and f[0] == "R" and int(f[2]) / NS + off < first)
    s.check(none_before_first_change=s.res["released_before_first_change"] == 0)
    s.res["pass"], s.res["rejudged"] = all(s.res["checks"].values()), "first verdict in result-first.json"
    os.rename(d + "/result.json", d + "/result-first.json")
    early.save(s.res, d + "/result.json")
    log("rp03 judged again:", "PASS" if s.res["pass"] else "FAIL")


def rejudge02(d):
    """rp02's late items were judged without the older ones that had held them; judge the same scans once more"""
    old = json.load(open(d + "/result.json"))
    assert not os.path.exists(d + "/result-first.json")
    s = S.__new__(S)
    s.name, s.d, s.t0, s.on, s.tags = "rp02", d, time.time(), old["option"], ["s1", "s2", "s3", "s4"]
    s.pol, s.drained_under = {t: d + "/policy-1.conf" for t in s.tags}, {}
    s.res = {k: v for k, v in old.items() if k not in ("bad", "early", "late", "released")}
    s.judge()
    s.res["pass"], s.res["rejudged"] = all(s.res["checks"].values()), "first verdict in result-first.json"
    os.rename(d + "/result.json", d + "/result-first.json")
    early.save(s.res, d + "/result.json")
    log("rp02 judged again:", "PASS" if s.res["pass"] else "FAIL")


def rejudge06(d):
    """rp06's count of retired objects took in the creation records and rbd's own two objects; check the same scan again.
    The release checks were right and are kept as they were."""
    old = json.load(open(d + "/result.json"))
    assert not os.path.exists(d + "/result-first.json")
    s = S.__new__(S)
    s.name, s.d, s.res = "rp06", d, dict(old, checks=dict(old["checks"]))
    pool, = {int(x) for x in re.findall(r"^\[pool (\d+)\]", open(d + "/policy-1.conf").read(), re.M)}
    retired_whole(s, "s0", pool, ["d%06d" % i for i in range(52000)])
    s.res["pass"], s.res["rejudged"] = all(s.res["checks"].values()), "first verdict in result-first.json"
    os.rename(d + "/result.json", d + "/result-first.json")
    early.save(s.res, d + "/result.json")
    log("rp06 judged again:", "PASS" if s.res["pass"] else "FAIL")


if __name__ == "__main__":
    if sys.argv[1] == "mode":
        mode(sys.argv[2] == "on")
    elif sys.argv[1] == "rejudge02":
        rejudge02(os.path.abspath(sys.argv[2]))
    elif sys.argv[1] == "rejudge06":
        rejudge06(os.path.abspath(sys.argv[2]))
    elif sys.argv[1] == "rejudge03":
        rejudge03(os.path.abspath(sys.argv[2]))
    else:
        base = os.path.abspath(sys.argv[2])
        os.makedirs(base, exist_ok=True)
        bad = []
        for x in sys.argv[3:] or ["rp01", "rp02", "rp03", "rp04", "rp05", "rp06"]:
            try:
                if not globals()[x](base):
                    bad.append(x)
            except Exception as e:
                import traceback
                traceback.print_exc()
                run(["sudo", "-n", "pkill", "-INT", "bpftrace"], check=False)
                ceph("osd", "unset", "noout")
                bad.append(x)
        print("RPDONE", "failed: %s" % bad if bad else "all passed", flush=True)
