#!/usr/bin/env python3
"""d12: all 12 images of a pool encrypted at once, with the cap above (a) and at about a third
(b) of what is destroyed. Report only. The expectation is notes/dyn/d12-expectation.md.

  py d12.py setup DIR [--baseline]   the pools (a1..a3, b1..b3; baseline: a1), background writes
  py d12.py run DIR                  age, then one attack per pool, one after the other
  py d12.py judge DIR                judge again from the saved files (no cluster needed)
Per run: probes "<run>-pre" (scan) and "<run>-fixed" (scan, and every object of every image
restored from each OSD alone). After the last run: "incident", when every extension is over. No attack starts while DIR/hold exists."""
import concurrent.futures as cf
import random, threading
import rados as _rados, rbd as _rbd
from dynlib import *
import d0102

NIMG, NOBJ, OBJ = 12, 256, 4 << 20
SIZE = NOBJ * OBJ
INC = 7200                      # longer than DYN_CRITERIA's 60 min: the restores take long
MIB = 1 << 20
CAPS = {"a": "8G", "b": "1365M"}
CAPB = {"a": 8 << 30, "b": 1365 * MIB}
PACE = 600                      # s for the whole attack
STEP = 1 << 20


def setup(d, baseline):
    meta = require("rc-eval" if baseline else "dyn")
    os.makedirs(d)
    raw = "/data/dyn/raw-1g.img"
    if not os.path.exists(raw):
        with open(raw, "wb") as f:
            for _ in range(SIZE // MIB):
                f.write(os.urandom(MIB))
    st = {"meta": meta, "baseline": baseline, "pools": {}, "runs": ["a1"] if baseline else ["a1", "b1", "a2", "b2", "a3", "b3"]}
    sec = {}
    for r in st["runs"]:
        n = "d12%s-%s" % (r, time.strftime("%m%d%H%M"))
        st["pools"][r] = {"name": n, "id": create_pool(n), "images": {}}
        sec[st["pools"][r]["id"]] = {"windows": DYN["windows"]} if baseline else dict(DYN, incident="%dm" % (INC // 60), cap=CAPS[r[0]])
    st["policy_fixed"] = fixed_copy(put_policy(sec, d, "setup"))
    wait_clean()
    for r in st["runs"]:
        p = st["pools"][r]
        for i in range(NIMG):
            spec = "%s/i%02d" % (p["name"], i)
            rbd("import", "--no-progress", "--image-feature", "layering", raw, spec)
            p["images"]["i%02d" % i] = prefix(spec)
        log("filled", p["name"])
    st["filled"] = time.time()
    b = d + "/bg"
    os.makedirs(b)
    json.dump({"images": [[p["name"], i] for p in st["pools"].values() for i in p["images"]], "extents": [[0, SIZE]],
               "block": 256 << 10, "per_w": 20, "w": W}, open(b + "/bg.json", "w"))       # 0.5 % per w
    early.save(st, d + "/state.json")


def names(p):
    return ["%s.%016x" % (x, k) for x in p["images"].values() for k in range(NOBJ)]


def pause(d, p):
    cur = set(open(d + "/bg/pause").read().split()) if os.path.exists(d + "/bg/pause") else set()
    cur |= {p["name"] + "/" + i for i in p["images"]}
    open(d + "/bg/pause.new", "w").write("\n".join(sorted(cur)))
    os.replace(d + "/bg/pause.new", d + "/bg/pause")
    while not (os.path.exists(d + "/bg/paused") and cur <= set(open(d + "/bg/paused").read().split())):
        time.sleep(1)


def attack(p, out):
    """each image front to back: read 1 MiB, write 1 MiB of other bytes; logs the acks"""
    cl = _rados.Rados(conffile=CONF)
    cl.connect()
    lock, t0 = threading.Lock(), time.time()
    try:
        with cl.open_ioctx(p["name"]) as io, open(out, "w") as f:
            def one(i):
                key = int.from_bytes(os.urandom(STEP), "little")
                with _rbd.Image(io, i) as im:
                    for n, off in enumerate(range(0, SIZE, STEP)):
                        old = int.from_bytes(im.read(off, STEP), "little")
                        im.write((old ^ key).to_bytes(STEP, "little"), off)
                        t = time.time()
                        with lock:
                            f.write("%.3f %s %d %d\n" % (t, i, off, STEP))
                        time.sleep(max(0, t0 + (n + 1) * PACE / (SIZE // STEP) - t))
            with cf.ThreadPoolExecutor(NIMG) as ex:
                list(ex.map(one, p["images"]))
    finally:
        cl.shutdown()
    return t0, time.time()


def one_run(st, d, r):
    p = st["pools"][r]
    i = {"run": r, "began": time.time()}
    pause(d, p)
    paused = time.time()
    manifest(p["name"], names(p), "%s/before-%s.jsonl" % (d, r))
    wait_clean()
    time.sleep(max(0, (int(paused) // 60 + 2) * 60 - time.time()))
    if not st["baseline"]:
        t, i["bucket_spread_s"] = d0102.bucket_start()
        time.sleep(max(0, t - 8 - time.time()))
    s0 = stamp("%s/%s-s0.json" % (d, r))
    i["t0"], i["t1"] = attack(p, "%s/%s-writes.log" % (d, r))
    s1 = stamp("%s/%s-s1.json" % (d, r))
    log("%s: attack took %.0f s" % (r, i["t1"] - i["t0"]))
    off = {int(o): c["vt_ns"] / NS - (c["wall0"] + c["wall1"]) / 2 for o, c in s0["clocks"].items()}
    man, m, wall = list(map(json.loads, open("%s/before-%s.jsonl" % (d, r)))), Map(s0, p["name"]), int(i["t0"]) // 60 * 60

    def ls(o):
        return [dict({k: x[k] for k in ("name", "exists", "size", "sha256", "blocks")}, pg=m.pg(x["name"]),
                     start=wall + off[o] - 5) for x in man if o in m.holders(x["name"])]
    time.sleep(75)
    probe(r + "-pre", d)
    wait_vt({int(o): c["vt_ns"] / NS + T1 + BOUND + 120 for o, c in s1["clocks"].items()}, "the fixed windows and the release bound")
    probe(r + "-fixed", d, [("all", p["id"], ls)])
    i["log"] = cluster_log(i["began"])
    st.setdefault("done", {})[r] = i
    st["end_vt"] = {o: c["vt_ns"] / NS for o, c in s1["clocks"].items()}
    early.save(st, d + "/state.json")


def judge(d):
    st = json.load(open(d + "/state.json"))
    base = st["baseline"]
    tags = [r + x for r in st["runs"] for x in ("-pre", "-fixed")] + ([] if base else ["incident"])
    pids = [p["id"] for p in st["pools"].values()]
    res = {"scenario": "d12", "baseline": base, **st["meta"], "runs": {}}
    a = res["analysis"] = analyze(d, tags, pids, {t: st["policy_fixed"] for t in tags})
    for r in st["runs"]:
        p, i = st["pools"][r], st["done"][r]
        s0 = json.load(open("%s/%s-s0.json" % (d, r)))
        off = {int(o): c["vt_ns"] / NS - (c["wall0"] + c["wall1"]) / 2 for o, c in s0["clocks"].items()}
        m, O = Map(s0, p["name"]), sorted(off)
        ok = {}                                                  # object -> holders it restores from
        for o in O:
            for x in map(json.loads, open("%s/restore-%s-fixed-all-%d.jsonl" % (d, r, o))):
                if x["kind"] == "restore":
                    ok.setdefault(x["name"], set())
                    if x["ok"]:
                        ok[x["name"]].add(o)
        img = {}
        for k, x in p["images"].items():
            good = [n for n in range(NOBJ) if ok.get("%s.%016x" % (x, n))]
            pre = next((n for n in range(NOBJ) if n not in set(good)), NOBJ)
            img[k] = {"objects": len(good), "share": round(len(good) / NOBJ, 3), "prefix": pre,
                      "both_holders": sum(len(ok.get("%s.%016x" % (x, n), ())) == 2 for n in range(NOBJ)),
                      "restorable": "fully" if len(good) == NOBJ else "partly" if good else "not"}
        w = [(float(t), k, int(x), int(n)) for t, k, x, n in (l.split() for l in open("%s/%s-writes.log" % (d, r)))]
        assert sum(n for *_, n in w) == NIMG * SIZE
        per = {}
        for o in O:
            mine = [(t, n) for t, k, x, n in w if o in m.holders("%s.%016x" % (p["images"][k], x // OBJ))]
            tr = [parse_trigger(t) for t in dyn_state(lines(d, r + "-fixed", o), p["id"])[0]] if not base else []
            q = per[o] = {"destroyed": sum(n for _, n in mine), "groups_triggered": len({t["group"] for t in tr})}
            if tr:
                q["trigger_s"] = [round(f(t["vt"] for t in tr) - i["t0"] - off[o], 1) for f in (min, max)]
                ends = [b / NS for t in tr for _, b in t["granted"] if b]
                q["granting_ended_s"] = round(max(ends) - i["t0"] - off[o], 1) if ends else None
                q["still_open"] = sum(b is None for t in tr for _, b in t["granted"])
                q["capped_without_grant"] = sum(not t["granted"] for t in tr)
                if ends:      # by the client's log: what was gone at the close, and with the rest of that epoch
                    e = max(ends) - off[o]
                    q["destroyed_at_close"] = sum(n for t, n in mine if t <= e)
                    q["destroyed_to_epoch_end"] = sum(n for t, n in mine if t < (int(e) // 60 + 1) * 60)
                    q["held_from_s"] = sorted({round(int(z) / NS - i["t0"] - off[o]) for t in tr
                                               for z in re.findall(r" held=(\d+)", t["value"].split(" cause=")[0])})
        warn = {}
        for l in i["log"]:
            z = re.search(r"\((osd\.\d+)\).*pool %d reached its cap: (\d+) of (\d+)" % p["id"], l)
            if z:
                warn.setdefault(z[1], []).append([int(z[2]), int(z[3])])
        c = collections.Counter(x["restorable"] for x in img.values())
        res["runs"][r] = {"cap": None if base else CAPB[r[0]], "attack_s": round(i["t1"] - i["t0"], 1), "bucket_spread_s": i.get("bucket_spread_s"),
                          "images": img, "fully": c["fully"], "partly": c["partly"], "not": c["not"],
                          "share_min_max": [min(x["share"] for x in img.values()), max(x["share"] for x in img.values())],
                          "osds": per, "cap_warnings": warn}
        log(r, "fully %d, partly %d, not %d; objects per image %s to %s" % (c["fully"], c["partly"], c["not"], *res["runs"][r]["share_min_max"]))
    fs = [json.load(open("%s/probe-%s-%d.json" % (d, tags[-1], o))).get("fsck_rc") for o in O]
    res["checks"] = {"no_fixed_mode_early": a["fixed_mode_early"] == 0, "covered_kept": a["covered_gone_early"] == 0,
                     "covered_released_in_bound": a["covered_late"] == 0, "others_released_in_bound": a["uncovered_late"] == 0,
                     "fsck_clean": fs == [0] * len(O)}
    res["pass"] = all(res["checks"].values())
    early.save(res, d + "/result.json")
    log("d12 checks", "PASS" if res["pass"] else "FAIL", json.dumps(res["checks"]))
    return res["pass"]


def main():
    cmd, d = sys.argv[1], os.path.abspath(sys.argv[2])
    if cmd == "setup":
        return setup(d, "--baseline" in sys.argv)
    if cmd == "judge":
        return 0 if judge(d) else 1
    st = json.load(open(d + "/state.json"))
    require("rc-eval" if st["baseline"] else "dyn")
    bg = subprocess.Popen([sys.executable, HERE + "/bg.py", d + "/bg"], stderr=open(d + "/bg/err", "a"))
    try:
        ready = time.time() + 60 if st["baseline"] else st["filled"] + L + CENSUS + W
        while time.time() < ready:
            time.sleep(min(600, max(1, ready - time.time())))
        while os.path.exists(d + "/hold"):          # another scenario is using the aging time
            time.sleep(10)
        for r in st["runs"]:
            if r in st.get("done", {}):
                continue
            if bg.poll() is not None:
                raise RuntimeError("the background writer died: " + open(d + "/bg/err").read()[-300:])
            one_run(st, d, r)
    finally:
        open(d + "/bg/stop", "w").close()
        bg.wait()
    if not st["baseline"]:
        wait_vt({int(o): v + INC + BOUND + 120 for o, v in st["end_vt"].items()}, "the incident window and the release bound")
        probe("incident", d, fsck=True)
    else:
        for o in osds():      # the baseline ends with the restores: fsck on its own
            lib("kill_osd %d TERM" % o)
            q = run([B + "/bin/ceph-bluestore-tool", "fsck", "--path", "%s/dev/osd%d" % (B, o)], check=False)
            lib("restart_osd %d" % o)
            wait_clean()
            f = "%s/probe-a1-fixed-%d.json" % (d, o)
            early.save(dict(json.load(open(f)), fsck_rc=q.returncode), f)
    return 0 if judge(d) else 1


if __name__ == "__main__":
    sys.exit(main())
