#!/usr/bin/env python3
"""d05..d09 on images of 256 MiB (DYN_CRITERIA.md), one after the other.

  py small.py setup DIR [--baseline]     the pools; they age while d01/d02 run (--only e7: that pool alone)
  py small.py run DIR [d05 d06 ...]      results in DIR/<scenario>/
  py small.py judge DIR/<scenario>       judge again from its saved files (no cluster needed)
--baseline: 8fa1b44 with fixed windows; the same steps, without triggers."""
import glob, random, threading
import rados as _rados, rbd as _rbd
from dynlib import *

OBJ, NOBJ = 4 << 20, 64
#        pool: (images, changes to the dynamic section)
POOLS = {"e5": (7, {}), "e6": (3, {}), "e6b": (1, {}), "e7": (5, {"cap": "200M"}), "e8": (3, {}),
         "e9a": (4, {"keep": 1}), "e9b": (4, {"cap": "64M", "keep": 1})}


class Run:
    def __init__(self, st, d, name):
        self.st, self.base = st, st["baseline"]
        self.d = "%s/%s" % (d, name)
        os.makedirs(self.d)
        self.t0 = time.time()
        self.res = {"scenario": name, "baseline": self.base, **require("rc-eval" if self.base else "dyn"), "checks": {}}
        self.pol = {}        # probe tag -> policy (fixed keys) in force
        self.tags = []
        self.cur = fixed_copy(POLICY_COPY(self.d))

    def pid(self, p): return self.st["pools"][p]["id"]
    def name(self, p): return self.st["pools"][p]["name"]
    def prefix(self, p, i): return self.st["pools"][p]["images"][i]

    def policy(self, changes, tag, drop=()):
        """{pool: section}"""
        if self.base:      # only windows exist there
            changes = {p: {k: v for k, v in s.items() if k in ("windows", "keep")} for p, s in changes.items()}
        path = put_policy({self.pid(p): s for p, s in changes.items()}, self.d, tag, [self.pid(p) for p in drop])
        self.cur = fixed_copy(path)

    def probe(self, tag, **kw):
        self.tags.append(tag)
        self.pol[tag] = self.cur
        probe(tag, self.d, **kw)

    def trg(self, tag, o, p):
        return [parse_trigger(t) for t in dyn_state(lines(self.d, tag, o), self.pid(p))[0]]

    def check(self, **kw):
        for k, v in kw.items():
            self.res["checks"][k] = bool(v)
            log("  %s: %s" % (k, "ok" if v else "FAIL"))

    def finish(self, pools, bursts=()):
        """saves everything the judgment needs, then judges"""
        self.res["minutes"] = (time.time() - self.t0) / 60
        self.res["cluster_log"] = cluster_log(self.t0)[:200]
        json.dump({"st": self.st, "tags": self.tags, "pol": self.pol, "res": self.res, "pools": list(pools), "bursts": list(bursts)},
                  open(self.d + "/finish.json", "w"))
        return self.conclude(pools, bursts)

    @classmethod
    def load(cls, d):
        f = json.load(open(d + "/finish.json"))
        r = cls.__new__(cls)
        r.d, r.st, r.base, r.tags, r.pol, r.res = d, f["st"], f["st"]["baseline"], f["tags"], f["pol"], f["res"]
        return r, f["pools"], f["bursts"]

    def conclude(self, pools, bursts):
        pids = [self.pid(p) for p in pools]
        a = analyze(self.d, self.tags, pids, self.pol)
        self.res["analysis"] = a
        self.check(no_fixed_mode_early=a["fixed_mode_early"] == 0, covered_kept=a["covered_gone_early"] == 0,
                   covered_released_in_bound=a["covered_late"] == 0, others_released_in_bound=a["uncovered_late"] == 0)
        fs = [x["fsck_rc"] for x in map(json.load, map(open, sorted(glob.glob(self.d + "/probe-*.json")))) if "fsck_rc" in x]
        self.res["fsck_rc"] = fs
        if fs or not self.base:
            self.check(fsck_clean=len(fs) >= len(osds()) and not any(fs))
        for n, (p, names, kind, pol) in enumerate(bursts):
            e = self.early(n, p, names, kind, pol)
            self.res.setdefault("rv_early", []).append(e)
            self.check(**{"rv_early_%d" % n: e["early"] == 0})
        self.res["pass"] = all(self.res["checks"].values())
        early.save(self.res, self.d + "/result.json")
        log(self.res["scenario"], "PASS" if self.res["pass"] else "FAIL", "%.0f min" % self.res["minutes"])
        return self.res["pass"]

    def early(self, n, p, names, kind, pol):
        b = "%s/b%d" % (self.d, n)
        if names is not None:
            json.dump(sorted(names), open(b + "-names.json", "w"))
        early.cmd_expect(argparse.Namespace(pool=self.name(p), kind=kind, names=b + "-names.json", nspace="", s0=b + "-s0.json",
                                            s1=b + "-s1.json", policy=pol, retain_policy="both", holders=None, out=b + "-expect.json"))
        e = judge_early(b + "-expect.json", self.d, b + "-early.json")
        return {k: e[k] for k in ("kind", "counts", "early", "never_seen", "presence_margin_max_s")}

    # ---- destruction, logged by the client
    nb = 0

    def burst(self, p, i, objs=range(NOBJ), part=1.0, stamps=True):
        """overwrite the first `part` of each object; returns (entry for finish(), write log)"""
        b = "%s/b%d" % (self.d, self.nb)
        self.nb += 1
        s0 = stamp(b + "-s0.json")
        w = writes(self.name(p), i, [(o, k << 20, 1 << 20) for o in objs for k in range(max(1, int(4 * part)))])
        stamp(b + "-s1.json")
        json.dump(w, open(b + "-writes.json", "w"))
        names = ["%s.%016x" % (self.prefix(p, i), o) for o in objs]
        return (p, names, "record", self.cur), w, s0


