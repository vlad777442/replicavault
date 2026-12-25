#!/usr/bin/env python3
"""d07b: does the cap count only what the vault still holds (patch dyn/0006)?
The expectation is notes/dyn/d07b-expectation.md, committed before any run.

  py d07b.py setup DIR [--baseline]   the pool, and its cap, from the real placement
  py d07b.py run DIR                  slow overwrites for more than L, then x0..x3, then x4, attacked in full
  py d07b.py judge DIR/d07b           judge again from the saved files (no cluster needed)
x5 is overwritten slowly like the others and never attacked."""
import small
from small import *

IMGS, FIRST, LATE = ["x%d" % i for i in range(6)], ["x0", "x1", "x2", "x3"], "x4"
PER_W, BLK = 60, 64 << 10             # slow writes: 60 blocks of 64 KiB per image and w, 1.46 % of it
SLOW = PER_W * BLK / (NOBJ * OBJ)
HELD_W = 4                            # buckets of slow writes still held when a trigger fires, at most (expected)
MIB = 1 << 20


def shares(m, st, imgs):
    """bytes of each image that each OSD retains when all of it is destroyed"""
    p = st["pools"]["e7b"]
    return {o: {i: sum(OBJ for k in range(NOBJ) if o in m.holders("%s.%016x" % (p["images"][i], k))) for i in imgs} for o in osds()}


