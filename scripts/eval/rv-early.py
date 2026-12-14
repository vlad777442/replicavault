#!/usr/bin/env python3
"""Early-release checker (CLAUDE.md Phase 2 step 4; EVAL_CRITERIA "No early release").

An independent manifest of the vault entries an experiment expects to create, built
from the client side (what was destroyed, where its PG was, every holder's vault clock
around the incident, the policy windows): never from the vault itself. Each holder is
then scanned offline shortly before its entries' earliest possible deadline (presence)
and again after the latest deadline plus the release bound (absence). An end-of-run
scan alone cannot see an entry that vanished early.

  rv-early.py stamp  --out S.json
      every OSD's `rv clock dump` (vault time, epoch), wall time, and every PG's acting
      set. Take one just before the destructive step (S0) and one just after (S1).
  rv-early.py expect --pool NAME --kind delete|record|retired --names FILE
                     --s0 S0.json --s1 S1.json [--policy FILE] [--nspace NS]
                     [--holders OSD:ROLE[,OSD:ROLE...]] --out EXP.json
      FILE: a wl.py manifest (its items) or a JSON list of object names (not for retired).
      --holders names the holders instead of the acting set's retention policy, for entries
      made by a known OSD on a path the policy does not place (E1 campaign 2): role "stray"
      (an OSD's stray removal: T2, or T1 when the OSD was marked lost, so lo uses the shorter
      and hi the longer) or "recovery" (a recovery delete: T1). Matched as vault entries.
      Per expected entry: its holder OSDs, roles, and the deadline bracket per holder in
      vault ns:  lo = vt_S0 + W(role),  hi = vt_S1 + W(role)  (records: also at least
      one epoch past the S0 vault time, the two-epoch hold from the epoch start).
      The chain rule (RC_REPORT §7) can only lengthen a deadline, so lo is a safe floor:
      an entry absent while its holder's vault time is below lo was released early.
  rv-early.py run    --expect EXP.json... --dir DIR [--margin 300] [--bound 600] [--after 120]
                     [--initial]
      the probes: per holder OSD, a scan when its vault time reaches min(lo) - margin
      ("pre"), and one at max(hi) + bound + after ("post"). --initial also scans every
      holder right away (creation). Probes are serialized; each stops the OSD (noout),
      runs vault-scan.py --list-only with the build's ceph-objectstore-tool, restarts it,
      and waits for active+clean. Long-running: start it in the background.
  rv-early.py judge  --expect EXP.json --dir DIR [--bound 600] --out RESULT.json
      per entry and holder: the last observation of presence, the first of absence (vault
      and wall time), the deadline bracket, and a verdict:
        ok          present at a probe below lo, absent at a probe past hi. A release in
                    the gap between that probe and lo is not seen: each entry records the
                    gap (presence_margin_s) and the result its maximum, the resolution
        early       absent at a probe whose vault time is below lo
        straddle    first absence inside [lo, hi + bound] with no presence just before lo
                    (reported with the resolution, not as a pass or a fail)
        late        present at a probe past hi + bound
        never_seen  absent at every probe: not created, or released before the first probe
        unprobed    no probe yet
      Exit 0 iff no entry is early (never_seen counts as early unless --initial showed
      the entry was never created; that is a coverage failure, reported separately).

Observation vault time: a probe's "rv clock dump" just before the stop gives vt_dump;
the OSD then runs at most (stop wall - dump wall) longer, at vault rate 0.999, so the
observation lies in [vt_dump, vt_dump + Δwall]. The offline mount runs the store's vault
clock too (RC_REPORT §8 rule 4); vault-scan's persisted H after the scan is recorded.
The reclaimer runs only in the OSD (OSD::rv_reclaim_start), never under the tool.
"""
import argparse
import json
import os
import subprocess
import sys
import time

NS = 10**9
HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(REPO, "scripts"))
import pgmap  # noqa: E402  (local object -> PG, identical to Ceph's for rjenkins)
from rcexpiry import parse_policy, windows, frozen  # noqa: E402

