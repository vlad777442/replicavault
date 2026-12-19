#!/usr/bin/env python3
"""d03: false triggers on a replayed Alibaba slice. Report only.

  py d03.py setup DIR ELIGIBLE       ELIGIBLE: 144m (L), 0, or baseline
  py d03.py run DIR [HOURS]

Trace: /data/traces/v<id>.bin, the simulator's blksplit records (t s, first 4 KiB block,
blocks; little-endian uint32). Volumes: chosen by a fixed rule before any run (notes/dyn/LOG.md).
Time is compressed 10 times, so that the trace's hour is one w (6 min), as in the rule's
defaults; L is then one day of trace, not three.
Old images: every block the volume writes in the replayed days exists before the replay.
They age for L, idle, as the rule requires. Young images: the same volumes again, created
one by one during the run: an install-like sequential write of the same blocks, then the
same replay from its start. A trigger on any of them is a false one: nothing is attacked."""
import concurrent.futures as cf, struct
import small
from small import *

VOLS, SPEED = [307, 349, 389, 417, 457, 527, 616, 652], 10
DAYS = 4


def trace(v):
    b = open("/data/traces/v%d.bin" % v, "rb").read()
    return [x for x in struct.iter_unpack("<III", b) if x[0] < DAYS * 86400]


class Vol:
    """the trace's blocks, packed into the fewest 4 MiB objects that keep their neighbours"""

    def __init__(self, v):
        self.v, self.ops = v, trace(v)
        chunks = sorted({c for _, b, n in self.ops for c in range(b // 1024, (b + n - 1) // 1024 + 1)})
        self.map = {c: i for i, c in enumerate(chunks)}       # 4 MiB chunk of the volume -> object
        self.size = len(chunks) * OBJ
        self.used = collections.defaultdict(set)
        for _, b, n in self.ops:
            for x in range(b, b + n):
                self.used[self.map[x // 1024]].add(x % 1024)

    def extents(self):
        for o in sorted(self.used):
            s = sorted(self.used[o])
            i = 0
            while i < len(s):
                j = i
                while j + 1 < len(s) and s[j + 1] == s[j] + 1:
                    j += 1
                yield o * OBJ + s[i] * 4096, (j - i + 1) * 4096
                i = j + 1

    def pieces(self, b, n):
        while n:
            k = min(n, 1024 - b % 1024)
            yield self.map[b // 1024] * OBJ + b % 1024 * 4096, k * 4096
            b, n = b + k, n - k


def make(io, vol, name):
    small._rbd.RBD().create(io, name, vol.size, old_format=False, features=small._rbd.RBD_FEATURE_LAYERING)
    with small._rbd.Image(io, name) as im:
        for off, n in vol.extents():
            im.write(os.urandom(n), off)


def setup(d, eligible):
    base = eligible == "baseline"                  # 8fa1b44, fixed windows: the replayer's check
    meta = require("rc-eval" if base else "dyn")
    os.makedirs(d)
    name = "e3-" + time.strftime("%m%d%H%M")
    st = {"meta": meta, "baseline": base, "eligible": eligible, "pools": {"e3": {"name": name, "id": create_pool(name, 32), "images": {}}}}
    put_policy({st["pools"]["e3"]["id"]: section(base, {} if base else {"eligible_after": eligible})}, d, "setup")
    wait_clean()
    cl = small._rados.Rados(conffile=CONF)
    cl.connect()
    with cl.open_ioctx(name) as io:
        for v in VOLS:
            vol = Vol(v)
            make(io, vol, "old%d" % v)
            st["pools"]["e3"]["images"]["old%d" % v] = prefix("%s/old%d" % (name, v))
            log("old%d: %.2f GiB" % (v, vol.size / 2**30))
    st["filled"] = time.time()
    early.save(st, d + "/state.json")


def replay(r, vol, name, young, hours, stats):
    cl = small._rados.Rados(conffile=CONF)
    cl.connect()
    with cl.open_ioctx(r.name("e3")) as io:
        t = time.time()
        if young:
            make(io, vol, name)
            r.st["pools"]["e3"]["images"][name] = prefix("%s/%s" % (r.name("e3"), name))
        base, n, late = time.time(), 0, 0.0
        with small._rbd.Image(io, name) as im, cf.ThreadPoolExecutor(4) as ex:
            for sec, group in __import__("itertools").groupby(vol.ops, key=lambda x: x[0]):
                at = base + sec / SPEED
                if at - t > hours * 3600:
                    break
                time.sleep(max(0, at - time.time()))
                late = max(late, time.time() - at)
                ps = {p for _, b, k in group for p in vol.pieces(b, k)}        # ties within a second: once
                list(ex.map(lambda p: im.write(os.urandom(p[1]), p[0]), ps))
                n += sum(p[1] for p in ps)
        stats[name] = {"created": t, "replay_from": base, "until": time.time(), "written_GiB": n / 2**30, "behind_max_s": late}


def main():
    cmd, d = sys.argv[1], os.path.abspath(sys.argv[2])
    if cmd == "setup":
        return setup(d, sys.argv[3])
    hours = float(sys.argv[3]) if len(sys.argv) > 3 else 9.6
    st = json.load(open(d + "/state.json"))
    while not st["baseline"] and time.time() < st["filled"] + L + CENSUS + W:
        time.sleep(60)
    r, stats, err = Run(st, d, "d03"), {}, []
    vols = {v: Vol(v) for v in VOLS}
    start, off = time.time(), offsets()

    def go(v, name, young, delay):
        try:
            time.sleep(delay)
            replay(r, vols[v], name, young, hours - delay / 3600, stats)
        except Exception as e:
            err.append("%s: %r" % (name, e))
    th = [threading.Thread(target=go, args=(v, "old%d" % v, False, 0)) for v in VOLS] + \
         [threading.Thread(target=go, args=(v, "young%d" % v, True, 600 * (k + 1))) for k, v in enumerate(VOLS)]
    for t in th:
        t.start()
    for t in th:
        t.join()
    time.sleep(30)
    r.probe("end", fsck=True)
    r.res.update(eligible_after=st["eligible"], hours=hours, errors=err, replay=stats, images={})
    for i, g in st["pools"]["e3"]["images"].items():
        fired = []
        for o in osds():
            for t in r.trg("end", o, "e3"):
                if t["group"] == g:
                    fired.append({"osd": o, "min_after_creation_or_start": round((t["vt"] - off[o] - stats.get(i, {}).get("created", start)) / 60, 1),
                                  "cause": t["cause"]})
        r.res["images"][i] = {"osds_triggered": len({f["osd"] for f in fired}), "triggers": fired}
    for k in ("old", "young"):
        x = [v["osds_triggered"] for i, v in r.res["images"].items() if i.startswith(k)]
        r.res[k + "_images_with_a_false_trigger"] = "%d of %d" % (sum(map(bool, x)), len(x))
        log(k, r.res[k + "_images_with_a_false_trigger"])
    r.check(no_errors=not err)
    return 0 if r.finish(["e3"]) else 1


if __name__ == "__main__":
    sys.exit(main())
