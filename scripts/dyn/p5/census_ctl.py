#!/usr/bin/env python3
"""Phase 5, control for census.py: is a slow client during the census the census, or the third load
in a row? In census4m the census load of rounds 3 and 5 came right after two others, and nothing
like it ran without a census.   run.sh census_ctl.py --out DIR
On census4m's cluster as it stands: blocks of three loads with census.py's gaps, each block after a
rest of 20 min without load. Third load without a census: blocks 1, 3, 5; with one: blocks 2, 4."""
import json, os, sys, time
import census as c
import overhead as o
from overhead import RUN, ev, cj

d = os.path.abspath(sys.argv[sys.argv.index("--out") + 1])
os.makedirs(d)
RUN.update(dir=d, experiment="P5-census-control", smoke=False, started=time.time(), rounds=[])
base = json.load(open(os.path.dirname(d) + "/census4m/run.json"))
assert base["final_fsck"]["all_clean"] and c.e1.state_get("fsid") == o.sh([o.CEPH, "fsid"], quiet=True).stdout.strip()
ids = {p["pool_name"]: p["pool_id"] for p in cj("osd", "lspools")} if isinstance(cj("osd", "lspools")[0], dict) and "pool_name" in cj("osd", "lspools")[0] \
    else {p["poolname"]: p["poolnum"] for p in cj("osd", "lspools")}
dyn = {ids["census"]: "windows = 2h 2h 0\ngroup = rbd\n" + o.DYN}
c.policy({})
o.sampler(True)
time.sleep(30)
for b, third in enumerate(("fixed", "census", "fixed", "census", "fixed"), 1):
    time.sleep(1200)
    r = {"block": b, "third": third}
    for i in (1, 2):
        c.reclaimer_idle()
        r["load%d" % i] = c.settle_then(lambda: c.load(b, "ctl%d" % i, False))
    c.reclaimer_idle()
    if third == "fixed":
        time.sleep(30)                      # about what the policy change and the census start take
        r["load3"] = c.settle_then(lambda: c.load(b, "ctl3fixed", False))
    else:
        t = c.settle_then(lambda: (time.time(), c.policy(dyn))[0])
        while not all("start" in x for x in c.census_lines(t).values()):
            if time.time() > t + 180:
                raise RuntimeError("no census started")
            time.sleep(2)
        r["load3"] = c.load(b, "ctl3census", False)
        while not all("end" in x for x in c.census_lines(t).values()):
            if time.time() > t + 7200:
                raise RuntimeError("census not finished")
            time.sleep(5)
        x = r["census_log"] = c.census_lines(t)
        r["covered"] = all(y["start"] <= r["load3"]["t0"] and y["end"] >= r["load3"]["t1"] for y in x.values())
        c.policy({})
        time.sleep(45)
    RUN["rounds"].append(r)
    ev("block", b=b, third=third, covered=r.get("covered"), gaps=[round(r["load2"]["t0"] - r["load1"]["t1"]), round(r["load3"]["t0"] - r["load2"]["t1"])],
       iops=[round(r["load%d" % i]["iops"]) for i in (1, 2, 3)], p99=[round(r["load%d" % i]["lat"]["p99"], 1) for i in (1, 2, 3)])
o.sampler(False)
RUN["df"] = cj("osd", "df")
RUN["final_fsck"] = c.e2.fsck_all()
RUN["ended"] = time.time()
ev("CONTROLDONE", clean=RUN["final_fsck"]["all_clean"], minutes=round((RUN["ended"] - RUN["started"]) / 60))