CEPH = os.environ.get("CEPH", "/usr/local/bin/ceph")
STATE = "/etc/ceph/rv-eval.state"
POLICY = "/etc/ceph/replicavault-policy.conf"
SCAN_FILES = [os.path.join(REPO, "scripts", f) for f in ("vault-scan.py", "rvdigest.py")]
REMOTE = "/usr/local/lib/rv-scan"


def sh(cmd, check=True, timeout=600):
    if cmd[0] in ("ssh", "scp") and os.geteuid() == 0 and os.environ.get("SUDO_USER"):
        cmd = ["sudo", "-u", os.environ["SUDO_USER"]] + cmd   # root on node0 has no node keys
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if check and r.returncode != 0:
        raise RuntimeError("%s: rc=%d %s" % (" ".join(cmd), r.returncode, r.stderr.strip()[-300:]))
    return r


def cj(*args):
    return json.loads(sh([CEPH] + list(args) + ["-f", "json"]).stdout)


def fsid_check():
    st = dict(l.strip().split("=", 1) for l in open(STATE) if "=" in l)
    got = sh([CEPH, "fsid"]).stdout.strip()
    if got != st["fsid"]:
        sys.exit("cluster fsid %s is not the primary's %s" % (got, st["fsid"]))
    return st


def clock(osd):
    t0 = time.time()
    r = sh([CEPH, "tell", "osd.%s" % osd, "rv", "clock", "dump", "-f", "json"], check=False, timeout=60)
    t1 = time.time()
    if r.returncode != 0:
        return {"error": r.stderr.strip()[-200:], "wall0": t0, "wall1": t1}
    c = json.loads(r.stdout)
    c.update(wall0=t0, wall1=t1)
    return c


def save(obj, path):
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(obj, f, indent=1)
    os.replace(tmp, path)


# ---------------------------------------------------------------- stamp
def cmd_stamp(a):
    st = fsid_check()
    osds = [str(o["osd"]) for o in cj("osd", "dump")["osds"] if o["up"]]
    w0 = time.time()
    clocks = {o: clock(o) for o in osds}
    pgs = cj("pg", "dump", "pgs_brief")
    pgs = pgs.get("pg_stats", pgs) if isinstance(pgs, dict) else pgs
    pools = {p["pool_name"]: {"id": p["pool_id"], "pg_num": p["pg_num"]}
             for p in cj("osd", "pool", "ls", "detail")}
    save({"fsid": st["fsid"], "build": st.get("build"), "wall_start": w0, "wall_end": time.time(),
          "epoch": cj("osd", "dump")["epoch"], "clocks": clocks, "pools": pools,
          "acting": {p["pgid"]: {"acting": p["acting"], "primary": p["acting_primary"]} for p in pgs}},
         a.out)
    bad = [o for o, c in clocks.items() if "error" in c]
    print("stamp: %d OSDs%s" % (len(clocks), (", no vault clock on " + ",".join(bad)) if bad else ""))


# ---------------------------------------------------------------- expect
def holders(acting, primary, policy):
    """[(osd, role)] for one PG, as replicavault::retainer_osd and RVRetainPolicy decide."""
    order = [primary] + [o for o in acting if o != primary and o >= 0]
    ret = order[1] if len(order) > 1 else primary
    if policy == "primary":
        return [(primary, "primary")]
    if policy == "replica":
        return [(acting[1], "retainer")] if len(acting) > 1 else []
    if policy == "all":
        return [(primary, "primary")] + [(o, "retainer") for o in order[1:]]
    if ret == primary:
        return [(primary, "primary+retainer")]
    return [(primary, "primary"), (ret, "retainer")]


def window(pol, pool_id, kind, role):
    t1, t2, _ = windows(pol, pool_id)
    if kind == "retired" or role == "recovery":
        return t1
    return max(t1 if "primary" in role else 0, t2 if "retainer" in role else 0)


def window_bounds(pol, pool_id, kind, role):
    """(window for lo, window for hi): one window, except a stray entry's, which is T2 or T1
    (rv.stray_lost) depending on the OSD's lost mark relative to the PG's last update."""
    if role == "stray":
        t1, t2, _ = windows(pol, pool_id)
        return min(t1, t2), max(t1, t2)
    w = window(pol, pool_id, kind, role)
    return w, w


