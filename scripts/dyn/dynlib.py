"""Shared code of the Phase 3 scenarios (d01..d11). Run through scripts/dyn/py.

Only the vstart cluster in /data/dyn is addressed; require() checks its fsid. Evidence comes
from offline scans (probe()), client checksums (manifest()) and the client's own write log."""
import argparse, collections, fcntl, importlib.util, json, os, re, subprocess, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
SCR = os.path.join(ROOT, "scripts")
B = os.environ["CEPH_BUILD"]
CONF = os.environ["CEPH_CONF"]
FSID = os.environ["RV_EXPECTED_FSID"]
POLICY = "/etc/ceph/replicavault-policy.conf"
OWSPARSE = B + "/owtools/owsparse"
NS = 10**9
assert B == "/data/dyn"
os.environ["CEPH"] = B + "/bin/ceph"
sys.path.insert(0, SCR)
import pgmap  # noqa: E402


def _mod(name, path):
    s = importlib.util.spec_from_file_location(name, path)
    m = importlib.util.module_from_spec(s)
    s.loader.exec_module(m)
    return m


early = _mod("rv_early", SCR + "/eval/rv-early.py")      # the evaluation's client-side checker

# the scaled parameters of DYN_CRITERIA.md
W, L, T1, WINC, BOUND = 360, 8640, 600, 3600, 600
CENSUS = L // 7


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, file=sys.stderr, flush=True)


def run(cmd, check=True, **kw):
    kw.setdefault("capture_output", True)
    kw.setdefault("text", True)
    r = subprocess.run(cmd, **kw)
    if check and r.returncode:
        raise RuntimeError("%s: rc=%d %s" % (" ".join(map(str, cmd))[:200], r.returncode, str(r.stderr)[-400:]))
    return r


def lib(cmd, check=True):
    """a command in the shell helpers' environment (scripts/lib.sh)"""
    return run(["bash", "-c", "source %s/env.sh; %s" % (HERE, cmd)], check=check)


def ceph(*a):
    return run([B + "/bin/ceph", "-c", CONF] + [str(x) for x in a]).stdout


def cj(*a):
    return json.loads(ceph(*a, "-f", "json"))


def rbd(*a, check=True):
    return run([B + "/bin/rbd", "-c", CONF] + [str(x) for x in a], check=check)


def require(build=None):
    got = ceph("fsid").strip()
    if got != FSID:
        sys.exit("fsid %s is not the dyn cluster's" % got)
    f = open(B + "/bin/ceph-osd.build").read().split()
    if build and f[0] != build:
        sys.exit("the %s build is not installed (%s)" % (build, f[0]))
    return {"build": f[0], "ceph_git": f[1], "fsid": got}


def osds():
    return [int(x) for x in cj("osd", "ls")]


def pools():
    return {p["pool_name"]: p for p in cj("osd", "pool", "ls", "detail")}


def wait_clean(t=900):
    r = lib("wait_clean %d" % t, check=False)
    if r.returncode:
        raise RuntimeError("not clean: " + r.stderr[-300:])


def create_pool(name, pgs=32):
    ceph("osd", "pool", "create", name, pgs, pgs, "replicated", "--autoscale-mode=off")
    ceph("osd", "pool", "set", name, "size", 3)
    ceph("osd", "pool", "set", name, "min_size", 2)
    rbd("pool", "init", name)
    return pools()[name]["pool_id"]


def prefix(spec):
    return json.loads(rbd("info", spec, "--format", "json").stdout)["block_name_prefix"]


# ------------------------------------------------------------------ policy

DYN = {"windows": "10m 10m 0", "mode": "dynamic", "group": "rbd", "w": "6m", "history": "144m",
       "incident": "60m", "k": "30", "floor": "0.1%", "cap": "200G"}


def policy_text(sections, glob="version = 1\nfreeze = false\nvault_warn_ratio = 0.9"):
    """sections: {pool id: {key: value}}; every other pool keeps 10 min windows"""
    t = "[global]\n%s\n\n[default]\nwindows = 10m 10m 0\n" % glob
    for pid, kv in sorted(sections.items()):
        t += "\n[pool %d]\n" % pid + "".join("%s = %s\n" % x for x in kv.items())
    return t


