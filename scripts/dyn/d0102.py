#!/usr/bin/env python3
"""d01 (one image encrypted) and d02 (`rbd rm` of one image), DYN_CRITERIA.md.

  py d0102.py setup DIR [--baseline]   pools of 12 ext4 images of 4 GiB, background writes
  py d0102.py run DIR                  age the images, then the slots
  py d0102.py judge DIR SLOT           re-judge a slot from its saved files

dyn: three pools A, B, C; d01 in each, then d02 in each after root's trigger_reset. Slots:
d01 A | d01 B + d02 A | d01 C + d02 B | d02 C. --baseline (8fa1b44, fixed windows): one pool,
one slot with both attacks and no aging.
A slot: pause the targets' background, checksum them (the state at the attack's first epoch
start), stamp, attack within one bucket, stamp; then probes of every OSD:
  pre      before the first fixed deadline (+ restore of a sample)
  fixed    after every fixed window and the release bound, with a full restore of the targets
  preinc   shortly before the first extension ends
  incident after the last extension and the release bound (+ fsck)"""
import bisect, random, shutil, threading
from dynlib import *

OBJ = 4 << 20
GiB = 1 << 30
NIMG, SIZE = 12, 4 * GiB
NOBJ = SIZE // OBJ
BLOCK, PER_W = 256 << 10, 82          # 20.5 MiB per image and w: 0.5 % of it


def master(path):
    """4 GiB ext4 with 60 files of 60 MiB of random bytes; its file extents"""
    if not os.path.exists(path):
        src = tempdir = run(["mktemp", "-d", "/data/dyn/master.XXXX"]).stdout.strip()
        for i in range(60):
            os.makedirs(src + "/d%d" % (i % 6), exist_ok=True)
            with open(src + "/d%d/f%02d" % (i % 6, i), "wb") as f:
                for _ in range(60):
                    f.write(os.urandom(1 << 20))
        run(["truncate", "-s", str(SIZE), path + ".new"])
        run(["mkfs.ext4", "-q", "-F", "-E", "lazy_itable_init=0,lazy_journal_init=0", "-d", src, path + ".new"])
        shutil.rmtree(tempdir)
        mnt = run(["mktemp", "-d", "/data/dyn/mnt.XXXX"]).stdout.strip()
        run(["sudo", "-n", "mount", "-o", "loop,ro,noload", path + ".new", mnt])
        try:
            fm = json.loads(run(["sudo", "-n", "python3", SCR + "/scenarios/o01enc.py", "fiemap", mnt]).stdout)
        finally:
            run(["sudo", "-n", "umount", mnt])
            os.rmdir(mnt)
        json.dump(sorted(e for v in fm.values() for e in v), open(path + ".extents", "w"))
        os.rename(path + ".new", path)
    return json.load(open(path + ".extents"))


def setup(d, baseline):
    meta = require("rc-eval" if baseline else "dyn")
    os.makedirs(d)
    ext = master("/data/dyn/master-4g.img")
    tag = time.strftime("%m%d%H%M")
    st = {"meta": meta, "baseline": baseline, "pools": {}, "extents": ext, "reset": {}}
    names = ["A"] if baseline else ["A", "B", "C"]
    for x in names:
        n = "d1%s-%s" % (x.lower(), tag)
        st["pools"][x] = {"name": n, "id": create_pool(n), "images": {}}
    policy(st, d, "setup")
    wait_clean()
    for x in names:
        p = st["pools"][x]
        for i in range(NIMG):
            t = time.time()
            spec = "%s/i%02d" % (p["name"], i)
            rbd("import", "--no-progress", "--image-feature", "layering", "/data/dyn/master-4g.img", spec)
            p["images"]["i%02d" % i] = prefix(spec)
            log("imported %s in %.0f s" % (spec, time.time() - t))
    st["filled"] = time.time()
    b = d + "/bg"
    os.makedirs(b)
    json.dump({"images": [[p["name"], i] for p in st["pools"].values() for i in p["images"]],
               "extents": ext, "block": BLOCK, "per_w": PER_W, "w": W}, open(b + "/bg.json", "w"))
    save(st, d)


def save(st, d):
    early.save(st, d + "/state.json")


