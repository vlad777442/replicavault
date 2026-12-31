#!/usr/bin/env python3
"""A prototype, not the build under test: the names listing with other page sizes and with pauses between pages. On the same
frozen backlog as listcost.py.
  run.sh listpause.py --a DIR_OF_A --out DIR --bin PROTOTYPE_CEPH_OSD
The prototype reads "PAGE PAUSE_US" from /run/rv-list at each pass. The installed binary is put back at the end."""
import argparse, json, os, statistics as st, time
import sweep as s, listcost as l
from sweep import RUN, HOSTS, CEPH, ev, on, sh, p

BIN = "/opt/ceph/bin/ceph-osd"


def install(src):
    """replace the binary while its OSD is down"""
    s.tracer(False)
    p.restart(HOSTS, drop=False, before=lambda h, i: on(h, "cp %s %s.new && chmod 755 %s.new && mv -f %s.new $(readlink -f %s)" % (src, BIN, BIN, BIN, BIN)))


def main():
    ap = argparse.ArgumentParser()
    for x in ("--a", "--out", "--bin"):
        ap.add_argument(x, required=True)
    ap.add_argument("--plans", default="1024:0 1024:8000 128:1000 128:5000 1024:0")
    a = ap.parse_args()
    old = json.load(open(a.a + "/run.json"))
    d = os.path.abspath(a.out)
    os.makedirs(d)
    RUN.update(dir=d, experiment="P5-listpause", args=vars(a), started=time.time(), ids=old["ids"], rate=old["rate"], legs=[])
    s.policy(bench_rbd=("5m 5m 0", True), bk=("5m 5m 0", True))
    for h in HOSTS:
        on(h, "[ -e /root/ceph-osd.rp ] || cp -L %s /root/ceph-osd.rp; rm -f /run/rv-list" % BIN)
        sh(["scp", "-q", a.bin, "root@%s:/root/ceph-osd.proto" % h])
    l.conf(True)
    install("/root/ceph-osd.proto")
    try:
        s.SYMS = None               # the probes' symbols are looked up in node0's copy: the same names
        s.tracer(True)
        e = s.Ev()
        e.poll()
        t = time.time()
        e.wait("the first pass", lambda h: any(x[1] > t - 60 for x in e.P[h]))
        for page, pause in [map(int, x.split(":")) for x in a.plans.split()]:
            for h in HOSTS:
                on(h, "echo %d %d > /run/rv-list.n; mv /run/rv-list.n /run/rv-list" % (page, pause))
            t = time.time()
            e.wait("a pass with the new plan", lambda h: any(x[0] > t for x in e.P[h]))
            for w in ("write", "mix"):
                l.leg(e, "page%d-pause%d" % (page, pause), w)
                r = RUN["legs"][-1]
                ev("scan_s", median={h: round(st.median([y - x for x, y, _, _ in e.S[h] if x > t]), 1) for h in HOSTS})
    finally:
        install("/root/ceph-osd.rp")
        for h in HOSTS:
            on(h, "rm -f /run/rv-list; sha256sum %s" % BIN)
        s.tracer(True)
    RUN["ended"] = time.time()
    s.save()
    ev("LISTPAUSEDONE", minutes=round((RUN["ended"] - RUN["started"]) / 60))


if __name__ == "__main__":
    main()