def cmd_expect(a):
    s0, s1 = json.load(open(a.s0)), json.load(open(a.s1))
    if s0["fsid"] != s1["fsid"]:
        sys.exit("stamps from different clusters")
    if not os.path.exists(a.policy):   # node0 has none: the OSD hosts' copy (create-cluster.sh)
        txt = sh(["ssh", "-n", "root@node1", "cat " + POLICY]).stdout
        a.policy = os.path.join(os.path.dirname(os.path.abspath(a.out)), "policy-node1.conf")
        with open(a.policy, "w") as f:
            f.write(txt)
    pol = parse_policy(open(a.policy).read())
    pool = s0["pools"][a.pool]
    pid, pgn = pool["id"], pool["pg_num"]
    retain = a.retain_policy
    names = []
    if a.kind != "retired":
        x = json.load(open(a.names))
        names = sorted(x["items"]) if isinstance(x, dict) else sorted(x)
    if a.kind == "retired":   # one retired collection per PG on every acting member
        targets = [("pg", pg) for pg in s0["acting"] if pg.split(".")[0] == str(pid)]
    else:
        targets = [("obj", n) for n in names]
    entries = []
    for typ, t in targets:
        if typ == "obj":
            pg = pgmap.pg_of(pid, pgn, t, a.nspace)
        else:
            pg = t
        act = s0["acting"][pg]
        if a.holders:
            hs = [(int(x.split(":")[0]), x.split(":")[1]) for x in a.holders.split(",")]
        elif a.kind == "retired":
            hs = [(o, "retired") for o in act["acting"]]
        else:
            hs = holders(act["acting"], act["primary"], retain)
        per = {}
        for osd, role in hs:
            c0, c1 = s0["clocks"].get(str(osd), {}), s1["clocks"].get(str(osd), {})
            if "vt_ns" not in c0 or "vt_ns" not in c1:
                per[str(osd)] = {"role": role, "error": "no vault clock in a stamp"}
                continue
            w, w_hi = window_bounds(pol, pid, a.kind, role)
            lo, hi = c0["vt_ns"] + w * NS, c1["vt_ns"] + w_hi * NS
            if a.kind == "record":   # never before epoch start + 2 epochs >= vt_S0 + 1 epoch
                es = c0.get("epoch_seconds", 0)
                lo, hi = max(lo, c0["vt_ns"] + es * NS), max(hi, c1["vt_ns"] + 2 * es * NS)
            fz = frozen(pol, pid)
            per[str(osd)] = {"role": role, "window_s": w, "lo": None if fz else lo,
                             "hi": None if fz else hi, "frozen": fz,
                             "vt_s0": c0["vt_ns"], "vt_s1": c1["vt_ns"], "wall_s1": c1["wall1"]}
        entries.append({"kind": a.kind, "pool": pid, "nspace": a.nspace,
                        "name": t if typ == "obj" else None, "pgid": pg, "holders": per})
    save({"fsid": s0["fsid"], "pool": a.pool, "pool_id": pid, "kind": a.kind,
          "retain_policy": retain, "holders_given": a.holders, "policy_file": a.policy,
          "policy_text": open(a.policy).read(), "s0": a.s0, "s1": a.s1,
          "incident_wall": [s0["wall_start"], s1["wall_end"]], "entries": entries}, a.out)
    hold = {}
    for e in entries:
        for o in e["holders"]:
            hold[o] = hold.get(o, 0) + 1
    print("expect: %d %s entries, %d holder copies on OSDs %s" % (
        len(entries), a.kind, sum(hold.values()), ",".join(sorted(hold, key=int))))


# ---------------------------------------------------------------- probes
def host_of(osd):
    return cj("osd", "find", str(osd))["host"]


def settled(state):
    """A PG state that is safe to treat as clean: active and clean (in Ceph, clean already
    means every replica present and up == acting). Extra flags such as +scrubbing,
    +snaptrim_error or +inconsistent do not block: c2/s2/r4 had one fully replicated
    active+clean+snaptrim_error PG on a B1 pool, and an exact 'active+clean' test burned
    every per-OSD wait (8 x 30 min) until the RV export timed out. Degraded, undersized,
    peering, remapped, backfilling or stale PGs still block."""
    p = state.split("+")
    return "active" in p and "clean" in p and "stale" not in p