REG = B + "/policy-sections.json"


def put_policy(sections, d, tag, drop=()):
    """Set these pools' sections ({pool id: {key: value}}), leave every other scenario's as
    they are, install the root-owned file atomically, and keep a copy in the results"""
    with open(REG + ".lock", "w") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        reg = {int(k): v for k, v in json.load(open(REG)).items()} if os.path.exists(REG) else {}
        live = {p["pool_id"] for p in pools().values()}
        reg = {k: v for k, v in reg.items() if k in live or v.get("keep")}
        reg.update(sections)
        for x in drop:
            reg.pop(x, None)
        early.save(reg, REG)
        p = os.path.join(d, "policy-%s.conf" % tag)
        open(p, "w").write(policy_text({k: {a: b for a, b in v.items() if a != "keep"} for k, v in reg.items()}))
        install_policy(p)
    return p


def install_policy(p):
    run(["sudo", "-n", "install", "-o", "root", "-g", "root", "-m", "0644", p, POLICY + ".new"])
    run(["sudo", "-n", "mv", POLICY + ".new", POLICY])


def fixed_copy(path):
    """the policy without its dynamic keys, for rcexpiry.py (DYN_CRITERIA, fixed-mode expiry)"""
    keep, out = ("windows", "freeze", "version", "vault_warn_ratio"), path[:-5] + ".fixed.conf"
    ls = [x.strip() for x in open(path)]
    open(out, "w").write("".join(x + "\n" for x in ls if x and (x[0] == "[" or x.split("=")[0].strip() in keep)))
    return out


# ------------------------------------------------------------------ clocks

def clocks():
    c = {o: early.clock(o) for o in osds()}
    bad = [o for o in c if "vt_ns" not in c[o]]
    if bad:
        raise RuntimeError("no vault clock on %s" % bad)
    return c


def offsets(c=None):
    """vault time - wall time per OSD, s"""
    return {o: x["vt_ns"] / NS - (x["wall0"] + x["wall1"]) / 2 for o, x in (c or clocks()).items()}


def wait_vt(target, what=""):
    """until every OSD's vault time is past target[osd] (s)"""
    while True:
        off, now = offsets(), time.time()
        left = max(target[o] - (now + off[o]) for o in off)
        if left <= 0:
            return
        log("waiting %.0f s for %s" % (left, what))
        time.sleep(min(left + 1, 600))


def stamp(path):
    early.cmd_stamp(argparse.Namespace(out=path))
    return json.load(open(path))


# ------------------------------------------------------------------ offline probes

