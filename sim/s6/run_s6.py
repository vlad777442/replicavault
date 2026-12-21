#!/usr/bin/env python3
"""S6 on the evaluation's primary cluster; started by run-s6.sh, on node0 as root in the build's environment.

  run_s6.py all DIR        preflight, setup, replay, rgw, scan, compare; a step already done in DIR is skipped
  run_s6.py <step> DIR     that step again
  run_s6.py cleanup DIR    the hosts' policy files and the balancer as they were (after the results are kept)

preflight  build, profile, config, epoch, health, clocks; changes nothing
setup      windows of 48 h on every OSD host, balancer off, pool and image, every touched block pre-filled
replay     from 5 s after the next epoch boundary, 3 h; then waits for the last epoch to end
rgw        rgw_check.py write; skipped if the cluster has no RGW credentials (/etc/ceph/rv-s3.json)
scan       one OSD at a time: stop, scripts/owrestore.py (and vault-scan.py for RGW), start, wait for clean
compare    compare.py and rgw_check.py judge
A failed replay cannot be continued: its image is no longer the pre-filled one. Start again with a new DIR."""
import hashlib, json, os, subprocess, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(REPO, "scripts"))
import pgmap
import rgw_check
from s6model import E, Layout, load

SLICE = HERE + "/slice-v132.csv.xz"
STATE, POLICY = "/etc/ceph/rv-eval.state", "/etc/ceph/replicavault-policy.conf"
WINDOWS, PGS = "48h 48h 0", 64
WANT = {"build": "rc-eval", "profile": "rv-full-wallep", "config": "A"}
COMMIT = "8fa1b44"
REMOTE = "/usr/local/lib/rv-s6"
STEPS = ("preflight", "setup", "replay", "rgw", "scan", "compare")


def log(*a):
    print(time.strftime("%FT%T"), *a, flush=True)


def sh(cmd, check=True, timeout=7200):
    if cmd[0] in ("ssh", "scp") and os.environ.get("SUDO_USER"):       # the host keys are the user's
        cmd = ["sudo", "-u", os.environ["SUDO_USER"], "-H"] + cmd
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if check and r.returncode:
        raise RuntimeError("%s: rc=%d %s" % (" ".join(cmd)[:200], r.returncode, (r.stdout + r.stderr)[-600:]))
    return r


def on(h, script, **kw):
    return sh(["ssh", "-n", "-o", "BatchMode=yes", "root@" + h, ". /usr/local/lib/rv-env; " + script], **kw)


def ceph(*a, **kw):
    return sh(["/usr/local/bin/ceph"] + [str(x) for x in a], **kw).stdout


def cj(*a):
    return json.loads(ceph(*a, "-f", "json"))


def need(ok, why):
    if not ok:
        raise SystemExit("STOP: " + why)


