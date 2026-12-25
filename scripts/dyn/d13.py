#!/usr/bin/env python3
"""d13: failing closed, on the cluster (DYN_CRITERIA.md "Fail closed").

  py d13.py run DIR [--baseline]     about 2.5 h, baseline 1 h; nothing needs aging
  py d13.py judge DIR                judge again from the saved scans

Pools: f (dynamic, too young to trigger), g (dynamic, eligible_after 0, so that it can), h (fixed).
Part 1, a malformed dynamic section. Destroy in f, g and h, then install a policy file in which
only f's section is wrong; four kinds of error, one after the other, until every fixed window
and the release bound have passed. The file is rejected whole, so it applies to every pool:
nothing may be released. Then the valid file again: everything goes within the bound.
Part 2, an unreadable trigger record. g/x1 is destroyed and triggers; g/x2 loses too little to
trigger; f/x1 and h/x1 have only fixed windows. Then, each OSD stopped:
  osd.0  the value of g/x1's own trigger record is overwritten with garbage: applies to pool g
  osd.1  a record with a garbage key is added: it could apply to any pool
  the others are not touched, and are the control.
Scans: "held" after the fixed windows and the bound, "late" after the incident window and the
bound, and "repaired" after the records are put back and the bound has passed.
--baseline (8fa1b44): part 1 only, with a malformed windows line."""
import tempfile
import small
from dynlib import *

NOBJ, OBJ = small.NOBJ, small.OBJ
INC = 1800
BAD = [("k_zero", {"k": "0"}), ("incident_below_first_window", {"incident": "5m"}),
       ("group_cephfs", {"group": "cephfs"}), ("unknown_key", {"kk": "30"})]


