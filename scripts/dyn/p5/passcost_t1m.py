#!/usr/bin/env python3
"""Stage T1m of passcost.py again, on the same cluster: run.sh passcost_t1m.py --out DIR
In the first run only some collections of ret1m were marked retired: before the marker, the OSD walks the objects at
30 per second (osd_delete_sleep_ssd), and starts over at every restart. This waits until all are marked."""
import argparse, json, os, re, time
import passcost as p
from passcost import RUN, HOSTS, on, ev, e1, e2, sh, CEPH
ap = argparse.ArgumentParser(); ap.add_argument("--out", required=True); d = os.path.abspath(ap.parse_args().out)
os.makedirs(d)
assert e1.state_get("fsid") == sh([CEPH, "fsid"]).stdout.strip()
RUN.update(dir=d, experiment="P5-passcost-T1m", started=time.time(), live=[], offline=[], counts={})
while True:
    c = {}
    for h in HOSTS:
        for m in re.finditer(r"retired pool=7 pg=(\S+) osd=(\d+) .*? objects=(\d+) ", on(h, "grep -h 'replicavault: retired pool=7 ' /var/log/ceph/ceph-osd.*.log").stdout):
            c[m[1], m[2]] = int(m[3])
    if len(c) == 96:
        break
    if time.time() > RUN["started"] + 5400:
        raise RuntimeError("only %d of 96 collections are retired" % len(c))
    time.sleep(60)
RUN["retired"] = {"%s osd.%s" % k: v for k, v in c.items()}
ev("retired", collections=len(c), objects=sum(c.values()))
assert sum(c.values()) == 3600000, sum(c.values())
p.stage("T1m")
RUN["final_fsck"] = e2.fsck_all()
RUN["ended"] = time.time()
json.dump(RUN, open(d + "/run.json", "w"), indent=1)
ev("PASSCOSTDONE", clean=RUN["final_fsck"]["all_clean"], minutes=round((RUN["ended"] - RUN["started"]) / 60))
