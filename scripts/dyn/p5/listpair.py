#!/usr/bin/env python3
"""Paced listing against no pass at all, side by side: the prototype of listpause.py, on the same frozen backlog, writes only.
  run.sh listpair.py --a DIR_OF_A --out DIR --bin PROTOTYPE_CEPH_OSD
Blocks none, paced, paced, none, each after a restart. none: two runs. paced: 128 names with 5, 10, 5 ms (then 5, 10, 5)."""
import argparse, json, os, statistics as st, time
import sweep as s, listcost as l, listpause as lp
from sweep import RUN, HOSTS, ev, on, p, sh


def main():
    ap = argparse.ArgumentParser()
    for x in ("--a", "--out", "--bin"):
        ap.add_argument(x, required=True)
    a = ap.parse_args()
    old = json.load(open(a.a + "/run.json"))
    d = os.path.abspath(a.out)
    os.makedirs(d)
    RUN.update(dir=d, experiment="P5-listpair", args=vars(a), started=time.time(), ids=old["ids"], rate=old["rate"], legs=[])
    # frozen, and with windows that no record of these runs reaches: with the option off a pass would start when one falls due
    s.policy(bench_rbd=("3650d 3650d 0", True), bk=("5m 5m 0", True))
    for h in HOSTS:
        on(h, "[ -e /root/ceph-osd.rp ] || exit 1; rm -f /run/rv-list")
        sh(["scp", "-q", a.bin, "root@%s:/root/ceph-osd.proto" % h])
    e, first = None, True
    try:
        for block in ("none", "paced", "paced", "none"):
            l.conf(block != "none")
            for h in HOSTS:
                on(h, "echo 128 5000 > /run/rv-list")
            if first:
                lp.install("/root/ceph-osd.proto")
                s.tracer(True)
                e, first = s.Ev(), False
            # A pass runs at every start, with the option off too. The tracer keeps running over the restart: attached
            # afterwards it would miss a pass that has begun, and that pass could reach into the first run.
            p.restart(HOSTS, drop=False)
            up = {h: float(on(h, "stat -c %Y /proc/$(pgrep -x ceph-osd)").stdout) for h in HOSTS}
            e.wait("the pass at start", lambda h: any(x[0] > up[h] - 1 for x in e.P[h]), 3600)
            ev("start passes", s={h: [round(x[1] - x[0]) for x in e.P[h] if x[0] > up[h] - 1] for h in HOSTS})
            time.sleep(45)
            for pause in (0, 0) if block == "none" else (5000, 10000, 5000):
                if pause:
                    for h in HOSTS:
                        on(h, "echo 128 %d > /run/rv-list.n; mv /run/rv-list.n /run/rv-list" % pause)
                    t = time.time()
                    e.wait("a pass with this pause", lambda h: any(x[0] > t for x in e.P[h]))
                l.leg(e, "pause%d" % pause if pause else "none", "write")
    finally:
        l.conf(True)
        lp.install("/root/ceph-osd.rp")
        for h in HOSTS:
            on(h, "rm -f /run/rv-list")
        s.tracer(True)
    RUN["ended"] = time.time()
    s.save()
    by = {}
    for x in RUN["legs"]:
        by.setdefault(x["state"], []).append(x["p99"])
    ev("LISTPAIRDONE", p99={k: [round(y, 1) for y in v] for k, v in by.items()}, ratio={k: round(st.mean(v) / st.mean(by["none"]), 2) for k, v in by.items()})


if __name__ == "__main__":
    main()
