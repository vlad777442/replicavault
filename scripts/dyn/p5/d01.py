#!/usr/bin/env python3
"""Phase 5, d01 on config B: three images, one in each of three aged pools, each encrypted in full.
  run.sh d01.py run DIR [--smoke]     run.sh d01.py judge DIR   (resume DIR --smoke)
The scenario, its checks and its verdict are scripts/dyn/d0102.py and dynlib.py, unchanged but for
the replacements listed in PATCH (each must match exactly) and the functions below that reach the
OSDs over ssh instead of on this host. Scaled: w 10 min, L 4 h, windows 1 h, incident 4 h; the
evaluation's 600 s epochs. One set of offline scans serves all three images."""
import json, os, subprocess, sys, time, types
HERE = os.path.dirname(os.path.abspath(__file__))
DYN_DIR = os.path.dirname(HERE)
SMOKE = "--smoke" in sys.argv
assert open("/var/emulab/boot/nickname").read().strip() == "node0.vlad777-332410.scidm-PG0"
B = "/data/dyn"                       # a shim: bin and lib of the installed build (run_d01.sh)
os.environ.update(CEPH_BUILD=B, CEPH_CONF="/etc/ceph/ceph.conf")
sys.path[:0] = [HERE]
W, L, T1, WINC = (120, 2880, 1800, 3600) if SMOKE else (600, 14400, 3600, 14400)
assert L % W == 0 and L // W >= 24     # RVPolicy.cc:472; the first trial had 12 and every OSD refused the policy
PATCH = {
    "dynlib.py": [("W, L, T1, WINC, BOUND = 360, 8640, 600, 3600, 600", "W, L, T1, WINC, BOUND = %d, %d, %d, %d, 600" % (W, L, T1, WINC), 1),
                  ('"windows": "10m 10m 0"', '"windows": "%dm %dm 0"' % (T1 // 60, T1 // 60), 1),
                  ('"w": "6m", "history": "144m"', '"w": "%dm", "history": "%dm"' % (W // 60, L // 60), 1),
                  ('"incident": "60m"', '"incident": "%dm"' % (WINC // 60), 1),
                  ('it["start"] + 60 * NS', 'it["start"] + 600 * NS', 1)],
    "d0102.py": [('int(t["t0"]) // 60 * 60', 'int(t["t0"]) // 600 * 600', 1),
                 ("int(w) // 60", "int(w) // 600", 2),
                 ('t0v[o] - 70', 't0v[o] - 610', 2),
                 ("%s/a6bin:%s/bin:", "%s/a6bin:%s/bin:/usr/local/bin:", 1)],
}


def load(name, before=None):
    src = open(os.path.join(DYN_DIR, name)).read()
    for a, b, n in PATCH[name]:
        assert src.count(a) == n, (name, a, src.count(a))
        src = src.replace(a, b)
    m = types.ModuleType(name[:-3])
    m.__file__ = os.path.join(DYN_DIR, name)
    sys.modules[name[:-3]] = m
    exec(compile(src, m.__file__, "exec"), m.__dict__)
    return m


import overhead as ov  # noqa: E402
from overhead import on, e1, HOSTS  # noqa: E402
if "run" in sys.argv[1:2]:
    # d0102.Trace takes the krbd major from /proc/devices before anything maps an image
    subprocess.run(["modprobe", "rbd"], check=True)
    if len(sys.argv) < 3 or os.path.exists(sys.argv[2]):
        sys.exit("give a new directory")
    ov.RUN.update(dir=None)
    ov.fresh("dyn", None, pools=())
os.environ["RV_EXPECTED_FSID"] = json.load(open(os.path.join(sys.argv[2], "state.json")))["meta"]["fsid"] \
    if sys.argv[1] == "judge" else e1.state_get("fsid")
D = load("dynlib.py")
NS, REMOTE = D.NS, "/usr/local/lib/rv-scan-dyn"
_host = {}


def host(o):
    if o not in _host:
        _host[o] = D.cj("osd", "find", o)["host"]
    return _host[o]


def require(build=None):
    return {"fsid": os.environ["RV_EXPECTED_FSID"], "build": "dyn", "ceph_git": "3b5dd4b7aeeae778c7323dedda5c73beefa5e946",
            "cluster": "vlad777-332410 config B"}


def wait_clean(t=900):
    if not e1.wait_clean(t):
        raise RuntimeError("not clean")


def install_policy(p):
    for h in HOSTS:
        e1.sh(["ssh", "-o", "BatchMode=yes", "root@" + h, "cat > /etc/ceph/.p.new && chown root:root /etc/ceph/.p.new && "
               "chmod 644 /etc/ceph/.p.new && mv /etc/ceph/.p.new /etc/ceph/replicavault-policy.conf"], input=open(p).read())


def probe(tag, d, restore=None, sig="TERM", only=None, fsck=False, digests=None):
    """dynlib.probe, the OSD on its own host"""
    D.ceph("osd", "set", "noout")
    try:
        for o in only or D.osds():
            h, out, path = host(o), os.path.join(d, "probe-%s-%d" % (tag, o)), "/var/lib/ceph/osd/ceph-%d" % o
            e1.sh(["ssh", "-n", "root@" + h, "mkdir -p %s /var/tmp/p5" % REMOTE])
            e1.sh(["rsync", "-a", "--include=*.py", "--exclude=*", D.SCR + "/", "root@%s:%s/" % (h, REMOTE)])
            rec = {"osd": o, "host": h, "tag": tag, "dump": D.early.clock(o), "stop_begin": time.time()}
            on(h, "systemctl stop rv-ceph@osd.%d && ! pgrep -x ceph-osd" % o, timeout=600)
            rec["stopped"] = time.time()
            try:
                cot = "$(command -v ceph-objectstore-tool)"
                r = on(h, "python3 %s/vault-scan.py %s %s %d /var/tmp/p5/m%d --retired --rv-clock --rv-dyn --list-only"
                       % (REMOTE, cot, path, o, o), check=False, timeout=7200)
                open(out + ".jsonl", "w").write(r.stdout)
                rec["scan_rc"], rec["scan_err"] = r.returncode, r.stderr[-400:]
                for label, pid, lines in restore or []:
                    ls = lines(o)
                    if not ls:
                        continue
                    e1.sh(["ssh", "-o", "BatchMode=yes", "root@" + h, "cat > /var/tmp/p5/exp"], input="".join(json.dumps(x) + "\n" for x in ls))
                    r = on(h, "python3 %s/owrestore.py %s %s %d /var/tmp/p5/r%d%s --pool %d --no-read --expect /var/tmp/p5/exp"
                           % (REMOTE, cot, path, o, o, label, pid), check=False, timeout=7200)
                    open(os.path.join(d, "restore-%s-%s-%d.jsonl" % (tag, label, o)), "w").write(r.stdout)
                    rec["restore_rc_" + label] = r.returncode
                    rec["restore_err_" + label] = r.stderr[-300:]
                if fsck:
                    r = on(h, "ceph-bluestore-tool fsck --deep true --path " + path, check=False, timeout=7200)
                    rec["fsck_rc"], rec["fsck"] = r.returncode, (r.stdout + r.stderr)[-300:]
            finally:
                on(h, "systemctl reset-failed rv-ceph@osd.%d 2>/dev/null; systemctl start rv-ceph@osd.%d" % (o, o), timeout=600)
                rec["started"] = time.time()
            for _ in range(100):
                if any(x["osd"] == o and x["up"] for x in D.cj("osd", "dump")["osds"]):
                    break
                time.sleep(3)
            wait_clean()
            rec["clean"], rec["dump_after"] = True, D.early.clock(o)
            rec["obs_lo"] = rec["dump"]["vt_ns"]
            rec["obs_hi"] = rec["obs_lo"] + int(max(0, rec["stopped"] - rec["dump"]["wall1"]) * NS)
            D.early.save(rec, out + ".json")
            if rec["scan_rc"]:
                raise RuntimeError("scan osd.%d: %s" % (o, rec["scan_err"]))
            D.log("probe %s osd.%d: down %.0f s" % (tag, o, rec["started"] - rec["stop_begin"]))
    finally:
        D.ceph("osd", "unset", "noout")


def policy_taken(d):
    """every OSD counts the dynamic pools, and none has refused the policy since it was written"""
    since = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(os.path.getmtime(d + "/policy-setup.conf") + 5))
    for h in sorted({host(o) for o in D.osds()}):
        t = on(h, "grep -h 'fail closed\\|counted per' /var/log/ceph/ceph-osd.*.log; true").stdout.splitlines()
        bad = [l for l in t if "fail closed" in l and l[:19] > since]
        n = sum("counted per" in l for l in t)
        if bad or not n:
            raise RuntimeError("%s: policy not in force (%d pools counted) %s" % (h, n, bad[-1:]))
        D.log("policy in force on %s, %d pool lines" % (h, n))


def nolib(*a, **k):
    raise RuntimeError("shell helper of the vstart cluster called: %s" % (a,))


for f in (require, wait_clean, install_policy, probe):
    setattr(D, f.__name__, f)
D.lib = nolib
S = load("d0102.py")
S.PER_W = 82 if not SMOKE else 82
TARGETS = [("A", "i03"), ("B", "i05"), ("C", "i08")]


def distribute(d, tags):
    """each image's own slot directory: the common scans without the other two pools' items"""
    c = d + "/scans"
    for n, (x, _) in enumerate(TARGETS, 1):
        sd = "%s/slot%d" % (d, n)
        pid = json.load(open(sd + "/info.json"))["targets"][0]["pid"]
        for g in tags:
            for o in {int(f[:-5].rsplit("-", 1)[1]) for f in os.listdir(c) if f.startswith("probe-%s-" % g) and f.endswith(".json")}:
                with open("%s/probe-%s-%d.jsonl" % (c, g, o)) as f, open("%s/probe-%s-%d.jsonl" % (sd, g, o), "w") as w:
                    for l in f:
                        it = list(D.items([json.loads(l)]))
                        if not it or it[0]["pool"] == pid:
                            w.write(l)
                for a, b in (("probe-%s-%d.json" % (g, o),) * 2, ("restore-%s-d01%s-%d.jsonl" % (g, x, o), "restore-%s-d01-%d.jsonl" % (g, o))):
                    if os.path.exists(c + "/" + a) and not os.path.lexists(sd + "/" + b):
                        os.symlink("../scans/" + a, sd + "/" + b)


def judge(d):
    ok = {}
    for n in range(1, len(TARGETS) + 1):
        ok[n] = S.judge("%s/slot%d" % (d, n))
    # and over everything at once: nothing on any OSD left before its fixed-mode expiry
    c, st = d + "/scans", json.load(open(d + "/state.json"))
    tags = ["pre", "fixed", "preinc", "incident"]
    pids = [p["id"] for p in st["pools"].values()]
    osds = sorted({int(f[:-5].rsplit("-", 1)[1]) for f in os.listdir(c) if f.startswith("probe-pre-") and f.endswith(".json")})
    D.osds = lambda: osds
    al = D.analyze(c, tags, pids, {g: st["policy_fixed"] for g in tags})
    D.early.save({"slots": ok, "all_pools": al, "pass": all(ok.values()) and al["fixed_mode_early"] == 0 and al["covered_gone_early"] == 0},
                 d + "/result.json")
    D.log("D01DONE", json.dumps({"slots": ok, **{k: v for k, v in al.items() if k != "detail"}}))
    return all(ok.values())


def main():
    cmd, d = sys.argv[1], os.path.abspath(sys.argv[2])
    if cmd == "judge":
        return 0 if judge(d) else 1
    if cmd == "resume":              # a trial whose attack did not start: its cluster and images as they are
        assert SMOKE
        for x in ("stop", "pause", "paused"):
            if os.path.exists(d + "/bg/" + x):
                os.unlink(d + "/bg/" + x)
    else:
        S.setup(d, False)
    st = json.load(open(d + "/state.json"))
    bg = subprocess.Popen([sys.executable, DYN_DIR + "/bg.py", d + "/bg"], stderr=open(d + "/bg/err", "a"))
    try:
        ready = st["filled"] + L + D.CENSUS + 2 * W
        while time.time() < ready:
            policy_taken(d)
            D.log("aging: %.0f min left" % ((ready - time.time()) / 60))
            time.sleep(min(1800, max(1, ready - time.time())))
            if bg.poll() is not None:
                raise RuntimeError("the background writer died: " + open(d + "/bg/err").read()[-300:])
        # pause the three images, checksum them, let two epochs pass without writes
        infos = []
        for n, (x, i) in enumerate(TARGETS, 1):
            p, sd = st["pools"][x], "%s/slot%d" % (d, n)
            os.makedirs(sd, exist_ok=cmd == "resume")
            infos.append((sd, {"n": n, "policy": st["policy"], "policy_fixed": st["policy_fixed"], "baseline": False, "targets": [
                {"scenario": "d01", "pool": p["name"], "pid": p["id"], "image": i, "prefix": p["images"][i], "manifest": sd + "/before-d01.jsonl"}]}))
        cur = {t["pool"] + "/" + t["image"] for _, f in infos for t in f["targets"]}
        open(d + "/bg/pause.new", "w").write("\n".join(sorted(cur)))
        os.replace(d + "/bg/pause.new", d + "/bg/pause")
        while not (os.path.exists(d + "/bg/paused") and cur <= set(open(d + "/bg/paused").read().split())):
            time.sleep(1)
        paused = time.time()
        for sd, f in infos:
            D.manifest(f["targets"][0]["pool"], S.names_of(f["targets"][0]["prefix"]), f["targets"][0]["manifest"])
        wait_clean()
        time.sleep(max(0, (int(paused) // 600 + 2) * 600 - time.time()))
        t, spread = S.bucket_start()
        time.sleep(max(0, t - time.time()))
        stamps = []
        for sd, f in infos:
            x = f["targets"][0]
            f["bucket_spread_s"], f["paused"] = spread, paused
            s0 = D.stamp(sd + "/s0.json")
            x.update(S.attack_a6(x["pool"] + "/" + x["image"], sd))
            stamps.append((s0, D.stamp(sd + "/s1.json")))
            D.early.save(f, sd + "/info.json")
            D.log("d01 on %s/%s: %.0f s" % (x["pool"], x["image"], x["t1"] - x["t0"]))
        v0 = {int(o): c["vt_ns"] / NS for o, c in stamps[0][0]["clocks"].items()}
        v1 = {int(o): c["vt_ns"] / NS for o, c in stamps[-1][1]["clocks"].items()}
        c = d + "/scans"
        os.makedirs(c)
        def res(sample=None):
            return [("d01" + TARGETS[k][0],) + S.restorers(f, stamps[k][0], sample=sample)[0][1:] for k, (_, f) in enumerate(infos)]
        time.sleep(75)
        probe("pre", c, res(8))
        D.wait_vt({o: v + T1 + D.BOUND + 120 for o, v in v1.items()}, "the fixed windows and the release bound")
        probe("fixed", c, res())
        lead = 900 if SMOKE else 3600       # the four OSDs are probed in turn, about 10 min each: the last one must still be inside the window
        D.wait_vt({o: v + WINC - lead for o, v in v0.items()}, "the end of the incident window, less %d min" % (lead // 60))
        probe("preinc", c)
        D.wait_vt({o: v + WINC + D.BOUND + 120 for o, v in v1.items()}, "the incident window and the release bound")
        probe("incident", c, fsck=True)
        for sd, _ in infos:
            import shutil
            shutil.copy(d + "/bg/bg.log", sd + "/bg.log")
        distribute(d, ["pre", "fixed", "preinc", "incident"])
        return 0 if judge(d) else 1
    finally:
        open(d + "/bg/stop", "w").close()
        bg.wait()


if __name__ == "__main__":
    sys.exit(main())