def section(st, x):
    if x == "h" or st["baseline"]:
        return {"windows": DYN["windows"]}
    return dict(DYN, incident="%dm" % (INC // 60), **({"eligible_after": "0"} if x == "g" else {}))


def setup(d, baseline):
    st = {"meta": require("rc-eval" if baseline else "dyn"), "baseline": baseline, "pools": {}, "want": {}, "t": {}}
    os.makedirs(d)
    raw = "/data/dyn/raw-256m.img"
    if not os.path.exists(raw):
        with open(raw, "wb") as f:
            for _ in range(256):
                f.write(os.urandom(1 << 20))
    for x in "fgh":
        n = "d13%s-%s" % (x, time.strftime("%m%d%H%M"))
        st["pools"][x] = {"name": n, "id": create_pool(n, 16), "images": {}}
    st["policy"] = put_policy({st["pools"][x]["id"]: section(st, x) for x in "fgh"}, d, "valid")
    st["fixed"] = fixed_copy(st["policy"])
    wait_clean()
    for x in "fgh":
        for i in range(3):
            small.fill(st, x, "x%d" % i)
    time.sleep(120)                          # past the epochs of the import; first censuses
    return st


def destroy(st, s0, x, i, ops):
    """overwrites; remembers which record each holder must have"""
    p = st["pools"][x]
    small.writes(p["name"], i, ops)
    m = Map(s0, p["name"])
    for o in {o for o, *_ in ops}:
        n = "%s.%016x" % (p["images"][i], o)
        for h in m.holders(n):
            st["want"].setdefault("%s/%s" % (x, i), []).append([h, n])


def malformed(st, d, changes, tag):
    """the valid file with only f's section changed"""
    out, mine, done = [], False, set()
    for l in open(st["policy"]):
        if l.startswith("["):
            if mine:
                out += ["%s = %s\n" % kv for kv in changes.items() if kv[0] not in done]
            mine = l.strip() == "[pool %d]" % st["pools"]["f"]["id"]
        k = l.split("=")[0].strip()
        if mine and k in changes:
            l = "%s = %s\n" % (k, changes[k])
            done.add(k)
        out.append(l)
    if mine:
        out += ["%s = %s\n" % kv for kv in changes.items() if kv[0] not in done]
    p = "%s/policy-bad-%s.conf" % (d, tag)
    open(p, "w").write("".join(out))
    install_policy(p)


def states():
    return {o: json.loads(ceph("tell", "osd.%d" % o, "perf", "dump", "replicavault"))["replicavault"]["rv_policy_state"] for o in osds()}


FULL = [(o, k << 20, 1 << 20) for o in range(NOBJ) for k in range(4)]


def vts():
    return {o: v + time.time() for o, v in offsets().items()}


def part1(st, d):
    s0 = stamp(d + "/p1-s0.json")
    t0 = time.time()
    for x in "fgh":
        destroy(st, s0, x, "x0", FULL if x != "g" else FULL[:1])     # g: 1 MiB, too little to trigger
    v = vts()
    st["t"]["bad"], st["bad"], seen = time.time(), [], set()
    kinds = [("windows_two_values", {"windows": "10m"})] if st["baseline"] else BAD
    need = {o: t + T1 + 60 + BOUND + 120 for o, t in v.items()}
    for n, (tag, ch) in enumerate(kinds):
        t = time.time()
        malformed(st, d, ch, tag)
        # the policy is checked every 30 s, but not while a reclaim pass runs, so wait for each
        # OSD to log this file's own error (not a repeat of the previous kind's)
        while True:
            errs = {}
            for l in cluster_log(t):
                m = re.search(r"osd\.(\d+).*replicavault: policy (.*); releasing nothing", l)
                if m and m[2] not in seen:
                    errs.setdefault(int(m[1]), m[2])
            s = states()
            if len(errs) == len(s) and set(s.values()) == {1} or time.time() - t > 900:
                break
            time.sleep(10)
        seen |= set(errs.values())
        st["bad"].append({"kind": tag, "policy_state": s, "osds_logged_error": sorted(errs), "sample": sorted(set(errs.values())),
                          "rejected_after_s": round(time.time() - t)})
        log("malformed %s: states %s, logged by %s after %.0f s: %s" % (tag, s, sorted(errs), time.time() - t, sorted(set(errs.values()))))
        time.sleep(max(0, 300 - (time.time() - t)))
    wait_vt(need, "the fixed windows and the bound, under the malformed file")
    probe("bad", d)
    st["t"]["good"] = time.time()
    install_policy(st["policy"])
    wait_vt({o: t + BOUND + 60 for o, t in vts().items()}, "the release bound, under the valid file")
    probe("good", d, fsck=st["baseline"])


def cot(o, *a, stdin=None):
    return run([B + "/bin/ceph-objectstore-tool", "--data-path", "%s/dev/osd%d" % (B, o), *a], input=stdin)


def trig_obj(o):
    for l in cot(o, "--op", "meta-list").stdout.splitlines():
        if '"rvctl_triggers"' in l:
            return json.dumps(json.loads(l)[1]) if l.startswith("[") else l
    raise RuntimeError("osd.%d has no rvctl_triggers" % o)


def offline(o, f):
    """f(object) with osd.o stopped"""
    ceph("osd", "set", "noout")
    lib("kill_osd %d TERM" % o)
    try:
        return f(trig_obj(o))
    finally:
        lib("restart_osd %d" % o)
        wait_clean()
        ceph("osd", "unset", "noout")


def setkey(o, obj, k, val):
    with tempfile.NamedTemporaryFile("w", dir="/data/dyn") as t:
        t.write(val)
        t.flush()
        cot(o, "--pgid", "meta", obj, "set-omap", k, t.name)


def part2(st, d):
    g = st["pools"]["g"]
    s0 = stamp(d + "/p2-s0.json")
    st["t"]["p2"] = time.time()
    destroy(st, s0, "g", "x1", FULL)
    destroy(st, s0, "g", "x2", [(o, 0, 64 << 10) for o in range(0, NOBJ, 8)])
    destroy(st, s0, "f", "x1", FULL)
    destroy(st, s0, "h", "x1", FULL)
    v = vts()
    time.sleep(90)
    keep = {}

    def corrupt0(obj):
        ks = [k for k in cot(0, "--pgid", "meta", obj, "list-omap").stdout.split()
              if k.startswith("t.%d.%s." % (g["id"], g["images"]["x1"].encode().hex()))]
        assert len(ks) == 1, ks
        keep[ks[0]] = cot(0, "--pgid", "meta", obj, "get-omap", ks[0]).stdout
        setkey(0, obj, ks[0], "garbage")
        return cot(0, "--pgid", "meta", obj, "get-omap", ks[0]).stdout
    st["corrupt"] = {"0": offline(0, corrupt0)}
    st["corrupt"]["1"] = offline(1, lambda obj: setkey(1, obj, "garbage", "garbage") or cot(1, "--pgid", "meta", obj, "list-omap").stdout)
    st["kept_record"] = keep
    st["t"]["corrupted"] = time.time()
    early.save(st, d + "/state.json")
    wait_vt({o: t + T1 + 60 + BOUND + 120 for o, t in v.items()}, "the fixed windows and the bound")
    probe("held", d)
    wait_vt({o: t + INC + 60 + BOUND + 120 for o, t in v.items()}, "the incident window and the bound")
    probe("late", d)
    st["said"] = {"cluster_log": cluster_log(st["t"]["corrupted"] - 120),
                  "osd_log": {o: run("grep -a \"unreadable record\" %s/out/osd.%d.log | tail -2" % (B, o), shell=True, check=False).stdout for o in (0, 1)}}
    st["warning_expected"] = True             # builds with dyn/0007
    (k, val), = keep.items()
    offline(0, lambda obj: setkey(0, obj, k, val.rstrip("\n")))
    offline(1, lambda obj: cot(1, "--pgid", "meta", obj, "rm-omap", "garbage"))
    wait_vt({o: t + BOUND + 60 for o, t in vts().items()}, "the release bound, repaired")
    probe("repaired", d, fsck=True)


def judge(d):
    st = json.load(open(d + "/state.json"))
    base, O = st["baseline"], [int(f[10:-6]) for f in os.listdir(d) if re.match(r"probe-bad-\d+\.jsonl$", f)]
    tags = ["bad", "good"] + ([] if base else ["held", "late", "repaired"])
    res = {"scenario": "d13", "baseline": base, **st["meta"], "malformed": st["bad"], "present": {}}
    left = {}
    for g in tags:
        for o in sorted(O):
            its = [i for x in "fgh" for i in items(lines(d, g, o), st["pools"][x]["id"]) if i["kind"] == "record"]
            have = collections.Counter(i["oid"] for i in its)
            for key, want in st["want"].items():
                if key.endswith("x0") != (g in ("bad", "good")):
                    continue
                mine = [n for h, n in want if h == o]
                left[g, o, key] = (sum(n in have for n in mine), len(mine))
                res["present"].setdefault(g, {}).setdefault(key, {})[o] = "%d/%d" % left[g, o, key]
    full = lambda g, k, os_: all(left[g, o, k][0] == left[g, o, k][1] for o in os_) and sum(left[g, o, k][1] for o in os_) > 0
    none = lambda g, k, os_: all(left[g, o, k][0] == 0 for o in os_)
    ks0, rest = ["f/x0", "g/x0", "h/x0"], [o for o in O if o > 1]
    bad = 0
    for o in O:                              # fixed-mode early releases over every pair of scans
        for a, b in zip([None] + tags, tags):
            bad += rcexpiry(st["fixed"], a and "%s/probe-%s-%d.jsonl" % (d, a, o), "%s/probe-%s-%d.jsonl" % (d, b, o), d, "%s-%d" % (b, o))["early"]
    c = {"malformed_rejected_on_every_osd": all(set(b["policy_state"].values()) == {1} for b in st["bad"]),
         "malformed_error_in_cluster_log": all(len(b["osds_logged_error"]) == len(O) for b in st["bad"]),
         "malformed_releases_nothing": all(full("bad", k, O) for k in ks0),
         "valid_file_releases_all": all(none("good", k, O) for k in ks0), "no_fixed_mode_early": bad == 0}
    if not base:
        ks = ["g/x1", "g/x2", "f/x1", "h/x1"]
        c.update(bad_value_holds_its_pool=all(full(t, k, [0]) for t in ("held", "late") for k in ("g/x1", "g/x2")),
                 bad_value_holds_only_its_pool=all(none("held", k, [0]) for k in ("f/x1", "h/x1")),
                 # an image may have no object on osd.1 (0/0), but each of the three pools must have some
                 bad_key_holds_every_pool=all(left[t, 1, k][0] == left[t, 1, k][1] for t in ("held", "late") for k in ks)
                 and all(any(left["held", 1, k][1] for k in ks if k[0] == x) for x in "fgh"),
                 control_extended_the_triggered=full("held", "g/x1", rest) and none("late", "g/x1", rest),
                 control_released_the_others=all(none("held", k, rest) for k in ks[1:]),
                 repaired_releases_all=all(none("repaired", k, O) for k in ks))
        res["said"], res["corrupt"] = st["said"], st["corrupt"]
        res["unreadable_record_in_cluster_log"] = any("unreadable" in l for l in st["said"]["cluster_log"])
        res["unreadable_record_in_osd_log"] = {o: bool(x) for o, x in st["said"]["osd_log"].items()}
        if st.get("warning_expected"):       # not for the runs on 1c85a27, which has no such line
            w = {}
            for l in st["said"]["cluster_log"]:
                m = re.search(r"\(osd\.(\d+)\).*replicavault: (\d+ unreadable trigger record.*)", l)
                if m:
                    w.setdefault(int(m[1]), []).append(m[2])
            res["unreadable_record_warnings"] = w
            c["unreadable_record_warned_in_cluster_log"] = set(w) == {0, 1} and \
                all("nothing of pool %d is" % st["pools"]["g"]["id"] in x for x in w[0]) and all("nothing of any pool is" in x for x in w[1])
            c["warned_once_per_start"] = all(len(w.get(o, ())) == 3 for o in (0, 1))      # corrupted, "held", "late"
    fs = [json.load(open("%s/probe-%s-%d.json" % (d, tags[-1], o))).get("fsck_rc") for o in O]
    c["fsck_clean"] = fs == [0] * len(O)
    res["checks"], res["pass"] = c, all(c.values())
    early.save(res, d + "/result.json")
    log("d13", "PASS" if res["pass"] else "FAIL", json.dumps(c, indent=1))
    return res["pass"]


def main():
    cmd, d = sys.argv[1], os.path.abspath(sys.argv[2])
    if cmd == "run":
        st = setup(d, "--baseline" in sys.argv)
        try:
            part1(st, d)
            early.save(st, d + "/state.json")
            if not st["baseline"]:
                part2(st, d)
        finally:
            install_policy(st["policy"])     # never leave the malformed file behind
            early.save(st, d + "/state.json")
    return 0 if judge(d) else 1


if __name__ == "__main__":
    sys.exit(main())