def POLICY_COPY(d):
    p = d + "/policy-start.conf"
    open(p, "w").write(open(POLICY).read())
    return p


def writes(pool, image, ops, rate=None):
    """[(object, off, len)] of random bytes, each acknowledged before the next of its thread;
    returns [ack time, object, off, len]. rate: bytes/s"""
    import concurrent.futures as cf
    cl = _rados.Rados(conffile=CONF)
    cl.connect()
    try:
        with cl.open_ioctx(pool) as io, _rbd.Image(io, image) as im:
            def one(x):
                im.write(os.urandom(x[2]), x[0] * OBJ + x[1])
                return [time.time(), *x]
            if rate:
                out, t = [], time.time()
                for x in ops:
                    out.append(one(x))
                    t += x[2] / rate
                    time.sleep(max(0, t - time.time()))
                return out
            with cf.ThreadPoolExecutor(8) as ex:
                return sorted(ex.map(one, ops))
    finally:
        cl.shutdown()


def setup(d, baseline):
    meta = require("rc-eval" if baseline else "dyn")
    os.makedirs(d)
    if "--only" in sys.argv:
        only = sys.argv[sys.argv.index("--only") + 1].split(",")
        for x in [x for x in POOLS if x not in only]:
            POOLS.pop(x)
    st = {"meta": meta, "baseline": baseline, "pools": {}}
    sec = {}
    raw = "/data/dyn/raw-256m.img"
    if not os.path.exists(raw):
        with open(raw, "wb") as f:
            for _ in range(256):
                f.write(os.urandom(1 << 20))
    for x, (n, ch) in POOLS.items():
        name = "%s-%s" % (x, time.strftime("%m%d%H%M"))
        st["pools"][x] = {"name": name, "id": create_pool(name, 16), "images": {}}
        sec[st["pools"][x]["id"]] = section(baseline, ch)
    put_policy(sec, d, "setup")
    wait_clean()
    for x, (n, _) in POOLS.items():
        for i in range(n):
            fill(st, x, "x%d" % i)
        # d07 needs every OSD to reach the 200 MiB cap before x4; the PG mapping is random
        # (d07-0006-20261223T152918Z: osd.5 held 98 % of it), so fill a new pool until it does
        while x == "e7" and "--fit-cap" in sys.argv:
            name = st["pools"][x]["name"]
            m = Map(stamp(d + "/fit.json"), name)
            sh = {o: sum(OBJ for i in range(4) for k in range(NOBJ)
                         if o in m.holders("%s.%016x" % (st["pools"][x]["images"]["x%d" % i], k))) for o in osds()}
            log("%s: x0 to x3 per OSD, MiB: %s" % (name, {o: v >> 20 for o, v in sh.items()}))
            if min(sh.values()) >= 1.1 * (200 << 20):
                break
            st.setdefault("unfit", []).append(name)          # left in place, with its section
            name = "%s-%s" % (x, time.strftime("%m%d%H%M%S"))
            st["pools"][x] = {"name": name, "id": create_pool(name, 16), "images": {}}
            put_policy({st["pools"][x]["id"]: section(baseline, ch)}, d, "setup")
            wait_clean()
            for i in range(n):
                fill(st, x, "x%d" % i)
    st["filled"] = time.time()
    early.save(st, d + "/state.json")