class S6:
    def __init__(self, d):
        self.d, self.p = d, d + "/state.json"
        self.st = json.load(open(self.p)) if os.path.exists(self.p) else {"done": []}
        self.conf = dict(l.strip().split("=", 1) for l in open(STATE) if "=" in l)
        self.hosts = self.conf["osd_hosts"].split()

    def save(self):
        with open(self.p + ".tmp", "w") as f:
            json.dump(self.st, f, indent=1)
        os.replace(self.p + ".tmp", self.p)

    # ---------------------------------------------------------------- helpers

    def clocks(self, tag):
        """every OSD's epoch, and the hosts' chrony state"""
        c = {o: json.loads(ceph("tell", "osd.%d" % o, "rv", "clock", "dump")) for o in cj("osd", "ls")}
        ch = {h: on(h, "chronyc tracking", check=False).stdout for h in self.hosts}
        ch["client"] = sh(["chronyc", "tracking"], check=False).stdout
        self.st.setdefault("clocks", {})[tag] = {"t": time.time(), "osds": c, "chrony": ch}
        self.save()
        return c, ch

    def counters(self, tag):
        """report only: the OSDs' own rv_* counters (all pools) and their metadata size"""
        out = {}
        try:
            for o in cj("osd", "ls"):
                j = json.loads(ceph("tell", "osd.%d" % o, "perf", "dump", timeout=60))
                out[o] = {k: v for s in j.values() if isinstance(s, dict) for k, v in s.items() if k.startswith("rv_")}
            df = cj("osd", "df")["nodes"]
        except (RuntimeError, ValueError, KeyError, subprocess.TimeoutExpired) as e:
            log("counters not recorded: %r" % e)
            return
        self.st.setdefault("counters", {})[tag] = {"t": time.time(), "osds": out, "osd_df": df}
        self.save()

    def clean(self, t=1800):
        end = time.time() + t
        while time.time() < end:
            s = cj("pg", "stat")
            s = s.get("pg_summary", s)
            ok = sum(x["num"] for x in s["num_pg_by_state"] if {"active", "clean"} <= set(x["name"].split("+")) and "stale" not in x["name"])
            if s["num_pgs"] and ok == s["num_pgs"]:
                return
            time.sleep(3)
        raise RuntimeError("PGs are not all active+clean")

    def placement(self):
        """image object -> acting set, by Ceph's own hash"""
        j = cj("pg", "ls-by-pool", self.st["pool"])
        act = {x["pgid"]: x["acting"] for x in (j["pg_stats"] if isinstance(j, dict) else j)}
        pre, n = self.st["prefill"]["block_name_prefix"], self.st["prefill"]["image_bytes"] >> 22
        names = ["%s.%016x" % (pre, i) for i in range(n)]
        return {x: act[pgmap.pg_of(self.st["pool_id"], PGS, x)] for x in names}

    def client(self, *a):
        r = subprocess.run([sys.executable, HERE + "/replay.py"] + list(a), stdout=subprocess.PIPE, text=True)
        print(r.stdout, end="", flush=True)
        last = json.loads(r.stdout.strip().splitlines()[-1]) if r.stdout.strip() else {}
        if r.returncode:
            raise RuntimeError("replay.py %s failed: %s" % (a[0], last))
        return last

    # ---------------------------------------------------------------- steps

    def preflight(self):
        for k, v in WANT.items():
            need(self.conf.get(k) == v, "%s is %s, not %s" % (k, self.conf.get(k), v))
        need(ceph("fsid").strip() == self.conf["fsid"], "not the cluster of " + STATE)
        vers = cj("versions")["osd"]
        need(all(COMMIT in v for v in vers), "OSD versions %s" % vers)
        c, ch = self.clocks("preflight")
        need(all(x["epoch_seconds"] == E and x.get("epoch_wall") for x in c.values()), "not %d s wall epochs: %s" % (E, c))
        need(len(c) == 8, "%d OSDs, not 8" % len(c))
        bad = [h for h, t in ch.items() if "Leap status     : Normal" not in t]
        need(not bad, "chrony is not synchronised on %s" % bad)
        need(json.load(open(HERE + "/prediction.json"))["writes"] == len(load(SLICE)[1]), "prediction.json is not this slice's")
        if ceph("health").strip() != "HEALTH_OK":
            log("health: " + ceph("health").strip()[:300])
        self.clean(60)
        self.st.update(fsid=self.conf["fsid"], osds=sorted(c), versions=vers, slice_sha256=hashlib.sha256(open(SLICE, "rb").read()).hexdigest())

    def setup(self):
        need("pool" not in self.st, "setup was interrupted: start again with a new DIR (run cleanup on this one first)")
        self.st["policy_before"] = {h: on(h, "cat " + POLICY).stdout for h in self.hosts}
        self.st["balancer_before"] = cj("balancer", "status")["active"]
        self.st["policy_set"] = time.time()
        self.save()
        for h in self.hosts:
            on(h, "set -e; sed 's/^windows *=.*/windows = %s/' %s > %s.new; chown root:root %s.new; chmod 0644 %s.new; mv %s.new %s" % (
                (WINDOWS,) + (POLICY,) * 6))
            need("windows = " + WINDOWS in on(h, "cat " + POLICY).stdout, "policy not set on " + h)
        ceph("balancer", "off")
        self.st["pool"] = "s6-" + time.strftime("%m%d%H%M")
        self.save()
        ceph("osd", "pool", "create", self.st["pool"], PGS, PGS, "replicated", "--autoscale-mode=off")
        ceph("osd", "pool", "set", self.st["pool"], "size", 3)
        ceph("osd", "pool", "application", "enable", self.st["pool"], "rbd")
        self.st["pool_id"] = [p["pool_id"] for p in cj("osd", "pool", "ls", "detail") if p["pool_name"] == self.st["pool"]][0]
        self.clean()
        time.sleep(max(0, self.st["policy_set"] + 75 - time.time()))    # OSDs re-read the policy every 30 s
        lines = [e for e in cj("log", "last", "1000", "info", "cluster") if "replicavault: policy" in e.get("message", "")]
        self.st["policy_log"] = [(e.get("stamp"), e.get("name"), e["message"]) for e in lines][-60:]
        self.counters("before_prefill")
        self.st["prefill"] = self.client("prefill", "--pool", self.st["pool"], "--image", "s6", "--slice", SLICE)

    def replay(self):
        need(not os.path.exists(self.d + "/replay.csv"), "a replay was already started: start again with a new DIR")
        pl = self.placement()
        json.dump(pl, open(self.d + "/placement.json", "w"))
        self.clocks("before_replay")
        self.counters("before_replay")
        self.st["replay"] = self.client("run", "--pool", self.st["pool"], "--image", "s6", "--slice", SLICE, "--log", self.d + "/replay.csv")
        self.save()
        self.st["verify"] = self.client("verify", "--pool", self.st["pool"], "--image", "s6", "--slice", SLICE)
        time.sleep(E - time.time() % E + 5)                              # the last epoch is over
        self.clocks("after_replay")
        self.counters("after_replay")
        self.st["placement_changed"] = sum(pl[k] != v for k, v in self.placement().items())

    def rgw(self):
        if not os.path.exists(rgw_check.S3):
            log("no %s: the RGW check is skipped" % rgw_check.S3)
            self.st["rgw_skipped"] = True
            return
        rgw_check.write(self.d, E)

    def scan(self):
        rgw = json.load(open(self.d + "/rgw.json"))["pool_id"] if os.path.exists(self.d + "/rgw.json") else None
        files = [os.path.join(REPO, "scripts", f) for f in ("owrestore.py", "vault-scan.py", "rvdigest.py")]
        scans = self.st.setdefault("scans", {})
        for o in self.st["osds"]:
            if str(o) in scans:
                continue
            h, t = cj("osd", "find", o)["host"], time.time()
            on(h, "install -d " + REMOTE)
            sh(["scp", "-q"] + files + ["root@%s:%s/" % (h, REMOTE)])
            args = "$(command -v ceph-objectstore-tool) /var/lib/ceph/osd/ceph-%d %d /var/tmp/rvs6-mnt-%d" % (o, o, o)
            jobs = [("scan-rbd", "owrestore.py %s --pool %d" % (args, self.st["pool_id"]))]
            if rgw is not None:
                jobs += [("scan-rgw", "owrestore.py %s --pool %d" % (args, rgw)),
                         ("scan-rgw-vault", "vault-scan.py %s --pools %d --list-only" % (args, rgw))]
            ceph("osd", "set", "noout")
            try:
                on(h, "systemctl stop rv-ceph@osd.%d" % o, timeout=600)
                for name, cmd in jobs:
                    r = on(h, "python3 %s/%s" % (REMOTE, cmd), check=False)
                    open("%s/%s-osd%d.jsonl" % (self.d, name, o), "w").write(r.stdout)
                    if r.returncode:
                        raise RuntimeError("%s on osd.%d: rc=%d %s" % (name, o, r.returncode, r.stderr[-400:]))
            finally:
                on(h, "systemctl start rv-ceph@osd.%d" % o, timeout=600)
                for _ in range(100):
                    if any(x["osd"] == o and x["up"] for x in cj("osd", "dump")["osds"]):
                        break
                    time.sleep(3)
                ceph("osd", "unset", "noout")
            self.clean()
            scans[str(o)] = {"host": h, "began": t, "ended": time.time()}
            self.save()
            log("osd.%d scanned (%.0f s)" % (o, time.time() - t))

    def compare(self):
        rc = subprocess.run([sys.executable, HERE + "/compare.py", self.d]).returncode
        self.st["compare_ok"] = rc == 0
        if os.path.exists(self.d + "/rgw.json"):
            self.st["rgw_ok"] = rgw_check.judge(self.d)["ok"]

    def cleanup(self):
        for h, text in self.st.get("policy_before", {}).items():
            on(h, "set -e; cat > %s.new <<'EOF'\n%sEOF\nchown root:root %s.new; chmod 0644 %s.new; mv %s.new %s" % ((POLICY, text.rstrip("\n") + "\n") + (POLICY,) * 4))
        if self.st.get("balancer_before"):
            ceph("balancer", "on")
        log("policy files and balancer restored; pool %s is left for the redeploy to remove" % self.st.get("pool"))

    def step(self, s):
        log("=== " + s)
        t = time.time()
        getattr(self, s)()
        self.st.setdefault("times", {})[s] = [t, time.time()]
        if s not in self.st["done"]:
            self.st["done"].append(s)
        self.save()


def main():
    cmd, d = sys.argv[1], os.path.abspath(sys.argv[2])
    need(cmd in STEPS + ("all", "cleanup"), __doc__)
    os.makedirs(d, exist_ok=True)
    s = S6(d)
    for x in STEPS if cmd == "all" else (cmd,):
        if cmd != "all" or x not in s.st["done"]:
            s.step(x)
    if cmd in ("all", "compare"):
        log("results in " + d)
        return 0 if s.st["compare_ok"] and s.st.get("rgw_ok", True) else 1


if __name__ == "__main__":
    sys.exit(main())