def probe(tag, d, restore=None, sig="TERM", only=None, fsck=False, digests=None):
    """One OSD at a time: stop it, scan its vault and control objects offline, optionally
    restore objects from it alone, restart. Files are named as rv-early.py judge reads them.
    restore: [(label, pool id, lines(osd) -> [expect line])]; digests: pool ids whose retired
    collections are read and digested whole (retired-<tag>-<osd>.jsonl)"""
    work = run(["mktemp", "-d", "/data/dyn/probe.XXXX"]).stdout.strip()
    ceph("osd", "set", "noout")
    try:
        for o in only or osds():
            out = os.path.join(d, "probe-%s-%d" % (tag, o))
            rec = {"osd": o, "tag": tag, "dump": early.clock(o), "stop_begin": time.time()}
            lib("kill_osd %d %s" % (o, sig))
            rec["stopped"] = time.time()
            cot, path = B + "/bin/ceph-objectstore-tool", "%s/dev/osd%d" % (B, o)
            try:
                with open(out + ".jsonl", "w") as f:
                    r = subprocess.run(["python3", SCR + "/vault-scan.py", cot, path, str(o), "%s/m%d" % (work, o),
                                        "--retired", "--rv-clock", "--rv-dyn", "--list-only"],
                                       stdout=f, stderr=subprocess.PIPE, text=True)
                rec["scan_rc"], rec["scan_err"] = r.returncode, r.stderr[-400:]
                for label, pid, lines in restore or []:
                    ls = lines(o)
                    if not ls:
                        continue
                    exp = "%s/exp-%s-%d" % (work, label, o)
                    open(exp, "w").write("".join(json.dumps(x) + "\n" for x in ls))
                    with open(os.path.join(d, "restore-%s-%s-%d.jsonl" % (tag, label, o)), "w") as f:
                        r = subprocess.run(["python3", SCR + "/owrestore.py", cot, path, str(o),
                                            "%s/r%d%s" % (work, o, label), "--pool", str(pid), "--no-read",
                                            "--expect", exp], stdout=f, stderr=subprocess.PIPE, text=True)
                    rec["restore_rc_" + label] = r.returncode
                if digests:
                    with open(os.path.join(d, "retired-%s-%d.jsonl" % (tag, o)), "w") as f:
                        r = subprocess.run(["python3", SCR + "/vault-scan.py", cot, path, str(o), "%s/q%d" % (work, o),
                                            "--retired-only", "--pools", ",".join(map(str, digests))], stdout=f,
                                           stderr=subprocess.PIPE, text=True)
                    rec["digest_rc"] = r.returncode
                if fsck:
                    r = run([B + "/bin/ceph-bluestore-tool", "fsck", "--path", path] +
                            (["--deep", "true"] if fsck == "deep" else []), check=False)
                    rec["fsck_rc"], rec["fsck"] = r.returncode, r.stdout[-300:] + r.stderr[-300:]
            finally:
                lib("restart_osd %d" % o)
                rec["started"] = time.time()
            wait_clean()                              # raises if it never is
            rec["clean"] = True
            rec["dump_after"] = early.clock(o)
            if "vt_ns" in rec["dump"]:
                rec["obs_lo"] = rec["dump"]["vt_ns"]
                rec["obs_hi"] = rec["obs_lo"] + int(max(0, rec["stopped"] - rec["dump"]["wall1"]) * NS)
            early.save(rec, out + ".json")
            if rec["scan_rc"]:
                raise RuntimeError("scan osd.%d: %s" % (o, rec["scan_err"]))
            log("probe %s osd.%d: down %.0f s" % (tag, o, rec["started"] - rec["stop_begin"]))
    finally:
        ceph("osd", "unset", "noout")
        lib("rv_rm_work %s" % work, check=False)


def lines(d, tag, o):
    with open("%s/probe-%s-%d.jsonl" % (d, tag, o)) as f:
        return [json.loads(x) for x in f]


def group_of(oid):
    m = re.match(r"(rbd_data\.(?:\d+\.)?[0-9a-f]+)\.[0-9a-f]{16}$", oid)
    return m[1] if m else "-"


def items(scan, pid=None):
    """vault entries and records of a scan"""
    for x in scan:
        rv, n = x.get("rv"), x.get("vname", "")
        if not rv:
            continue
        if n.startswith("rvow1_"):
            it = {"kind": "record", "pool": int(rv["rv.ow.pool"]), "oid": rv["rv.ow.oid"],
                  "vt": int(rv["rv.vt"]) if rv.get("rv.vt", "").isdigit() else None,
                  "start": int(rv.get("rv.ow.start_vt") or 0), "role": rv.get("rv.role", "")}
        elif n.startswith("rv1_"):
            it = {"kind": rv.get("rv.kind", "delete"), "pool": int(rv.get("rv.pool", -1)), "oid": rv.get("rv.oid", ""),
                  "vt": int(rv["rv.vt"]) if rv.get("rv.vt", "").isdigit() else None, "role": rv.get("rv.role", "")}
        else:
            continue
        if pid is None or it["pool"] == pid:
            it.update(group=group_of(it["oid"]), size=x.get("size", 0), vname=n)
            yield it


def dyn_pools(scan):
    """pools with trigger records in a scan"""
    return {int(k.split(".")[1]) for x in scan if x.get("kind") == "rv_dyn" and not x["missing"]
            for k in x["omap"] if k.split(".")[0] == "t"}


