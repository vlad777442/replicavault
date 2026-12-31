#!/usr/bin/env python3
"""Where do client writes wait while the reclaimer lists? After listcost.py, on the same frozen backlog.
  run.sh lockwait.py --a DIR_OF_A --out DIR
One 5-min write leg in the state `listing`, with uprobes on every exclusive rwlock request in the OSDs: waits of 2 ms and
more, by lock address, and the address of the meta collection's lock, which the listing thread takes shared."""
import argparse, json, os, re, statistics as st, time
import sweep as s, listcost as l
from sweep import RUN, HOSTS, NS, ev, on, sh

BT = """
uprobe:/lib/x86_64-linux-gnu/libc.so.6:pthread_rwlock_rdlock /comm == "rv_reclaim"/ { @shared[arg0] = count(); }
uprobe:/lib/x86_64-linux-gnu/libc.so.6:pthread_rwlock_wrlock /strncmp(comm, "tp_osd", 6) == 0/ { @t[tid] = nsecs; @l[tid] = arg0; }
uretprobe:/lib/x86_64-linux-gnu/libc.so.6:pthread_rwlock_wrlock /@t[tid]/ {
  $d = nsecs - @t[tid];
  if ($d >= 2000000) { printf("W %llu %llu %llx\\n", @t[tid], $d, @l[tid]); }
  @n = count(); delete(@t[tid]); delete(@l[tid]); }
interval:s:330 { exit(); }
END { print(@shared, 5); print(@n); clear(@shared); clear(@n); clear(@t); clear(@l); }
"""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--a", required=True)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    old = json.load(open(a.a + "/run.json"))
    d = os.path.abspath(a.out)
    os.makedirs(d)
    RUN.update(dir=d, experiment="P5-lockwait", args=vars(a), started=time.time(), ids=old["ids"], rate=old["rate"], legs=[])
    s.policy(bench_rbd=("5m 5m 0", True), bk=("5m 5m 0", True))
    e = s.Ev()
    l.conf(True)
    s.setting(0.1, s.SET[0.1])
    e.off = {h: s.mono(h) for h in HOSTS}
    t = time.time()
    e.wait("the first pass", lambda h: any(x[1] > t - 60 for x in e.P[h]))
    time.sleep(60)
    for h in HOSTS:
        sh(["ssh", "-o", "BatchMode=yes", "root@" + h, "cat > /root/lw.bt"], input=BT, quiet=True)
        on(h, "rm -f /root/lw.out; systemctl stop p5lw 2>/dev/null; systemd-run -q --unit=p5lw --collect sh -c 'BPFTRACE_MAX_MAP_KEYS=100000 bpftrace -B line /root/lw.bt > /root/lw.out 2>&1'")
    time.sleep(15)
    l.leg(e, "listing", "write")
    time.sleep(25)
    a_, b_ = RUN["legs"][0]["begin"], RUN["legs"][0]["end"]
    RUN["waits"] = {}
    for h in HOSTS:
        out = on(h, "cat /root/lw.out").stdout
        open("%s/lw-%s.txt" % (d, h), "w").write(out)
        sha = {int(x[0], 0) if x[0].startswith("0x") else int(x[0]): int(x[1]) for x in re.findall(r"@shared\[(\w+)\]: (\d+)", out)}
        top = max(sha, key=sha.get) if sha else 0
        W = [(int(f[1]) / NS + e.off[h], int(f[2]) / 1e6, int(f[3], 16)) for f in (x.split() for x in out.splitlines()) if len(f) == 4 and f[0] == "W"]
        W = [w for w in W if a_ <= w[0] < b_]
        ins = [w for w in W if any(x < w[0] + w[1] / 1e3 and y > w[0] for x, y, _ in e.S[h])]
        r = {"locks_shared_by_reclaimer": sorted(sha.values(), reverse=True)[:3], "waits_2ms": len(W), "during_a_scan": len(ins), "on_that_lock": sum(w[2] == top for w in W),
             "on_that_lock_during_a_scan": sum(w[2] == top for w in ins), "median_ms": W and st.median(w[1] for w in W), "max_ms": max([w[1] for w in W], default=0),
             "waited_s": sum(w[1] for w in W) / 1e3, "waited_on_that_lock_s": sum(w[1] for w in W if w[2] == top) / 1e3}
        RUN["waits"][h] = r
        ev("waits", host=h, **r)
    s.save()
    ev("LOCKWAITDONE")


if __name__ == "__main__":
    main()