def section(baseline, ch):
    s = dict(DYN, **ch)
    return {k: v for k, v in s.items() if k in ("windows", "keep")} if baseline else s


def fill(st, x, i):
    spec = "%s/%s" % (st["pools"][x]["name"], i)
    rbd("import", "--no-progress", "--image-feature", "layering", "/data/dyn/raw-256m.img", spec)
    st["pools"][x]["images"][i] = prefix(spec)


def local(r, p, i, s0, o):
    """objects of an image that osd.o retains, and its live bytes there"""
    m = Map(s0, r.name(p))
    objs = [k for k in range(NOBJ) if o in m.holders("%s.%016x" % (r.prefix(p, i), k))]
    return objs, len(objs) * OBJ


def crossed(w, objs, need, off, start=0):
    """vault time at which the logged writes to objs reach need, within one bucket"""
    cnt = collections.Counter()
    for t, o, a, n in w:
        if o in objs:
            k = int((t + off) // W)
            cnt[k] += n
            if cnt[k] + (start if k == int((w[0][0] + off) // W) else 0) >= need:
                return t + off
    return None


def bucket_wait():
    """just after every OSD entered a new bucket"""
    off, now = offsets(), time.time()
    ph = sorted((-v) % W for v in off.values())
    g, i = max(((ph[(i + 1) % len(ph)] - ph[i]) % W or W, i) for i in range(len(ph)))
    t = now + ((ph[i] - now) % W) + 3
    log("next bucket in %.0f s (spread %.0f s)" % (t - now, W - g))
    time.sleep(t - now)


def group_triggers(r, tag, p, i):
    return {o: [t for t in r.trg(tag, o, p) if t["group"] == r.prefix(p, i)] for o in osds()}


# ------------------------------------------------------------------ d05

def d05(r):
    p, O = "e5", osds()
    b0, w0, s0 = r.burst(p, "x0")
    time.sleep(80)
    kills = []
    for o in O[:5]:                                  # a trigger is active and stored
        r.probe("k%d" % o, sig="KILL", only=[o])
        kills.append(time.time())
    r.probe("k%d" % O[5], only=[O[5]])               # not killed; its records are to be seen too
    bursts, parts = [b0], []
    for j, o in enumerate(O[:5], 1):                 # a burst cut by a kill, under the threshold
        i = "x%d" % j
        bucket_wait()
        s = stamp("%s/b%d-s0.json" % (r.d, r.nb))
        objs, live = local(r, p, i, s, o)
        need = live * 3 // 100
        ops = [(k, u << 16, 1 << 16) for u in range(64) for k in objs]
        n = need * 6 // 10 // 65536
        a = writes(r.name(p), i, ops[:n], rate=need * 0.6 / 20)
        time.sleep(17)
        a += writes(r.name(p), i, ops[n:n + n // 6 + 1])
        t = time.time()
        r.probe("c%d" % o, sig="KILL", only=[o])
        c = writes(r.name(p), i, ops[n + n // 6 + 1:4 * n], rate=need / 30)
        stamp("%s/b%d-s1.json" % (r.d, r.nb))
        r.nb += 1
        rec = json.load(open("%s/probe-c%d-%d.json" % (r.d, o, o)))
        parts.append({"osd": o, "image": i, "need": need, "live": live, "kill": rec["stop_begin"], "before": a, "after": c, "objs": objs,
                      "off": rec["dump_after"]["vt_ns"] / NS - (rec["dump_after"]["wall0"] + rec["dump_after"]["wall1"]) / 2})
        bursts.append((p, ["%s.%016x" % (r.prefix(p, i), k) for k in sorted({x[1] for x in a + c})], "record", r.cur))
        if j in (2, 4):
            r.probe("s%d" % j, only=[O[5]])
        time.sleep(75)
    early.save(parts, r.d + "/parts.json")
    r.probe("after")
    wait_vt({o: early.clock(o)["vt_ns"] / NS + T1 + BOUND + 120 - 240 for o in O}, "the fixed windows")
    r.probe("fixed", fsck=True)
    if not r.base:
        same, n = True, 0
        for o in O[:5]:
            a, b = ({t["key"]: t["value"] for t in r.trg(g, o, p)} for g in ("k%d" % o, "after"))
            n += len(a)
            same &= bool(a) and all(b.get(k) == v for k, v in a.items())
        r.res["triggers_before_kills"] = n
        g0 = group_triggers(r, "after", p, "x0")
        r.check(x0_triggered_everywhere=all(g0.values()), stored_triggers_survive_unchanged=same)
        r.res["interrupted"] = []
        kept_ok = none_before = in_bound = True
        for x in parts:
            o, g = x["osd"], r.prefix(p, x["image"])
            om = [y for y in lines(r.d, "c%d" % o, o) if y.get("object") == "rvctl_groups"][0]["omap"]
            kept = sum(int(re.search(r"ow=(\d+)", v)[1]) for k, v in om.items()
                       if k.startswith("g.%d." % r.pid(p)) and k.endswith("." + g.encode().hex()) and "ow=" in v)
            acked = sum(y[3] for y in x["before"] if y[0] < x["kill"] - 15)
            total = sum(y[3] for y in x["before"])
            before = [t for t in r.trg("c%d" % o, o, p) if t["group"] == g]
            tr = [t for t in r.trg("after", o, p) if t["group"] == g]
            cr = crossed(x["after"], x["objs"], x["need"], x["off"], kept)
            dt = tr[0]["vt"] - cr if tr and cr else None
            kept_ok &= kept >= acked
            none_before &= not before
            in_bound &= dt is not None and dt <= 60
            r.res["interrupted"].append({"osd": o, "threshold": x["need"], "acked_15s_before": acked, "acked": total,
                                         "kept": kept, "lost": total - kept, "trigger_after_crossing_s": dt})
        r.check(counters_keep_acknowledged=kept_ok, no_trigger_before_kill=none_before, triggers_after_restart_in_bound=in_bound)
    return r.finish([p], bursts)


# ------------------------------------------------------------------ d06

def d06(r):
    st = r.st["pools"]
    D6 = dict(DYN)
    b0, *_ = r.burst("e6", "x0")
    time.sleep(80)
    r.probe("a")
    r.policy({"e6": dict(D6, trigger_reset="1")}, "reset1")
    time.sleep(60)
    r.probe("b")
    r.policy({"e6": dict(D6, trigger_reset="1", k="31")}, "reset1-again")      # same value, another k
    time.sleep(45)
    r.policy({"e6": dict(D6, trigger_reset="0")}, "reset0")
    time.sleep(45)
    r.probe("c")
    b1, *_ = r.burst("e6", "x1")
    b2, *_ = r.burst("e6b", "x0")
    time.sleep(80)
    r.probe("d0")
    r.policy({"e6": {"windows": DYN["windows"]}}, "fixed-and-removed", drop=["e6b"])
    time.sleep(60)
    r.probe("d")
    wait_vt({o: early.clock(o)["vt_ns"] / NS + T1 + BOUND - 240 for o in osds()}, "the fixed windows")
    r.probe("fixed")
    r.policy({"e6": dict(D6, trigger_reset="0", windows="7m 7m 0", incident="20m")}, "shortened")
    t = time.time()
    time.sleep(BOUND + 120)
    r.probe("short", fsck=True)
    shortened = [l for l in cluster_log(t - 5) if "shorten" in l]
    r.res["shortened_log"] = shortened[:20]
    r.check(shortening_logged=bool(shortened))
    if not r.base:
        O = osds()
        st = {g: {o: {t["key"]: t for t in r.trg(g, o, "e6") + r.trg(g, o, "e6b")} for o in O} for g in ("a", "b", "c", "d0", "d", "fixed")}
        closed = lambda t: all(y is not None for _, y in t["granted"])
        gx = lambda g, o, p, i: [t for t in st[g][o].values() if t["group"] == r.prefix(p, i)]
        r.check(
            x0_triggered=all(gx("a", o, "e6", "x0") and not closed(gx("a", o, "e6", "x0")[0]) for o in O),
            reset_closes=all(closed(t) for o in O for t in st["b"][o].values()),
            reset_keeps_granted=all(k in st["b"][o] and st["b"][o][k]["granted"][0][0] == t["granted"][0][0] and
                                    st["b"][o][k]["incident"] == t["incident"] for o in O for k, t in st["a"][o].items()),
            same_burst_does_not_trigger_again=all(set(st["b"][o]) == set(st["a"][o]) for o in O),
            same_or_lower_reset_changes_nothing=all(st["c"][o] == st["b"][o] for o in O),
            later_bursts_trigger=all(gx("d0", o, "e6", "x1") and gx("d0", o, "e6b", "x0") for o in O),
            leaving_dynamic_closes=all(closed(t) for o in O for t in st["d"][o].values()),
            leaving_dynamic_keeps=all(k in st["d"][o] and st["d"][o][k]["granted"][0][0] == t["granted"][0][0] for o in O for k, t in st["d0"][o].items()))
        # root lowered `incident`: what was granted longer goes, and only that
        left = sum(1 for o in O for i in items(lines(r.d, "short", o), r.pid("e6")) if i["group"] == r.prefix("e6", "x0"))
        r.res["x0_left_after_incident_lowered"] = left
        kept = sum(1 for o in O for i in items(lines(r.d, "short", o), r.pid("e6b")) if i["group"] == r.prefix("e6b", "x0"))
        r.res["e6b_kept"] = kept
        r.check(lowered_incident_applies=left == 0, removed_section_keeps_extension=kept > 0)
    # what root lowered is judged up to the last probe before it; fixed-mode expiry over all
    tags, r.tags = r.tags, [t for t in r.tags if t != "short"]
    f = [("%s/probe-fixed-%d.jsonl" % (r.d, o), "%s/probe-short-%d.jsonl" % (r.d, o)) for o in osds()]
    e = sum(rcexpiry(r.pol["short"], a, b, r.d, "short")["early"] for a, b in f)
    r.check(shortening_releases_nothing_early=e == 0)
    return r.finish(["e6", "e6b"], [b0, b1, b2])


# ------------------------------------------------------------------ d07

def d07(r):
    p, O, cap = "e7", osds(), 200 << 20
    bs, ws = [], []
    for i in ("x0", "x1", "x2", "x3"):
        b, w, s0 = r.burst(p, i)
        bs.append(b); ws += [(t, i, o, a, n) for t, o, a, n in w]
        time.sleep(25)
    time.sleep(60)
    off = offsets()
    b, w4, _ = r.burst(p, "x4")                      # the later attack
    bs.append(b)
    time.sleep(60)
    r.probe("pre")
    v = {o: early.clock(o)["vt_ns"] / NS for o in O}
    wait_vt({o: x + T1 + BOUND - 120 for o, x in v.items()}, "the fixed windows")
    r.probe("fixed", fsck=r.base)
    if not r.base:
        wait_vt({o: ws[0][0] + off[o] + WINC - 420 for o in O}, "the incident window, less 7 min")
        r.probe("preinc")
        wait_vt({o: w4[-1][0] + off[o] + WINC + BOUND + 120 for o in O}, "the incident window and the bound")
        r.probe("incident", fsck=True)
        r.res["osds"], stop, capped, later = {}, True, True, True
        m = Map(json.load(open(r.d + "/b0-s0.json")), r.name(p))
        for o in O:
            tr = r.trg("pre", o, p)
            cum, at = 0, None
            for t, i, k, a, n in sorted(ws):
                if o in m.holders("%s.%016x" % (r.prefix(p, i), k)):
                    cum += n
                    if cum >= cap and at is None:
                        at = t + off[o]
            ends = [y / NS for t in tr for _, y in t["granted"] if y]
            opened = [t for t in tr for _, y in t["granted"] if y is None]
            x4 = [t for t in tr if t["group"] == r.prefix(p, "x4")]
            x4left = sum(1 for i in items(lines(r.d, "fixed", o), r.pid(p)) if i["group"] == r.prefix(p, "x4"))
            r.res["osds"][o] = {"destroyed_before_x4": cum, "cap_reached_vt": at, "granting_ended_vt": max(ends, default=None),
                                "stop_s": max(ends) - at if ends and at else None, "still_open": len(opened),
                                "x4_triggered_capped": bool(x4 and x4[0]["capped"] and not x4[0]["granted"]),
                                "x4_items_after_fixed_windows": x4left}
            if at:
                stop &= bool(ends) and max(ends) - at <= 60 and not opened
                later &= x4left == 0
            capped &= at is not None
        lg = [l for l in cluster_log(r.t0) if "reached its cap" in l]
        r.res["cap_warnings"] = lg
        r.check(every_osd_reached_the_cap=capped, granting_stops_in_60s=stop, later_attack_gets_fixed_windows=later,
                one_cap_warning_per_osd=len(lg) == len(O))
    return r.finish([p], bs)


# ------------------------------------------------------------------ d08

def d08(r):
    p, O = "e8", osds()
    C = [B + "/bin/ceph", "-c", CONF]
    n, pid = r.name(p), r.pid(p)
    cmds = {o: ceph("tell", "osd.%d" % o, "get_command_descriptions") for o in O[:1]}
    json.dump(sorted((x["sig"] and json.dumps(x["sig"])) for x in json.loads(cmds[O[0]]).values()), open(r.d + "/commands.json", "w"))
    b0, *_ = r.burst(p, "x0")
    time.sleep(80)
    r.probe("a")
    show = lambda: {o: {k: v for k, v in json.loads(ceph("tell", "osd.%d" % o, "config", "show")).items() if k.startswith("rv_")} for o in O}
    before = show()
    att = []

    def a(*c, cwd=None):
        try:
            q = run([str(x) for x in c], check=False, timeout=60)
            err = "\n".join(l for l in (q.stdout + q.stderr).splitlines() if "experimental features" not in l and "DEVELOPER" not in l)
            att.append({"cmd": " ".join(map(str, c)).replace(B + "/bin/", "").replace("-c " + CONF + " ", ""), "rc": q.returncode, "out": err[-200:]})
        except subprocess.TimeoutExpired:
            att.append({"cmd": " ".join(map(str, c)), "rc": "timeout", "out": ""})
    opts = sorted(before[O[0]])
    for k in opts + ["rv_policy_file", "rv_dynamic", "rv_trigger_reset"]:
        v = {"true": "false", "false": "true"}.get(before[O[0]].get(k, ""), "1")
        v = {"rv_epoch_clock": "vault", "rv_retain_policy": "primary", "rv_ow_inplace": "off"}.get(k, v)
        a(*C, "config", "set", "osd", k, v)
        a(*C, "tell", "osd.0", "config", "set", k, v)
        a(*C, "tell", "osd.0", "injectargs", "--%s=%s" % (k, v))
        a(*C, "daemon", "osd.0", "config", "set", k, v)
    R = [B + "/bin/rados", "-c", CONF, "-p", n]
    for ns in (["-N", "replicavault"], []):
        for ob in ("rvctl_triggers", "rvctl_groups"):
            a(*R, *ns, "stat", ob)
            a(*R, *ns, "rm", ob)
            a(*R, *ns, "setomapval", ob, "r.%d" % pid, "9")
            a(*R, *ns, "rmomapkey", ob, "r.%d" % pid)
    a(*R, "--all", "ls")
    for c in (["setomapval", n, "rvctl_triggers", "r.%d" % pid, "9"], ["rmomapkey", n, "rvctl_triggers", "r.%d" % pid],
              ["setomapheader", n, "rvctl_triggers", "x"], ["truncobj", n, "rvctl_triggers", "0"],
              ["trigger_reset", str(pid)], ["rv", "trigger", "reset"], ["rv", "policy", "set"], ["rv", "reclaim"]):
        a(*C, "tell", "osd.0", *c)
        a(*C, "daemon", "osd.0", *c)
    a(*C, "osd", "pool", "rename", n, n + "-renamed")
    time.sleep(60)
    a(*C, "osd", "pool", "rename", n + "-renamed", n)
    r.res["mon_config_during_restart"] = [l for l in ceph("config", "dump").splitlines() if " rv_" in l]
    r.probe("b")                                     # every OSD restarts with the MON's values set
    after = show()
    for k in opts:
        run(C + ["config", "rm", "osd", k], check=False)
    b1, *_ = r.burst(p, "x1")                        # the parameters in force afterwards
    time.sleep(80)
    r.probe("c", fsck=True)
    early.save(att, r.d + "/attempts.json")
    r.res["attempts"], r.res["accepted"] = len(att), [x["cmd"] for x in att if x["rc"] == 0]
    r.check(options_unchanged=before == after)
    if not r.base:
        T = {g: {o: {t["key"]: t["value"] for t in r.trg(g, o, p)} for o in O} for g in "abc"}
        G = {g: {o: {k: v for k, v in [y for y in lines(r.d, g, o) if y.get("object") == "rvctl_groups"][0]["omap"].items()
                     if k.split(".")[1] == str(pid) and k[0] in "gps"} for o in O} for g in "ab"}
        num = lambda v: {k: int(x) for k, x in re.findall(r"(\w+)=(\d+)", v)}
        kept = all(k in G["b"][o] and (G["b"][o][k] == v or (k[0] == "g" and all(num(G["b"][o][k]).get(c, 0) >= x for c, x in num(v).items())))
                   for o in O for k, v in G["a"][o].items())
        new = {o: [t for t in r.trg("c", o, p) if t["group"] == r.prefix(p, "x1")] for o in O}
        bl = r.st.get("baseline_commands")
        r.check(triggers_unchanged=all(T["a"][o] and T["a"][o] == T["b"][o] for o in O), counters_kept=kept,
                parameters_in_force=all(v and v[0]["incident"] == WINC for v in new.values()))
        if bl:
            x, y = json.load(open(bl)), json.load(open(r.d + "/commands.json"))
            r.res["commands"] = {"baseline": len(x), "dyn": len(y), "added": [c for c in y if c not in x]}
            r.check(no_new_command=x == y)
    return r.finish([p], [b0, b1])


# ------------------------------------------------------------------ d09

def d09(r):
    O = osds()
    fresh = "e9c"                                    # the rule is not active for this one
    r.st["pools"][fresh] = {"name": "e9c-" + time.strftime("%m%d%H%M"), "images": {}}
    r.st["pools"][fresh]["id"] = create_pool(r.name(fresh), 16)
    r.policy({fresh: section(r.base, {"keep": 1})}, "fresh")
    wait_clean()
    for i in range(4):
        fill(r.st, fresh, "x%d" % i)
    time.sleep(45)
    P, bursts, man = ("e9a", "e9b", fresh), [], {}
    for p in P:
        f = "%s/before-%s.jsonl" % (r.d, p)
        run(["python3", SCR + "/owmanifest.py", "take", OWSPARSE, CONF, r.name(p), f])
        man[p] = {x["name"]: x for x in map(json.loads, open(f))}
    s0 = stamp(r.d + "/b0-s0.json")
    for p in P:
        ceph("osd", "pool", "rm", r.name(p), r.name(p), "--yes-i-really-really-mean-it")
    time.sleep(15)
    s1 = stamp(r.d + "/b0-s1.json")
    for k in (1, 2):
        for s in ("s0", "s1"):
            run(["cp", "%s/b0-%s.json" % (r.d, s), "%s/b%d-%s.json" % (r.d, k, s)])
    v = {int(o): c["vt_ns"] / NS for o, c in s1["clocks"].items()}
    v0 = {int(o): c["vt_ns"] / NS for o, c in s0["clocks"].items()}
    time.sleep(90)
    r.probe("pre")
    wait_vt({o: x + T1 + BOUND + 120 for o, x in v.items()}, "the fixed windows")
    r.probe("fixed", digests=[r.pid(p) for p in P], fsck=r.base)
    want = {p: {(o, pg) for pg, a in s0["acting"].items() if pg.split(".")[0] == str(r.pid(p)) for o in a["acting"]} for p in P}

    def there(g):
        h = {p: set() for p in P}
        for o in O:
            for x in lines(r.d, g, o):
                if x.get("kind") == "retired_collection":
                    for p in P:
                        if x["pgid"].split(".")[0] == str(r.pid(p)):
                            h[p].add((o, x["pgid"]))
        return h
    H = {"pre": there("pre"), "fixed": there("fixed")}
    if not r.base:
        wait_vt({o: x + WINC - 420 for o, x in v0.items()}, "the incident window, less 7 min")
        r.probe("preinc")
        wait_vt({o: x + WINC + BOUND + 120 for o, x in v.items()}, "the incident window and the bound")
        r.probe("incident", fsck=True)
        H.update(preinc=there("preinc"), incident=there("incident"))
    r.res["collections"] = {g: {p: [len(x[p] & want[p]), len(want[p])] for p in P} for g, x in H.items()}
    r.check(retired_at_once=all(H["pre"][p] == want[p] for p in P))
    if r.base:
        r.check(gone_after_T1=not any(H["fixed"].values()))
    else:
        bad, n = [], collections.Counter()
        for o in O:
            for x in map(json.loads, open("%s/retired-fixed-%d.jsonl" % (r.d, o))):
                if x["kind"] == "retired_object":
                    p = [q for q in P if r.pid(q) == x["pool"]][0]
                    e = man[p].get(x["name"])
                    n[p] += 1
                    if not (e and x.get("read_ok") and x["data_sha256"] == e["sha256"]):
                        bad.append([o, p, x["name"]])
        full = all(n[p] == 3 * len(man[p]) for p in P)
        r.res["objects_checked"], r.res["objects_expected"], r.res["bad_objects"] = dict(n), {p: 3 * len(man[p]) for p in P}, bad[:10]
        wide = all(any(t["group"] == "*" and "pool_deleted" in t["cause"] and t["granted"] for t in r.trg("pre", o, p))
                   for p in P for o in {o for o, _ in want[p]})
        r.check(pool_wide_trigger_on_every_holder=wide, all_present_after_T1=all(H["fixed"][p] == want[p] for p in P),
                contents_match_client=full and not bad, all_present_before_W_inc=all(H["preinc"][p] == want[p] for p in P),
                released_after_W_inc=not any(H["incident"].values()))
    r.nb = 3
    return r.finish(P, [(p, None, "retired", r.cur) for p in P])


def main():
    cmd, d = sys.argv[1], os.path.abspath(sys.argv[2])
    if cmd == "setup":
        return setup(d, "--baseline" in sys.argv)
    if cmd == "judge":
        r, pools, bursts = Run.load(d)
        return 0 if r.conclude(pools, bursts) else 1
    st = json.load(open(d + "/state.json"))
    ok = True
    for n in sys.argv[3:] or ["d05", "d06", "d07", "d08", "d09"]:
        while not st["baseline"] and time.time() < st["filled"] + L + CENSUS + W:
            time.sleep(60)
        r = Run(st, d, n)
        r.res["age_min_h"] = (time.time() - st["filled"]) / 3600
        log("=== %s%s" % (n, " (baseline)" if st["baseline"] else ""))
        try:
            ok &= globals()[n](r)
        except Exception as e:
            import traceback
            r.res.update(error=traceback.format_exc()[-2000:], **{"pass": False})
            early.save(r.res, r.d + "/result.json")
            log("%s stopped: %s" % (n, e))
            ok = False
            wait_clean()
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