def wait_clean(timeout=900):
    t_end = time.time() + timeout
    while time.time() < t_end:
        s = cj("pg", "stat")
        n = s.get("num_pgs") or s.get("pg_summary", {}).get("num_pgs")
        by = s.get("num_pg_by_state") or s.get("pg_summary", {}).get("num_pg_by_state", [])
        clean = sum(x["num"] for x in by if settled(x["name"]))
        if n and clean == n:
            return True
        time.sleep(3)
    return False


def probe(osd, pools, tag, d):
    """Stop osd, scan its vault (list only), restart. Writes d/probe-<tag>-<osd>.{jsonl,json}."""
    h = host_of(osd)
    for f in SCAN_FILES:
        sh(["scp", "-q", f, "root@%s:/tmp/" % h])
    sh(["ssh", "-n", "root@" + h, "install -d %s && install -m 0644 %s %s/" % (
        REMOTE, " ".join("/tmp/" + os.path.basename(f) for f in SCAN_FILES), REMOTE)])
    out = os.path.join(d, "probe-%s-%s" % (tag, osd))
    rec = {"osd": osd, "host": h, "tag": tag}
    sh([CEPH, "osd", "set", "noout"])
    try:
        rec["dump"] = clock(osd)
        rec["stop_begin"] = time.time()
        sh(["ssh", "-n", "root@" + h, "systemctl stop rv-ceph@osd.%s" % osd], timeout=300)
        rec["stopped"] = time.time()
        r = sh(["ssh", "-n", "root@" + h,
                ". /usr/local/lib/rv-env; mnt=/var/tmp/rv-scan-%s; "
                "python3 %s/vault-scan.py $(command -v ceph-objectstore-tool) /var/lib/ceph/osd/ceph-%s %s $mnt "
                "--retired --rv-clock --list-only --pools %s" % (osd, REMOTE, osd, osd, ",".join(map(str, pools)))],
               check=False, timeout=3600)
        rec["scanned"] = time.time()
        rec["scan_rc"] = r.returncode
        rec["scan_err"] = r.stderr[-500:]
        with open(out + ".jsonl", "w") as f:
            f.write(r.stdout)
    finally:
        sh(["ssh", "-n", "root@" + h, "systemctl start rv-ceph@osd.%s" % osd], check=False, timeout=300)
        rec["started"] = time.time()
        for _ in range(100):
            if any(o["osd"] == int(osd) and o["up"] for o in cj("osd", "dump")["osds"]):
                break
            time.sleep(3)
        sh([CEPH, "osd", "unset", "noout"], check=False)
    rec["clean"] = wait_clean()
    rec["dump_after"] = clock(osd)
    if "vt_ns" in rec["dump"]:
        dt = max(0.0, rec["stopped"] - rec["dump"]["wall1"])
        rec["obs_lo"] = rec["dump"]["vt_ns"]
        rec["obs_hi"] = rec["dump"]["vt_ns"] + int(dt * NS)
    save(rec, out + ".json")
    print("probe %s osd.%s on %s: scan rc=%d, %.0f s down, %s" % (
        tag, osd, h, rec["scan_rc"], rec["started"] - rec["stop_begin"],
        "clean" if rec["clean"] else "NOT clean"), flush=True)
    return rec


def per_osd(exp):
    """{osd: [lo...]}, {osd: max hi}"""
    los, hi = {}, {}
    for e in exp["entries"]:
        for o, x in e["holders"].items():
            if x.get("lo") is None:
                continue
            los.setdefault(o, []).append(x["lo"])
            hi[o] = max(hi.get(o, x["hi"]), x["hi"])
    return los, hi


