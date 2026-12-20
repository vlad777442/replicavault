#!/usr/bin/env python3
"""Background overwrites for d01/d02:  py bg.py DIR
DIR/bg.json: {"images": [[pool, image], ...], "extents": [[off, len], ...], "block": B,
              "per_w": blocks per image and w, "w": s}
Overwrites random whole blocks inside the images' file extents (so the ext4 in them stays
valid), evenly over time; no block twice in one round of w. Logs every write, after its
acknowledgement, to DIR/bg.log: "t0 t1 pool/image off len". An image named in DIR/pause
(one pool/image per line) is closed for good before the next round of writes; DIR/paused
then lists it. Stops when DIR/stop exists."""
import concurrent.futures as cf
import json, os, random, sys, time
import rados, rbd
d = sys.argv[1]
c = json.load(open(d + "/bg.json"))
bs, n, w = c["block"], c["per_w"], c["w"]
blocks = [o for off, ln in c["extents"] for o in range(-(-off // bs) * bs, off + ln - bs + 1, bs)]
cl = rados.Rados(conffile=os.environ["CEPH_CONF"]); cl.connect()
io, img = {}, {}
for p, i in c["images"]:
    io.setdefault(p, cl.open_ioctx(p))
    img[p + "/" + i] = rbd.Image(io[p], i)
lg = open(d + "/bg.log", "a", buffering=1)
rng = random.Random()
def names(f):
    try: return set(open(d + "/" + f).read().split())
    except FileNotFoundError: return set()
def put(k, off):
    t0 = time.time(); img[k].write(os.urandom(bs), off); return "%.3f %.3f %s %d %d\n" % (t0, time.time(), k, off, bs)
with cf.ThreadPoolExecutor(8) as ex:
    while not os.path.exists(d + "/stop"):
        start, pick = time.time(), {k: rng.sample(blocks, n) for k in img}
        for j in range(n):
            if os.path.exists(d + "/stop"): break
            skip = names("pause")
            for k in skip & set(img): img.pop(k).close()      # or `rbd rm` refuses: it has a watcher
            for line in ex.map(lambda k: put(k, pick[k][j]), list(img)): lg.write(line)
            open(d + "/paused.new", "w").write("\n".join(skip)); os.replace(d + "/paused.new", d + "/paused")
            time.sleep(max(0, start + (j + 1) * w / n - time.time()))
for i in img.values(): i.close()