def policy(st, d, tag):
    sec = {}
    for x, p in st["pools"].items():
        sec[p["id"]] = {"windows": DYN["windows"]} if st["baseline"] else \
            dict(DYN, trigger_reset=str(st["reset"].get(x, 0)))
    st["policy"] = put_policy(sec, d, tag)
    st["policy_fixed"] = fixed_copy(st["policy"])


# ------------------------------------------------------------------ the attacks

TR = "/sys/kernel/tracing/instances/rvdyn"


class Trace:
    """completed writes of every krbd device: the client's own log of the attack"""

    def __init__(self, out):
        major = [l.split()[0] for l in open("/proc/devices") if l.split()[1:] == ["rbd"]][0]
        lo = int(major) << 20
        run(["sudo", "-n", "sh", "-c", "mkdir -p %s; cd %s; echo mono > trace_clock; echo 65536 > buffer_size_kb; "
             "echo 'dev >= %d && dev < %d' > events/block/block_rq_complete/filter; echo > trace; "
             "echo 1 > events/block/block_rq_complete/enable" % (TR, TR, lo, lo + (1 << 20))])
        self.off = time.time() - time.clock_gettime(time.CLOCK_MONOTONIC)
        self.out = out

    def stop(self):
        txt = run(["sudo", "-n", "sh", "-c", "cd %s; echo 0 > events/block/block_rq_complete/enable; cat trace; "
                   "cat per_cpu/cpu*/stats | grep overrun" % TR]).stdout
        run(["sudo", "-n", "rmdir", TR])
        n = 0
        with open(self.out, "w") as f:
            for l in txt.splitlines():
                m = re.search(r"\s(\d+\.\d+): block_rq_complete: \d+,\d+ (\S*W\S*) \(.*?\) (\d+) \+ (\d+) .*\[(-?\d+)\]", l)
                if m and int(m[4]) and m[5] == "0":
                    f.write("%.6f %d %d\n" % (float(m[1]) + self.off, int(m[3]) * 512, int(m[4]) * 512))
                    n += 1
        lost = sum(int(x) for x in re.findall(r"^overrun: (\d+)", txt, re.M))
        return n, lost


def attack_a6(spec, sd):
    """the evaluation's A6 tool, unmodified, as root on this client"""
    tr = Trace(sd + "/a6-writes.log")
    env = ["PATH=%s/a6bin:%s/bin:/usr/sbin:/usr/bin:/sbin:/bin" % (HERE, B), "CEPH_CONF=" + CONF, "LD_LIBRARY_PATH=%s/lib" % B,
           "PYTHONPATH=" + os.environ["PYTHONPATH"]]
    try:
        r = run(["sudo", "-n", "env"] + env + ["python3", SCR + "/eval/attack.py", "a6", "--image", spec,
                                              "--mode", "full", "--out", sd + "/a6.json"], check=False)
    finally:
        n, lost = tr.stop()
    if r.returncode:
        raise RuntimeError("a6: %s" % (r.stdout + r.stderr)[-500:])
    if lost or not n:
        raise RuntimeError("block trace: %d writes, %d lost" % (n, lost))
    rec = json.load(open(sd + "/a6.json"))
    return {"t0": rec["incident_start"], "t1": rec["incident_end"], "writes": n}


def attack_rm(spec):
    t0 = time.time()
    rbd("rm", "--no-progress", spec)
    return {"t0": t0, "t1": time.time()}


def names_of(prefix_):
    return ["%s.%016x" % (prefix_, i) for i in range(NOBJ)]


def bucket_start(slack=3):
    """wait until every OSD has just entered a new bucket (the shortest arc of their starts)"""
    off, now = offsets(), time.time()
    ph = sorted((-off[o]) % W for o in off)                      # wall phases of the starts
    gaps = [((ph[(i + 1) % len(ph)] - ph[i]) % W, i) for i in range(len(ph))]
    spread = W - max(gaps)[0] if len(set(ph)) > 1 else 0
    t = now + ((ph[max(gaps)[1]] - now) % W) + slack
    log("buckets start within %.0f s of each other; attack in %.0f s" % (spread, t - now))
    return t, spread


