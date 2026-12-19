#!/usr/bin/env python3
"""d04, d10, d11 and two questions of DYN_CRITERIA.md's report-only list, on images of
256 MiB in one dynamic pool. Report only: nothing here passes or fails, except that no
entry may leave before its fixed-mode expiry.

  py reports.py setup DIR [--baseline]
  py reports.py run DIR

Every image has its own writer, paced evenly over each bucket w; rates are shares of the
image's original data per w. With k = 30 and the floor at 0.1 %, an idle image triggers at
3 % per w.
  drip15, drip27   1.5 % and 2.7 % per w for one L (d04)
  poison           2.5 % per w for L, then everything at once (threshold then 75 %)
  ramp             2.5 % for 13 w, 10 % for 13 w, then everything at once (threshold 300 %)
  infl20/30/100    8 x inflated with new data, held for one L; then the original data is
                   overwritten at 20, 30 or 100 % per w (threshold about 24 % of it) (d10)
  copied           deep-copied; the copy encrypted, then the source removed (d11)
  moved            rbd migration; the target encrypted before the commit removes the source
  trimmed          one discard of half the image, as a guest's fstrim
  rotated          10 times: snapshot, overwrite 1 %, remove the snapshot"""
import threading
import small
from small import *

RATES = {"drip15": [(.015, 24)], "drip27": [(.027, 24)], "poison": [(.025, 25), (1, 1)],
         "ramp": [(.025, 13), (.10, 13), (1, 1)], "infl20": [(.20, 5)], "infl30": [(.30, 4)], "infl100": [(1, 1)]}
OTHERS = ["copied", "moved", "trimmed", "rotated"]


def setup(d, baseline):
    meta = require("rc-eval" if baseline else "dyn")
    os.makedirs(d)
    name = "er-" + time.strftime("%m%d%H%M")
    st = {"meta": meta, "baseline": baseline, "pools": {"er": {"name": name, "id": create_pool(name, 32), "images": {}}}}
    put_policy({st["pools"]["er"]["id"]: section(baseline, {})}, d, "setup")
    wait_clean()
    for i in list(RATES) + OTHERS:
        fill(st, "er", i)
        if i.startswith("infl"):
            rbd("resize", "--no-progress", "--size", "2G", "%s/%s" % (name, i))
            writes(name, i, [(o, k << 20, 1 << 20) for o in range(NOBJ, 8 * NOBJ) for k in range(4)])
    st["filled"] = time.time()
    early.save(st, d + "/state.json")


def paced(r, i, plan, out):
    """64 KiB blocks of the original data, round and round, evenly over each w"""
    n, log_ = NOBJ * 64, []
    k = 0
    for rate, buckets in plan:
        per = round(rate * n)
        for _ in range(buckets):
            t = time.time()
            ops = [((k + j) % n // 1 % NOBJ, ((k + j) % n // NOBJ) << 16, 1 << 16) for j in range(per)]
            k += per
            log_ += writes(r.name("er"), i, ops, rate=per * 65536 / (W * (.5 if rate >= 1 else .95)))
            time.sleep(max(0, t + W - time.time()))
    out[i] = log_


def others(r, out):
    n = r.name("er")
    spec = lambda i: "%s/%s" % (n, i)
    ev = {}

    def mark(k):
        ev[k] = time.time()
    mark("copy")
    rbd("deep", "cp", "--no-progress", spec("copied"), spec("copy"))
    r.st["pools"]["er"]["images"]["copy"] = prefix(spec("copy"))
    out["copy"] = writes(n, "copy", [(o, 0, 4 << 20) for o in range(NOBJ)])
    time.sleep(30)
    mark("source_removed")
    rbd("rm", "--no-progress", spec("copied"))
    mark("migrate")
    rbd("migration", "prepare", spec("moved"), spec("target"))
    r.st["pools"]["er"]["images"]["target"] = prefix(spec("target"))
    rbd("migration", "execute", "--no-progress", spec("target"))
    out["target"] = writes(n, "target", [(o, 0, 4 << 20) for o in range(NOBJ)])
    time.sleep(30)
    mark("migration_commit")
    rbd("migration", "commit", "--no-progress", spec("target"))
    cl = small._rados.Rados(conffile=CONF)
    cl.connect()
    with cl.open_ioctx(n) as io, small._rbd.Image(io, "trimmed") as im:
        mark("trim")
        im.discard(0, 128 << 20)
    for j in range(10):
        rbd("snap", "create", "--no-progress", spec("rotated") + "@s%d" % j)
        writes(n, "rotated", [(o, (j * 2) << 16, 1 << 16) for o in range(0, NOBJ, 2)])     # 2 MiB: 0.8 %
        if j:
            rbd("snap", "rm", "--no-progress", spec("rotated") + "@s%d" % (j - 1))
        time.sleep(60)
    mark("rotation_done")
    out["events"] = ev


def main():
    cmd, d = sys.argv[1], os.path.abspath(sys.argv[2])
    if cmd == "setup":
        return setup(d, "--baseline" in sys.argv)
    st = json.load(open(d + "/state.json"))
    while not st["baseline"] and time.time() < st["filled"] + L + CENSUS + W:
        time.sleep(60)
    r = Run(st, d, "reports")
    small.bucket_wait()
    start, out, err = time.time(), {}, []
    off = offsets()

    def go(f, *a):
        try:
            f(*a)
        except Exception as e:
            err.append(repr(e))
    plans = {i: [(x, 1) for x, _ in p] for i, p in RATES.items()} if r.base else RATES      # one w each there
    th = [threading.Thread(target=go, args=(paced, r, i, p, out)) for i, p in plans.items()] + \
         [threading.Thread(target=go, args=(others, r, out))]
    for t in th:
        t.start()
    for t in th:
        t.join()
    json.dump(out, open(r.d + "/writes.json", "w"))
    time.sleep(80)
    r.probe("end")
    wait_vt({o: early.clock(o)["vt_ns"] / NS + T1 + BOUND for o in osds()}, "the fixed windows")
    r.probe("fixed", fsck=True)
    r.res["errors"], r.res["images"] = err, {}
    for i, g in st["pools"]["er"]["images"].items():
        tr = {o: [t for t in r.trg("end", o, "er") if t["group"] == g] for o in osds()}
        first = [min(t["vt"] for t in v) - off[o] - start for o, v in tr.items() if v]
        names = {(o, x["oid"]) for o in osds() for x in items(lines(r.d, "fixed", o), r.pid("er")) if x["group"] == g}
        w = out.get(i, [])
        r.res["images"][i] = {"osds_triggered": sum(map(bool, tr.values())), "first_trigger_min": round(min(first) / 60, 1) if first else None,
                              "causes": sorted({v[0]["cause"] for v in tr.values() if v})[:6],
                              "written_MiB": sum(x[3] for x in w) >> 20, "last_write_min": round((w[-1][0] - start) / 60, 1) if w else None,
                              "objects_still_recoverable_after_fixed_windows": len({x for _, x in names})}
        log(i, json.dumps(r.res["images"][i])[:300])
    if out.get("events"):
        r.res["events_min"] = {k: round((v - start) / 60, 1) for k, v in out["events"].items()}
    r.check(no_errors=not err)
    return 0 if r.finish(["er"]) else 1


if __name__ == "__main__":
    sys.exit(main())
