#!/usr/bin/env python3
"""trigger-recheck.py RESULTDIR: re-judge a trigger.sh run from its saved scans.

A young image is created in the epoch in which it is deleted, so its creation records are
held until two epochs after that epoch's start, and the chain rule holds its entries with
them, in fixed mode too. Checks that this is the only reason they are there, that they are
gone in the last scan, and, with scripts/rcexpiry.py and the fixed windows alone, that
nothing was released early between the scans."""
import collections, json, re, subprocess, sys
d = sys.argv[1]
keep = ("windows", "freeze", "version", "vault_warn_ratio")
lines = [l.strip() for l in open(d + "/policy.conf")]
txt = "".join(l + "\n" for l in lines if l and (l[0] == "[" or l.split("=")[0].strip() in keep))
open(d + "/policy-fixed-keys.conf", "w").write(txt)
young = [l.split()[1] for l in open(d + "/objects.txt") if l.startswith("young")][0].rsplit(".", 1)[0]
pid = re.search(r"pool (\d+)", txt)[1]
res, tot = {"young": young, "osds": {}}, collections.Counter()
for o in range(6):
    scan = lambda t: [json.loads(l) for l in open(f"{d}/scan-{t}-osd{o}.jsonl")]
    X = scan("fixed")
    h = [x["h"] for x in X if x.get("kind") == "rv_clock"][0]
    rec = {x["rv"]["rv.ow.oid"]: int(x["rv"]["rv.ow.start_vt"]) for x in X if x.get("rv", {}).get("rv.ow.pool") == pid}
    n = norec = late = 0
    for rv in (x.get("rv", {}) for x in X):
        if rv.get("rv.pool") == pid and rv.get("rv.kind") == "delete" and rv["rv.oid"].startswith(young + "."):
            n += 1
            s = rec.get(rv["rv.oid"])
            if s is None: norec += 1
            elif h >= s + 1200 * 10**9: late += 1
    left = sum(young in json.dumps(x.get("rv", {})) for x in scan("incident"))
    p = subprocess.run(["python3", "scripts/rcexpiry.py", "--policy", d + "/policy-fixed-keys.conf",
                        "--before", f"{d}/scan-fixed-osd{o}.jsonl", "--after", f"{d}/scan-incident-osd{o}.jsonl"],
                       capture_output=True, text=True)
    early = json.loads(p.stdout)["early"]
    early = len(early) if isinstance(early, list) else early
    res["osds"][o] = {"young_deletes": n, "without_creation_record": norec, "held_past_two_epochs": late,
                      "young_left_after_incident": left, "rcexpiry_early": early}
    tot.update(n=n, bad=norec + late + left + early)
res["pass"] = tot["n"] == 32 and tot["bad"] == 0
json.dump(res, open(d + "/result-recheck.json", "w"), indent=1); print(json.dumps(res, indent=1)); sys.exit(not res["pass"])