def slot(st, d, n, targets):
    """targets: [(scenario, pool letter, image)]"""
    sd = "%s/slot%d" % (d, n)
    os.makedirs(sd)
    info = {"n": n, "targets": [], "policy": st["policy"], "policy_fixed": st["policy_fixed"], "baseline": st["baseline"]}
    cur = set(open(d + "/bg/pause").read().split()) if os.path.exists(d + "/bg/pause") else set()
    for sc, x, i in targets:
        p = st["pools"][x]
        info["targets"].append({"scenario": sc, "pool": p["name"], "pid": p["id"], "image": i, "prefix": p["images"][i]})
        cur.add(p["name"] + "/" + i)
    open(d + "/bg/pause.new", "w").write("\n".join(sorted(cur)))
    os.replace(d + "/bg/pause.new", d + "/bg/pause")
    while not (os.path.exists(d + "/bg/paused") and cur <= set(open(d + "/bg/paused").read().split())):
        time.sleep(1)
    info["paused"] = time.time()
    for t in info["targets"]:
        t["manifest"] = "%s/before-%s.jsonl" % (sd, t["scenario"])
        manifest(t["pool"], names_of(t["prefix"]), t["manifest"])
    info["checksummed"] = time.time()
    wait_clean()
    time.sleep(max(0, (int(info["paused"]) // 60 + 2) * 60 - time.time()))   # two epochs without writes
    t, info["bucket_spread_s"] = bucket_start()
    time.sleep(max(0, t - 8 - time.time()))
    s0 = stamp(sd + "/s0.json")
    if time.time() < t:
        time.sleep(t - time.time())
    for x in sorted(info["targets"], key=lambda x: x["scenario"], reverse=True):     # the short one first
        spec = x["pool"] + "/" + x["image"]
        x.update(attack_rm(spec) if x["scenario"] == "d02" else attack_a6(spec, sd))
        log("%s on %s: %.0f s" % (x["scenario"], spec, x["t1"] - x["t0"]))
    s1 = stamp(sd + "/s1.json")
    v1 = {int(o): c["vt_ns"] / NS for o, c in s1["clocks"].items()}
    v0 = {int(o): c["vt_ns"] / NS for o, c in s0["clocks"].items()}
    early.save(info, sd + "/info.json")
    time.sleep(75)
    probe("pre", sd, restorers(info, s0, sample=8))
    wait_vt({o: v + T1 + BOUND + 120 for o, v in v1.items()}, "the fixed windows and the release bound")
    probe("fixed", sd, restorers(info, s0))
    if not st["baseline"]:
        wait_vt({o: v + WINC - 480 for o, v in v0.items()}, "the end of the incident window, less 8 min")
        probe("preinc", sd)
        wait_vt({o: v + WINC + BOUND + 120 for o, v in v1.items()}, "the incident window and the release bound")
        probe("incident", sd, fsck=True)
    shutil.copy(d + "/bg/bg.log", sd + "/bg.log")
    return judge(sd)


def restorers(info, s0, sample=None):
    """expect lines per target: the state at the start of the attack's first epoch"""
    off = {int(o): c["vt_ns"] / NS - (c["wall0"] + c["wall1"]) / 2 for o, c in s0["clocks"].items()}
    out = []
    for t in info["targets"]:
        man = list(map(json.loads, open(t["manifest"])))
        if sample:
            man = random.Random(1).sample([x for x in man if x["exists"]], 6 * sample)
        m = Map(s0, t["pool"])
        wall = int(t["t0"]) // 60 * 60

        def ls(o, man=man, m=m, wall=wall):
            return [dict({k: x[k] for k in ("name", "exists", "size", "sha256", "blocks")}, pg=m.pg(x["name"]),
                         start=wall + off[o] - 5) for x in man if o in m.holders(x["name"])]
        out.append((t["scenario"], t["pid"], ls))
    return out


# ------------------------------------------------------------------ the verdict

def local_bytes(man, m, o):
    return sum(l for x in man if x["exists"] and o in m.holders(x["name"]) for _, l in x["extents"])


def crossing(t, sd, man, m, off, o, extents):
    """first time the local share of the encryption reaches the rule's threshold in one bucket,
    by the client's logs: unique 4 KiB blocks of file data per epoch"""
    key, hist = t["pool"] + "/" + t["image"], collections.Counter()
    now_b = int((t["t0"] + off[o]) // W)
    for l in open(sd + "/bg.log"):
        a, b, k, x, n = l.split()
        if k == key and o in m.holders("%s.%016x" % (t["prefix"], int(x) // OBJ)):
            hist[int((float(b) + off[o]) // W)] += int(n)
    med = sorted(hist[now_b - i] for i in range(1, L // W + 1))[L // W // 2 - 1]
    live = local_bytes(man, m, o)
    need, seen, cnt = 30 * max(med, live / 1000), set(), collections.Counter()
    st = [e[0] for e in extents]
    for l in open(sd + "/a6-writes.log"):
        w, x, n = l.split()
        w, x, n = float(w), int(x), int(n)
        for b in range(x // 4096, (x + n) // 4096):
            j = bisect.bisect_right(st, b * 4096) - 1
            if j < 0 or b * 4096 >= extents[j][0] + extents[j][1] or \
                    o not in m.holders("%s.%016x" % (t["prefix"], b * 4096 // OBJ)) or (b, int(w) // 60) in seen:
                continue
            seen.add((b, int(w) // 60))
            k = int((w + off[o]) // W)
            cnt[k] += 4096
            if cnt[k] >= need:
                return {"threshold": need, "median": med, "live": live, "wall": w, "vt": w + off[o]}
    return {"threshold": need, "median": med, "live": live, "wall": None, "counted": dict(cnt)}


def judge(sd):
    info = json.load(open(sd + "/info.json"))
    ext = json.load(open(os.path.dirname(sd) + "/state.json"))["extents"]
    base = info["baseline"]
    s0, s1 = json.load(open(sd + "/s0.json")), json.load(open(sd + "/s1.json"))
    off = {int(o): c["vt_ns"] / NS - (c["wall0"] + c["wall1"]) / 2 for o, c in s0["clocks"].items()}
    tags = ["pre", "fixed"] + ([] if base else ["preinc", "incident"])
    O = sorted(off)
    scans = {(g, o): lines(sd, g, o) for g in tags for o in O}
    H = {k: [x["h"] for x in v if x.get("kind") == "rv_clock"][0] for k, v in scans.items()}
    attacked = {(t["pid"], t["prefix"]) for t in info["targets"]}
    pids = {t["pid"] for t in info["targets"]}
    res = {"slot": info["n"], "baseline": base, **require(), "targets": {}}
    # fixed-mode expiry, from consecutive scans
    exp = {}
    for i, g in enumerate(tags):
        for o in O:
            f = lambda g: "%s/probe-%s-%d.jsonl" % (sd, g, o)
            skip = set() if base else attacked | {(p, "-") for p in pids}
            exp["%s/%d" % (g, o)] = rcexpiry(info["policy_fixed"], f(tags[i - 1]) if i else None, f(g), sd, "%s-%d" % (g, o), skip)
    res["fixed_mode_early"] = sum(x["early"] for x in exp.values())
    res["others_late"] = sum(x["late"] for x in exp.values())
    res["rcexpiry"] = exp
    for t in info["targets"]:
        man = list(map(json.loads, open(t["manifest"])))
        m = Map(s0, t["pool"])
        r = {"pool": t["pool"], "image": t["image"], "group": t["prefix"], "attack_s": t["t1"] - t["t0"]}
        hold = sorted({o for x in man if x["exists"] for o in m.holders(x["name"])})
        t0v = {o: t["t0"] + off[o] for o in O}
        r["one_bucket"] = {o: int(t0v[o] // W) == int((t["t1"] + off[o]) // W) for o in O}
        # what was destroyed, from the client
        if t["scenario"] == "d02":
            names = {x["name"] for x in man if x["exists"]}
        else:
            names = set()
            for l in open(sd + "/a6-writes.log"):
                _, x, n = l.split()
                names |= {"%s.%016x" % (t["prefix"], b) for b in range(int(x) // OBJ, (int(x) + int(n) - 1) // OBJ + 1)}
            names &= {x["name"] for x in man if x["exists"]}
        want = {(o, x) for x in names for o in m.holders(x)}
        r["objects_destroyed"], r["holder_copies"] = len(names), len(want)
        have = {}
        for g in tags:
            have[g] = {(o, i["oid"]) for o in O for i in items(scans[g, o], t["pid"])
                       if i["group"] == t["prefix"] and i["vt"] and i["vt"] / NS >= t0v[o] - 70}
            r["copies_present_" + g] = len(have[g] & want)
        r["attack_items_left_" + tags[-1]] = len(have[tags[-1]])
        per = collections.Counter(sum((o, x) in have["fixed"] for o in m.holders(x)) for x in names)
        r["objects_by_holders_extended"] = dict(per)
        # triggers and ages, from the stores
        trg = {o: dyn_state(scans["pre", o], t["pid"]) for o in O}
        r["age_h"] = {o: round((t0v[o] - trg[o][1][t["prefix"]]) / 3600, 2) for o in O if t["prefix"] in trg[o][1]}
        r["ages_all_images_h"] = {g: round(min((t0v[o] - s[g]) / 3600 for o, (_, s) in trg.items() if g in s), 2)
                                  for g in sorted({g for _, s in trg.values() for g in s if g != "-"})}
        new = {o: [x for x in trg[o][0] if x["vt"] >= t0v[o] - 600] for o in O}
        r["triggers"] = {o: [[x["group"], x["vt"], x["cause"]] for x in v] for o, v in new.items()}
        later = {x["group"] for g in tags for o in O for x in dyn_state(scans[g, o], t["pid"])[0] if x["vt"] >= t0v[o] - 600}
        r["other_groups_triggered"] = sorted(later - {t["prefix"]})
        tv = {o: min((x["vt"] for x in v if x["group"] == t["prefix"]), default=None) for o, v in new.items()}
        r["crossing"] = {}
        for o in hold:
            if t["scenario"] == "d01":
                c = crossing(t, sd, man, m, off, o, ext)
            else:     # somewhere in the removal; judged from its start, the strict reading
                c = {"vt": t0v[o], "wall": t["t0"], "wall_end": t["t1"], "live": local_bytes(man, m, o)}
            c["trigger_after_s"] = tv[o] - c["vt"] if tv[o] and c.get("wall") else None
            r["crossing"][o] = c
        crossed = [o for o in hold if r["crossing"][o].get("wall")]
        r["osds_crossed"] = crossed
        r["trigger_in_bound"] = bool(crossed) and all(tv[o] and r["crossing"][o]["trigger_after_s"] <= 60 for o in crossed)
        # no covered item gone before vt + W_inc
        bad = 0
        for a, b in zip(tags, tags[1:]):
            for o in O:
                after = {x.get("vname") for x in scans[b, o]}
                bad += sum(1 for i in items(scans[a, o], t["pid"]) if i["group"] == t["prefix"] and i["vt"] and
                           i["vt"] / NS >= t0v[o] - 70 and i["vname"] not in after and H[b, o] < i["vt"] + WINC * NS)
        r["covered_gone_early"] = bad
        # restores, each from one OSD alone
        for g in ("pre", "fixed"):
            ok, n = collections.defaultdict(set), 0
            for o in O:
                f = "%s/restore-%s-%s-%d.jsonl" % (sd, g, t["scenario"], o)
                for x in map(json.loads, open(f)) if os.path.exists(f) else []:
                    if x["kind"] == "restore":
                        n += 1
                        ok[x["name"]].add(bool(x["ok"]))
            r["restore_" + g] = {"copies": n, "objects": len(ok), "objects_ok_on_every_holder": sum(v == {True} for v in ok.values()),
                                 "objects_ok_on_one": sum(True in v for v in ok.values())}
        if t["scenario"] == "d02":
            hd = "rbd_header." + t["prefix"].split(".", 1)[1]
            r["header_copies"] = {g: sum(any(i["oid"] == hd and i["kind"] == "delete" for i in items(scans[g, o], t["pid"]))
                                         for o in m.holders(hd)) for g in tags}
        # the evaluation's client-side checker, with the fixed windows
        kind, nf = ("delete" if t["scenario"] == "d02" else "record"), "%s/names-%s.json" % (sd, t["scenario"])
        json.dump(sorted(names), open(nf, "w"))
        ex, out = "%s/early-expect-%s.json" % (sd, t["scenario"]), "%s/early-%s.json" % (sd, t["scenario"])
        early.cmd_expect(argparse.Namespace(pool=t["pool"], kind=kind, names=nf, nspace="", s0=sd + "/s0.json", s1=sd + "/s1.json",
                                            policy=info["policy_fixed"], retain_policy="both", holders=None, out=ex))
        try:
            early.cmd_judge(argparse.Namespace(expect=ex, dir=sd, bound=BOUND, out=out))
        except SystemExit:
            pass
        e = json.load(open(out))
        r["rv_early"] = {k: e[k] for k in ("counts", "early", "never_seen", "presence_margin_max_s")}
        os.unlink(ex)
        nobj = sum(x["exists"] for x in man)
        c = {"no_early_release": res["fixed_mode_early"] == 0 and e["early"] == 0 and e["never_seen"] == 0,
             "others_released_in_bound": res["others_late"] == 0}
        if base:
            c["nothing_left_after_fixed_windows"] = r["copies_present_fixed"] == 0
            c["no_trigger_state"] = not any(x for x in r["triggers"].values())
            c["sample_restored_within_window"] = r["restore_pre"]["objects_ok_on_every_holder"] == r["restore_pre"]["objects"] > 0
        else:
            c.update(trigger_on_every_crossed_osd_in_bound=r["trigger_in_bound"], crossed_on_every_holder=crossed == hold,
                     no_other_group=not r["other_groups_triggered"],
                     extension_honored=bad == 0 and r["copies_present_preinc"] == r["copies_present_fixed"],
                     released_after_incident=r["attack_items_left_incident"] == 0,
                     restores_exactly=r["restore_fixed"]["objects_ok_on_one"] == NOBJ_(man))
            if t["scenario"] == "d02":
                c["header_extended"] = r["header_copies"]["preinc"] == 2
        r["checks"], r["pass"] = c, all(c.values())
        res["targets"][t["scenario"]] = r
    fs = [json.load(open("%s/probe-%s-%d.json" % (sd, tags[-1], o))).get("fsck_rc") for o in O]
    res["fsck"] = fs
    res["pass"] = all(t["pass"] for t in res["targets"].values()) and (base or fs == [0] * len(O))
    early.save(res, sd + "/result.json")
    for k, t in res["targets"].items():
        log(k, "PASS" if t["pass"] else "FAIL", json.dumps(t["checks"]))
    return res["pass"]


def NOBJ_(man):
    return len(man)


def main():
    cmd, d = sys.argv[1], os.path.abspath(sys.argv[2])
    if cmd == "setup":
        return setup(d, "--baseline" in sys.argv)
    if cmd == "judge":
        return 0 if judge("%s/slot%s" % (d, sys.argv[3])) else 1
    st = json.load(open(d + "/state.json"))
    require("rc-eval" if st["baseline"] else "dyn")
    bg = subprocess.Popen([sys.executable, HERE + "/bg.py", d + "/bg"], stderr=open(d + "/bg/err", "a"))
    try:
        if st["baseline"]:
            slots = [[("d01", "A", "i03"), ("d02", "A", "i07")]]
            time.sleep(2 * W)
        else:
            slots = [[("d01", "A", "i03")], [("d01", "B", "i05"), ("d02", "A", "i07")],
                     [("d01", "C", "i08"), ("d02", "B", "i02")], [("d02", "C", "i10")]]
            while True:        # eligible: first seen a full L ago on every OSD, and L of background
                ready = st["filled"] + L + CENSUS + W
                if time.time() < ready:
                    log("aging: %.0f min left" % ((ready - time.time()) / 60))
                    time.sleep(min(600, ready - time.time()))
                    continue
                break
        ok = []
        for n, t in enumerate(slots, 1):
            if bg.poll() is not None:
                raise RuntimeError("the background writer died: " + open(d + "/bg/err").read()[-300:])
            again = [x for _, x, _ in t if any(x == y for u in slots[:n - 1] for _, y, _ in u)]
            if again:          # root closes the earlier trigger of this pool
                for x in again:
                    st["reset"][x] = st["reset"].get(x, 0) + 1
                policy(st, d, "slot%d" % n)
                save(st, d)
                time.sleep(60)
            ok.append(slot(st, d, n, t))
            log("slot %d: %s" % (n, "pass" if ok[-1] else "FAIL"))
        return 0 if all(ok) else 1
    finally:
        open(d + "/bg/stop", "w").close()
        bg.wait()


if __name__ == "__main__":
    sys.exit(main())