def dyn_state(scan, pid):
    """(triggers [{group, vt, value...}], first-seen {group: vt}) of a pool in a scan"""
    trg, seen = [], {}
    for x in scan:
        if x.get("kind") != "rv_dyn" or x["missing"]:
            continue
        for k, v in x["omap"].items():
            f = k.split(".")
            if f[0] in "ts" and int(f[1]) == pid:
                g = bytes.fromhex(f[2]).decode()
                if f[0] == "s":
                    seen[g] = int(v) / NS
                else:
                    trg.append({"group": g, "vt": int(f[3], 16) / NS, "key": k, "value": v,
                                "cause": v.split("cause=")[1]})
    return trg, seen


def rcexpiry(policy_fixed, before, after, d, tag, skip=None, bound=BOUND):
    """scripts/rcexpiry.py, unchanged. Early releases over everything; late ones without the
    groups in skip (a set of (pool, group), or a function of an item), which dynamic mode
    holds longer."""
    if isinstance(skip, set):
        groups = skip
        skip = (lambda it: (it["pool"], it["group"]) in groups) if groups else None
    def js(path):
        r = run(["python3", SCR + "/rcexpiry.py", "--policy", policy_fixed, "--after", path, "--bound", str(bound)] +
                (["--before", before] if before else []), check=False)
        return json.loads(r.stdout)
    full = js(after)
    if "error" in full:
        raise RuntimeError(full["error"])
    res = {"early": len(full["early"]), "early_sample": full["early"][:5], "released": full["released"],
           "late_all": len(full["late"])}
    if skip:
        tmp = "%s/filtered-%s.jsonl" % (d, tag)
        with open(after) as f, open(tmp, "w") as g:
            for x in f:
                z = json.loads(x)
                y = list(items([z]))
                if z.get("kind") in ("retired_object", "retired_collection"):
                    y = [{"kind": "retired", "pool": int(z["pool"]) if "pool" in z else int(z["pgid"].split(".")[0]),
                          "oid": z.get("name", ""), "group": "-"}]
                if not (y and skip(y[0])):
                    g.write(x)
        late = [x for x in js(tmp)["late"]]
        os.unlink(tmp)
    else:
        late = full["late"]
    res.update(late=len(late), late_sample=late[:5])
    return res


# ------------------------------------------------------------------ extensions, item by item

def parse_trigger(x):
    """adds incident (s), granted [(from, to or None)] (ns), capped to a dyn_state() trigger"""
    v = x["value"].split(" cause=")[0]
    f = dict(p.split("=", 1) for p in v.split())
    iv = [tuple(p.split("-")) for p in f.get("granted", "").split(",") if p]
    return dict(x, incident=int(f["incident"]), granted=[(int(a), int(b) if b else None) for a, b in iv],
                capped=f.get("capped") == "1")


def extension(it, trg):
    """the longest incident window (s) granted to an item by a pool's triggers; 0 if none"""
    if it["vt"] is None:
        return 0
    a, b = (it["start"], it["start"] + 60 * NS) if it["kind"] == "record" and it["start"] else (it["vt"], it["vt"])
    return max([t["incident"] for t in trg if t["group"] in (it["group"], "*") or it["group"] == "-"
                for x, y in t["granted"] if x <= b and (y is None or y >= a)], default=0)


