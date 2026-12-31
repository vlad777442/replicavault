#!/usr/bin/env python3
"""Does listing the vault slow clients? On the cluster of a stopped `sweep.py a`, with its frozen backlog.
  run.sh listcost.py --a DIR_OF_A --out DIR
Three states, each with the sweep's two workloads at its rates, 5 min each, slowest operation of every second logged:
  none      no pass at all (option off, rv_reclaim_interval one day)
  listing   the sweep's control: everything frozen, a pass a minute that only lists
  release   the sweep's release run at 0.1 s
in the order none, listing, release, listing, release, none. Scans come from the uprobes, as in the sweep."""
import argparse, json, os, statistics as st, time
import sweep as s
from sweep import o, p, RUN, HOSTS, NS, ev, on


def conf(passes, names=True):
    """names: with passes, whether the option is on"""
    for h in HOSTS:
        on(h, "sed -i 's/^rv_reclaim_interval = .*/rv_reclaim_interval = %d/; s/^rv_reclaim_names_first = .*/rv_reclaim_names_first = %s/' /etc/ceph/ceph.conf"
           % ((60, "true" if names else "false") if passes else (86400, "false")))


def leg(e, state, w):
    log = "%s/%s-%d-%s" % (RUN["dir"], state, len(RUN["legs"]), w)
    r = s.fio(w, 300, RUN["rate"][w], log=log)
    time.sleep(8)               # a scan that began in the window ends
    e.poll()
    a, b = r["begin"], r["end"]
    sc = [(x, y) for h in HOSTS for x, y, _, _ in e.S[h] if y > a and x < b]
    sec = {}
    for l in open(log + "_lat.1.log"):
        f = l.split(",")
        k = int(f[0]) // 1000
        sec[k] = max(sec.get(k, 0), int(f[1]) / 1e6)
    inside = [v for k, v in sec.items() if any(x < k + 1 and y > k for x, y in sc)]
    outside = [v for k, v in sec.items() if not any(x < k + 2 and y > k - 1 for x, y in sc)]
    r.update(state=state, workload=w, scans=sc, scanning={h: e.scanning(h, a, b) for h in HOSTS}, elapsed={h: e.elapsed(h, a, b) for h in HOSTS}, released_s={h: e.released(h, a, b) / (b - a) for h in HOSTS},
             worst_in_scan=inside and st.median(inside), worst_outside=outside and st.median(outside), seconds=[len(inside), len(outside)])
    RUN["legs"].append(r)
    s.save()
    ev("leg", state=state, w=w, p50=round(r["p50"], 2), p99=round(r["p99"], 1), p999=round(r["p999"], 1), iops=round(r["iops"]),
       scanning=round(st.mean(r["scanning"].values()), 3), elapsed=round(st.mean(r["elapsed"].values()), 3), released=round(st.mean(r["released_s"].values())),
       worst_in_scan=inside and round(st.median(inside)), worst_outside=outside and round(st.median(outside)), seconds=r["seconds"])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--a", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--blocks", default="none listing,release listing,release none", help="oldlisting: everything frozen, option off")
    a = ap.parse_args()
    old = json.load(open(a.a + "/run.json"))
    d = os.path.abspath(a.out)
    os.makedirs(d)
    RUN.update(dir=d, experiment="P5-listcost", args=vars(a), started=time.time(), ids=old["ids"], rate=old["rate"], legs=[])
    s.policy(bench_rbd=("5m 5m 0", True), bk=("5m 5m 0", True))
    e = s.Ev()
    for block in [x.split(",") for x in a.blocks.split()]:
        conf(block[0] != "none", block[0] != "oldlisting")
        s.setting(0.1, s.SET[0.1])
        e.off = {h: s.mono(h) for h in HOSTS}
        t = time.time()
        if block[0] == "none":
            time.sleep(150)
        else:
            e.wait("the first pass", lambda h: any(x[1] > t - 60 for x in e.P[h]), limit=3600)
            time.sleep(60)
        for state in block:
            if state == "release":
                s.frozen(e, False)
            for w in ("write", "mix"):
                leg(e, state, w)
        if "release" in block:
            s.frozen(e, True)
    conf(True)
    for h in HOSTS:
        open("%s/trace-%s.txt" % (d, h), "w").write(on(h, "cat /root/rp.out").stdout)
    RUN["ended"] = time.time()
    s.save()
    ev("LISTCOSTDONE", minutes=round((RUN["ended"] - RUN["started"]) / 60))


if __name__ == "__main__":
    main()