def pre_targets(los, margin):
    """One pre-probe per cluster of deadlines: a deadline more than `margin` after the
    cluster's first starts a new cluster (e.g. retainer T2 and primary T1 entries), so
    every entry is seen at most about `margin` before its own earliest deadline."""
    out, start = [], None
    for l in sorted(los):
        if start is None or l - start > margin * NS:
            start = l
            out.append(l - margin * NS)
    return out


def cmd_run(a):
    fsid_check()
    exps = [json.load(open(f)) for f in a.expect]
    os.makedirs(a.dir, exist_ok=True)
    lo, hi = {}, {}
    for exp in exps:   # one probe schedule for every manifest: no two probes at once
        l, h = per_osd(exp)
        for o in l:
            lo.setdefault(o, []).extend(l[o])
            hi[o] = max(hi.get(o, h[o]), h[o])
    pools = sorted({exp["pool_id"] for exp in exps})
    if a.initial:
        for o in sorted(lo, key=int):
            probe(o, pools, "initial", a.dir)
    todo = sorted([(t, "pre%d" % i, o) for o in lo for i, t in enumerate(pre_targets(lo[o], a.margin))] +
                  [(hi[o] + (a.bound + a.after) * NS, "post", o) for o in hi])
    log = open(os.path.join(a.dir, "run.jsonl"), "a")
    for target, tag, o in todo:
        while True:
            c = clock(o)
            if "vt_ns" not in c:
                time.sleep(10)
                continue
            left = (target - c["vt_ns"]) / NS
            if left <= 0:
                break
            time.sleep(min(max(left / 0.999, 1), 60))
        late = (c["vt_ns"] - target) / NS
        log.write(json.dumps({"t": time.time(), "osd": o, "tag": tag, "target": target,
                              "vt": c["vt_ns"], "late_s": late}) + "\n")
        log.flush()
        probe(o, pools, tag, a.dir)


# ---------------------------------------------------------------- judge
def present(scan, e):
    """Is e's vault entry (or retired collection) in this scan's lines?"""
    for x in scan:
        if e["kind"] == "retired":
            if x.get("kind") == "retired_collection" and x.get("pgid") == e["pgid"]:
                return True
            continue
        rv = x.get("rv")
        if not rv:
            continue
        if e["kind"] == "delete" and x["vname"].startswith("rv1_"):
            if rv.get("rv.oid") == e["name"] and rv.get("rv.nspace", "") == e["nspace"] \
                    and int(rv.get("rv.pool", -1)) == e["pool"]:
                return True
        if e["kind"] == "record" and x["vname"].startswith("rvow1_"):
            if rv.get("rv.ow.oid") == e["name"] and rv.get("rv.ow.nspace", "") == e["nspace"] \
                    and int(rv.get("rv.ow.pool", -1)) == e["pool"]:
                return True
    return False