def choose_cap(sh):
    """The cap at which most OSDs keep granting by the new count but would have stopped by the
    old one before x4 is attacked, while at least one really reaches it. 5 % of room each side."""
    first = {o: sum(s[i] for i in FIRST) for o, s in sh.items()}
    new = {o: b * (1 + HELD_W * SLOW) for o, b in first.items()}
    old = {o: b * (1 + L // W * SLOW) for o, b in first.items()}
    best = None
    for c in range(50, 1000, 5):
        cap = c * MIB
        stop = [o for o in new if first[o] >= 1.05 * cap]
        differ = [o for o in new if new[o] <= .95 * cap and old[o] >= 1.05 * cap]
        unsure = [o for o in new if o not in stop and new[o] > .95 * cap]
        if stop and differ and not unsure and (not best or len(differ) > len(best["differ"])):
            best = {"cap_MiB": c, "stop": stop, "differ": differ, "neither": [o for o in new if o not in stop + differ],
                    "expected_new_MiB": {o: round(v / MIB) for o, v in new.items()},
                    "expected_old_MiB": {o: round(v / MIB) for o, v in old.items()}}
    return best


def setup(d, baseline):
    meta = require("rc-eval" if baseline else "dyn")
    os.makedirs(d)
    st = {"meta": meta, "baseline": baseline, "pools": {}, "unfit": []}
    while True:
        name = "e7b-%s" % time.strftime("%m%d%H%M%S")
        st["pools"]["e7b"] = {"name": name, "id": create_pool(name, 16), "images": {}}
        put_policy({st["pools"]["e7b"]["id"]: section(baseline, {})}, d, "setup")
        wait_clean()
        for i in IMGS:
            fill(st, "e7b", i)
        sh = shares(Map(stamp(d + "/placement.json"), name), st, IMGS)
        plan = choose_cap(sh)
        log(name, json.dumps(plan))
        if plan or baseline:
            break
        st["unfit"].append(name)
    st.update(shares=sh, plan=plan)
    if plan and not baseline:
        put_policy({st["pools"]["e7b"]["id"]: section(baseline, {"cap": "%dM" % plan["cap_MiB"]})}, d, "setup")
    st["filled"] = time.time()
    early.save(st, d + "/state.json")


def slow(r, until):
    """every image: one 64 KiB block every 6 s, each object in turn, no block twice"""
    cl = small._rados.Rados(conffile=CONF)
    cl.connect()
    out, k, t0 = [], 0, time.time()
    try:
        with cl.open_ioctx(r.name("e7b")) as io:
            im = {i: small._rbd.Image(io, i) for i in IMGS}
            while time.time() < until:
                assert k < NOBJ * 64
                for i in IMGS:
                    im[i].write(os.urandom(BLK), k % NOBJ * OBJ + k // NOBJ * BLK)
                    out.append([time.time(), i, k % NOBJ, k // NOBJ * BLK, BLK])
                k += 1
                time.sleep(max(0, t0 + k * W / PER_W - time.time()))
            for x in im.values():
                x.close()
    finally:
        cl.shutdown()
    return out


def go(r):
    p, O, st = "e7b", osds(), r.st
    start = {o: early.clock(o) for o in O}
    w = slow(r, time.time() + 2 * W if r.base else max(time.time(), st["filled"] + L + CENSUS + W))
    json.dump(w, open(r.d + "/slow-writes.json", "w"))
    log("slow writes: %d, %.0f min" % (len(w), (w[-1][0] - w[0][0]) / 60))
    names = ["%s.%016x" % (r.prefix(p, i), k) for i in IMGS for k in range(NOBJ)]
    man = list(manifest(r.name(p), names, r.d + "/before.jsonl").values())
    time.sleep(max(0, (int(w[-1][0]) // 60 + 1) * 60 + 5 - time.time()))      # the attack gets epochs of its own
    small.bucket_wait()
    bs, off = [], offsets()
    t0 = time.time()
    for i in FIRST:
        bs.append(r.burst(p, i)[0])
        time.sleep(25)
    time.sleep(60)
    t4 = time.time()
    b, w4, _ = r.burst(p, LATE)
    bs.append(b)
    r.res.update(osd_clocks_at_start=start, attack_from=t0, late_attack_from=t4, off=off)
    m = Map(json.load(open(r.d + "/b0-s0.json")), r.name(p))
    attacked = {r.prefix(p, i) for i in FIRST + [LATE]}

    def ls(o):
        return [dict({k: x[k] for k in ("name", "exists", "size", "sha256", "blocks")}, pg=m.pg(x["name"]), start=int(t0) // 60 * 60 + off[o] - 5)
                for x in man if group_of(x["name"]) in attacked and o in m.holders(x["name"])]
    time.sleep(60)
    r.probe("pre", restore=[("all", r.pid(p), ls)])
    wait_vt({o: w4[-1][0] + off[o] + 60 + T1 + BOUND for o in O}, "the fixed windows and the bound")
    r.probe("fixed", restore=[("all", r.pid(p), ls)], fsck=r.base)
    if not r.base:
        wait_vt({o: t0 + off[o] + WINC - 420 for o in O}, "the incident window, less 7 min")
        r.probe("preinc")
        wait_vt({o: w4[-1][0] + off[o] + 60 + WINC + BOUND + 120 for o in O}, "the incident window and the bound")
        r.probe("incident", fsck=True)
    r.res["cap_lines"] = osd_cap_lines(r)
    return conclude(r, bs, True)


def osd_cap_lines(r):
    """what each OSD said it counted (its own log); compared with the count from the stored counters"""
    out = {}
    for o in osds():
        q = run(["grep", "-a", "cap pool=%d " % r.pid("e7b"), "%s/out/osd.%d.log" % (B, o)], check=False).stdout
        out[o] = [l for l in q.splitlines()][-20:]
    return out


# ---------------------------------------------------------------- the cap's count, from the store

def counters(scan, pid):
    """{(group, bucket): bytes} of rvctl_groups, every column"""
    c = {}
    for x in scan:
        if x.get("object") == "rvctl_groups" and not x["missing"]:
            for k, v in x["omap"].items():
                f = k.split(".")
                if f[0] == "g" and int(f[1]) == pid:
                    c[bytes.fromhex(f[4]).decode(), int(f[3], 16)] = sum(int(n) for n in re.findall(r"(?:del|ow|trim|stray)=(\d+)", v))
    return c


def held_of(t):
    z = re.search(r" held=(\d+)", t["value"].split(" cause=")[0])
    return int(z[1]) if z else 0


def count(c, trg, now, new, skip=()):
    """Triggers::granted_bytes (RVTriggers.cc): whole buckets [b w, (b + 1) w) that a granted
    interval touches; `new` leaves out buckets that end before the trigger's held="""
    tot = 0
    for (g, b), n in c.items():
        lo, hi = b * W * NS, (b + 1) * W * NS - 1
        if g in skip:
            continue
        inc = max([t["incident"] for t in trg if t["group"] in (g, "*") and (not new or hi >= held_of(t))
                   for x, y in t["granted"] if x <= hi and (y is None or y >= lo)], default=0)
        if inc and hi + inc * NS > now:
            tot += n
    return tot


def conclude(r, bs, fresh=False):
    p, pid = "e7b", r.pid("e7b")
    O = sorted(int(o) for o in r.st["shares"])
    late = r.prefix(p, LATE)
    if not r.base:
        cap = r.st["plan"]["cap_MiB"] * MIB
        c = dict.fromkeys(("held_recorded_and_later", "stops_only_at_cap", "stops_at_cap", "count_covers_vault", "restores_what_was_granted",
                           "x5_not_triggered", "all_attacked_triggered"), True)
        differ, per = [], {}
        for o in O:
            sc = lines(r.d, "pre", o)
            trg, cnt = r.trg("pre", o, p), counters(sc, pid)
            H = [x["h"] for x in sc if x.get("kind") == "rv_clock"][0]
            by = {i: [t for t in trg if t["group"] == r.prefix(p, i)] for i in IMGS}
            c["all_attacked_triggered"] &= all(by[i] for i in FIRST + [LATE])
            c["x5_not_triggered"] &= not by["x5"]
            granted = [t for t in trg if t["granted"]]
            c["held_recorded_and_later"] &= bool(granted) and all(held_of(t) > t["granted"][0][0] for t in granted)
            t4 = min((t["vt"] for t in by[LATE]), default=0)
            first = {(g, b): n for (g, b), n in cnt.items() if g != late}
            q = per[o] = {"new_before_x4": count(first, [t for t in trg if t["group"] != late], int(t4 * NS), True),
                          "old_before_x4": count(first, [t for t in trg if t["group"] != late], int(t4 * NS), False),
                          "new_with_x4": count(cnt, trg, H, True), "old_with_x4": count(cnt, trg, H, False), "cap": cap,
                          "x4_granted": any(t["granted"] for t in by[LATE]),
                          "stopped_vt_s": sorted({y / NS for t in trg for _, y in t["granted"] if y}),
                          "x4_trigger_vt_s": t4, "held_age_s": [round(t["vt"] - held_of(t) / NS) for t in granted]}
            # evaluate() checks the cap, fires, and checks it again, all at one vault time: a stop at x4's own
            # trigger time came first only if x4 was granted nothing
            stopped_before = any(y / NS < t4 or (y / NS == t4 and not q["x4_granted"])
                                 for t in trg if t["group"] != late for _, y in t["granted"] if y)
            q["stopped_before_x4"], q["stopped_at_all"] = stopped_before, bool(q["stopped_vt_s"])
            # b: before x4, and after it. A stop needs the count at the cap; the count at the cap needs a stop
            c["stops_only_at_cap"] &= (not stopped_before or q["new_before_x4"] >= cap) and (not q["stopped_at_all"] or q["new_with_x4"] >= cap)
            c["stops_at_cap"] &= (stopped_before or q["new_before_x4"] < cap) and (q["stopped_at_all"] or q["new_with_x4"] < cap)
            # c
            if q["old_before_x4"] >= cap > q["new_before_x4"] and q["x4_granted"] and not stopped_before:
                differ.append(o)
            # d: against what is on the disk, by the records' own range lists
            for g in ("pre", "fixed"):
                s2 = lines(r.d, g, o)
                tr2, H2 = r.trg(g, o, p), [x["h"] for x in s2 if x.get("kind") == "rv_clock"][0]
                size = {x["vname"]: x["d_bytes"] + x["c_bytes"] + x["s_bytes"] for x in
                        map(json.loads, open("%s/restore-%s-all-%d.jsonl" % (r.d, g, o))) if x["kind"] == "record"}
                its = [i for i in items(s2, pid) if extension(i, tr2)]
                q["vault_" + g] = sum(size[i["vname"]] for i in its)
                q["count_" + g] = count(counters(s2, pid), tr2, H2, True)
                c["count_covers_vault"] &= q["count_" + g] >= q["vault_" + g] > 0
            # what an open or unclosed grant covered restores from this OSD alone
            rs = [x for x in map(json.loads, open("%s/restore-fixed-all-%d.jsonl" % (r.d, o))) if x["kind"] == "restore"]
            q["restored"] = {i: "%d of %d" % (sum(bool(x["ok"]) for x in rs if group_of(x["name"]) == r.prefix(p, i)),
                                              sum(group_of(x["name"]) == r.prefix(p, i) for x in rs)) for i in FIRST + [LATE]}
            if q["x4_granted"]:
                c["restores_what_was_granted"] &= all(x["ok"] for x in rs if group_of(x["name"]) == late)
            elif by[LATE]:
                q["x4_left_after_fixed_windows"] = sum(1 for i in items(lines(r.d, "fixed", o), pid) if i["group"] == late)
        r.res["osds"], r.res["old_count_would_have_stopped"] = per, differ
        r.check(**c, some_osd_keeps_granting_where_old_count_stops=bool(differ),
                some_osd_reaches_the_cap=any(q["stopped_before_x4"] for q in per.values()))
        r.res["cap_warnings"] = [l for l in cluster_log(r.res["attack_from"] - 5) if "pool %d reached its cap" % pid in l] \
            if fresh else r.res.get("cap_warnings")
    else:
        rs = [x for o in O for x in map(json.loads, open("%s/restore-fixed-all-%d.jsonl" % (r.d, o))) if x["kind"] == "restore"]
        early_enough = [o for o in O if json.load(open("%s/probe-pre-%d.json" % (r.d, o)))["stopped"] < r.res["attack_from"] + T1]
        r.res["probed_before_T1"] = early_enough
        pre = [x for o in early_enough for x in map(json.loads, open("%s/restore-pre-all-%d.jsonl" % (r.d, o))) if x["kind"] == "restore"]
        r.res["restored"] = {"pre": "%d of %d" % (sum(bool(x["ok"]) for x in pre), len(pre)), "fixed": "%d of %d" % (sum(bool(x["ok"]) for x in rs), len(rs))}
        r.check(all_restorable_before_T1=pre and all(x["ok"] for x in pre), none_restorable_after=rs and not any(x["ok"] for x in rs))
    if fresh:
        return r.finish([p], bs)
    return r.conclude([p], bs)


def main():
    cmd, d = sys.argv[1], os.path.abspath(sys.argv[2])
    if cmd == "setup":
        return setup(d, "--baseline" in sys.argv)
    if cmd == "judge":
        r, _, bs = Run.load(d)
        return 0 if conclude(r, bs) else 1
    return 0 if go(Run(json.load(open(d + "/state.json")), d, "d07b")) else 1


if __name__ == "__main__":
    sys.exit(main())