def analyze(d, tags, pids, policy_fixed):
    """Over consecutive probes: fixed-mode early releases (rcexpiry.py), covered items gone
    before vt + W_inc, and items still there past their window and the release bound.
    policy_fixed: {tag: path} of the fixed-key policy in force at that probe"""
    out = {"fixed_mode_early": 0, "uncovered_late": 0, "covered_gone_early": 0, "covered_late": 0, "detail": []}
    last = {}
    for g in tags:
        for o in osds():
            f = "%s/probe-%s-%d.jsonl" % (d, g, o)
            if not os.path.exists(f):
                continue
            sc = lines(d, g, o)
            H = [x["h"] for x in sc if x.get("kind") == "rv_clock"][0]
            trg = {p: [parse_trigger(t) for t in dyn_state(sc, p)[0]] for p in pids}
            # every pool's extensions are exempt from the late check, also those of earlier scenarios'
            # pools on this cluster; only this scenario's pools are judged for their extensions
            alltrg = {p: [parse_trigger(t) for t in dyn_state(sc, p)[0]] for p in dyn_pools(sc)}
            its = [i for i in items(sc) if i["pool"] in trg]
            held = {(i["pool"], i["oid"]) for i in items(sc) if i["pool"] in alltrg and extension(i, alltrg[i["pool"]])}
            wide = {p for p, ts in alltrg.items() if any(t["group"] == "*" and t["granted"] for t in ts)}
            r = rcexpiry(policy_fixed[g], last[o][0] if o in last else None, f, d, "%s-%d" % (g, o),
                         lambda i: (i["pool"], i["oid"]) in held or (i["kind"] == "retired" and i["pool"] in wide))
            late = sum(1 for i in its if extension(i, trg[i["pool"]]) and
                       i["vt"] + (extension(i, trg[i["pool"]]) + BOUND) * NS < H)
            gone = 0
            if o in last:
                _, bt, bi = last[o]
                now = {i["vname"] for i in its}
                # with the triggers as they were and as they are: a record is never narrowed
                gone = sum(1 for i in bi if i["vname"] not in now and
                           H < i["vt"] + extension(i, bt[i["pool"]]) * NS)
            for k, v in (("fixed_mode_early", r["early"]), ("uncovered_late", r["late"]),
                         ("covered_gone_early", gone), ("covered_late", late)):
                out[k] += v
            if r["early"] or r["late"] or gone or late:
                out["detail"].append([g, o, r["early_sample"], r["late_sample"], gone, late])
            last[o] = (f, trg, [i for i in its if i["vt"]])
    return out


def judge_early(expect, d, out):
    """rv-early.py judge, unchanged, on the scans that began after the incident ended. A scan
    from before it lacks the entries because they did not exist yet."""
    import tempfile
    x, t = json.load(open(expect)), {}
    for e in x["entries"]:
        for o, h in e["holders"].items():
            if "vt_s1" in h:
                t[o] = max(t.get(o, 0), h["vt_s1"])
    with tempfile.TemporaryDirectory(dir="/data/dyn") as tmp:
        for f in os.listdir(d):
            if f.startswith("probe-") and f.endswith(".json"):
                p = json.load(open("%s/%s" % (d, f)))
                if p.get("obs_lo", 0) >= t.get(str(p["osd"]), 0):
                    for g in (f, f + "l"):
                        os.symlink(os.path.abspath("%s/%s" % (d, g)), "%s/%s" % (tmp, g))
        try:
            early.cmd_judge(argparse.Namespace(expect=expect, dir=tmp, bound=BOUND, out=out))
        except SystemExit:
            pass
    return json.load(open(out))


def cluster_log(since):
    """ReplicaVault's lines in the cluster log since a wall time"""
    import datetime
    r = []
    for l in open(B + "/out/cluster.mon.a.log", errors="replace") if os.path.exists(B + "/out/cluster.mon.a.log") \
            else ceph("log", "last", "10000", "debug", "cluster").splitlines():
        m = re.match(r"(\S+) .*(replicavault: .*)", l)
        if m:
            try:
                t = datetime.datetime.strptime(m[1], "%Y-%m-%dT%H:%M:%S.%f%z").timestamp()
            except ValueError:
                continue
            if t >= since:
                r.append(l.strip())
    return r


# ------------------------------------------------------------------ the client's side

def manifest(pool, names, out):
    f = out + ".names"
    open(f, "w").write("\n".join(names) + "\n")
    run(["python3", SCR + "/owmanifest.py", "take", OWSPARSE, CONF, pool, out, "--names", f])
    os.unlink(f)
    return {x["name"]: x for x in map(json.loads, open(out))}


class Map:
    """object -> PG -> holders, from a stamp taken just before the incident"""

    def __init__(self, st, pool):
        p = st["pools"][pool]
        self.id, self.n, self.act = p["id"], p["pg_num"], st["acting"]

    def pg(self, name):
        return pgmap.pg_of(self.id, self.n, name)

    def holders(self, name):
        return self.act[self.pg(name)]["acting"][:2]