def cmd_judge(a):
    exp = json.load(open(a.expect))
    probes = {}
    for f in sorted(os.listdir(a.dir)):
        if f.startswith("probe-") and f.endswith(".json"):
            p = json.load(open(os.path.join(a.dir, f)))
            if p.get("scan_rc") != 0 or "obs_lo" not in p:
                continue
            p["lines"] = [json.loads(l) for l in open(os.path.join(a.dir, f[:-5] + ".jsonl")) if l.strip()]
            probes.setdefault(str(p["osd"]), []).append(p)
    for v in probes.values():
        v.sort(key=lambda p: p["obs_lo"])
    counts, rows, bad = {}, [], 0
    for e in exp["entries"]:
        for o, h in e["holders"].items():
            obs = [(p, present(p["lines"], e)) for p in probes.get(o, [])]
            r = {"name": e["name"], "pgid": e["pgid"], "osd": o, "role": h["role"],
                 "lo": h.get("lo"), "hi": h.get("hi"), "frozen": h.get("frozen", False)}
            pres = [p for p, ok in obs if ok]
            absn = [p for p, ok in obs if not ok]
            if pres:
                lp = pres[-1]
                r["last_presence"] = {"tag": lp["tag"], "vt": [lp["obs_lo"], lp["obs_hi"]], "wall": lp["stopped"]}
            after = [p for p in absn if not pres or p["obs_lo"] > pres[-1]["obs_lo"]]
            if after:
                fa = after[0]
                r["first_absence"] = {"tag": fa["tag"], "vt": [fa["obs_lo"], fa["obs_hi"]], "wall": fa["stopped"]}
            lo, hi = h.get("lo"), h.get("hi")
            if not obs:
                v = "unprobed"
            elif lo is None:
                v = "early" if absn and pres and absn[-1]["obs_lo"] > pres[0]["obs_lo"] else ("never_seen" if not pres else "ok_frozen")
            elif any(p["obs_hi"] < lo for p in absn):
                v = "early"
            elif not pres:
                v = "never_seen"
            elif pres[-1]["obs_lo"] >= hi + a.bound * NS:
                v = "late"
            elif "first_absence" in r and pres[-1]["obs_hi"] < lo and r["first_absence"]["vt"][0] >= hi:
                v = "ok"
            elif "first_absence" in r:
                v = "straddle"
            else:
                v = "present"   # not yet past its deadline at the last probe
            if "last_presence" in r and "first_absence" in r:
                r["resolution_s"] = (r["first_absence"]["vt"][1] - r["last_presence"]["vt"][0]) / NS
            if lo is not None and "last_presence" in r:
                r["presence_margin_s"] = (lo - r["last_presence"]["vt"][1]) / NS
            r["verdict"] = v
            counts[v] = counts.get(v, 0) + 1
            bad += v == "early"
            rows.append(r)
    initial = any(p["tag"] == "initial" for v in probes.values() for p in v)
    never = counts.get("never_seen", 0)
    margins = [r["presence_margin_s"] for r in rows if r["verdict"] == "ok" and "presence_margin_s" in r]
    out = {"expect": a.expect, "fsid": exp["fsid"], "kind": exp["kind"], "counts": counts,
           # an "ok" entry was seen present presence_margin_s (vault) before its earliest
           # deadline: a release inside that margin would not be seen. The largest is the
           # check's resolution for this manifest
           "presence_margin_max_s": max(margins) if margins else None,
           "early": bad, "never_seen": never, "initial_probe": initial,
           "pass": bad == 0 and (never == 0 or initial),
           "probes": {o: [{k: p[k] for k in ("tag", "obs_lo", "obs_hi", "stopped", "scan_rc", "clean")}
                          for p in v] for o, v in probes.items()},
           "entries": rows}
    save(out, a.out)
    print(json.dumps({k: out[k] for k in ("counts", "early", "never_seen", "presence_margin_max_s", "pass")}))
    sys.exit(0 if out["pass"] else 1)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="cmd", required=True)
    p = sp.add_parser("stamp")
    p.add_argument("--out", required=True)
    p.set_defaults(f=cmd_stamp)
    p = sp.add_parser("expect")
    p.add_argument("--pool", required=True)
    p.add_argument("--kind", required=True, choices=["delete", "record", "retired"])
    p.add_argument("--names")
    p.add_argument("--nspace", default="")
    p.add_argument("--s0", required=True)
    p.add_argument("--s1", required=True)
    p.add_argument("--policy", default=POLICY)
    p.add_argument("--retain-policy", default="both", choices=["both", "primary", "replica", "all"])
    p.add_argument("--holders", help="OSD:ROLE[,...] instead of the policy's holders (roles: stray, recovery)")
    p.add_argument("--out", required=True)
    p.set_defaults(f=cmd_expect)
    p = sp.add_parser("run")
    p.add_argument("--expect", required=True, nargs="+")
    p.add_argument("--dir", required=True)
    p.add_argument("--margin", type=int, default=300, help="vault s before the earliest deadline")
    p.add_argument("--bound", type=int, default=600)
    p.add_argument("--after", type=int, default=120)
    p.add_argument("--initial", action="store_true")
    p.set_defaults(f=cmd_run)
    p = sp.add_parser("judge")
    p.add_argument("--expect", required=True)
    p.add_argument("--dir", required=True)
    p.add_argument("--bound", type=int, default=600)
    p.add_argument("--out", required=True)
    p.set_defaults(f=cmd_judge)
    a = ap.parse_args()
    a.f(a)


if __name__ == "__main__":
    main()
