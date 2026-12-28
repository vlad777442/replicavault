#!/usr/bin/env python3
"""On an OSD host: every second, CPU seconds used so far by ceph-osd and by its reclaimer thread
(which also runs the census), and its RSS. One JSON line each, to argv[1]."""
import json, os, sys, time
HZ = os.sysconf("SC_CLK_TCK")
def stat(p):
    f = open(p).read().rsplit(")", 1)[1].split()
    return (int(f[11]) + int(f[12])) / HZ
def find():
    for p in os.listdir("/proc"):
        if p.isdigit():
            try:
                if open("/proc/%s/comm" % p).read().strip() == "ceph-osd":
                    th = [t for t in os.listdir("/proc/%s/task" % p) if open("/proc/%s/task/%s/comm" % (p, t)).read().startswith("rv_reclaim")]
                    return p, th[0] if th else None
            except OSError:
                pass
    return None, None
pid = th = None
t = time.time()
with open(sys.argv[1], "a", buffering=1) as f:
    while True:
        try:
            if pid is None or th is None:
                pid, th = find()
            if pid:
                rss = int(open("/proc/%s/statm" % pid).read().split()[1]) * 4096
                f.write(json.dumps({"t": round(time.time(), 3), "pid": int(pid), "cpu": stat("/proc/%s/stat" % pid),
                                    "rcl": stat("/proc/%s/task/%s/stat" % (pid, th)) if th else None, "rss": rss}) + "\n")
        except (OSError, IndexError):
            pid = th = None
        t += 1
        time.sleep(max(0.05, t - time.time()))
