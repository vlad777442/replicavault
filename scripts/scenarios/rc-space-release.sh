#!/usr/bin/env bash
# Space release on the dev cluster (Vlad, 2026-11-20, decision 1): short windows for the
# fill pools' IDs, so their vault items (strays from g06 (i) out/in cycles and r06's autoout,
# later the retired collections of the deleted fill pools) are released; and the root
# cause, [default] 2 days for pools created from now on.
#
#   rc-space-release.sh dryrun POLICY_A POLICY_B FILL_IDS   # scan, dry-run, change nothing
#   rc-space-release.sh apply POLICY DRYRUN_DIR [TAG]        # install, wait, scan, check
#   rc-space-release.sh report POLICY DRYRUN_DIR TAG SETTLE_S # apply's check and report again,
#                                                            # from the kept scans (11-21);
#                                                            # RC_RESCAN_FLOOR=T: scan anew as
#                                                            # sTAG, with apply T's due floor
#
# dryrun: every OSD stopped in turn and scanned (all pools, list only, quick fsck); for
# each candidate policy rcdryrun.py lists the items it makes due that the installed policy
# does not. Scans and lists stay in /data/rc-space/<ts>/ for the apply step. Newly due items
# must be in FILL_IDS and of a kind in RC_DRY_KINDS (default stray; empty: any kind; 11-21,
# the release of the earlier scenario pools' vault, every kind).
# apply: install POLICY, record each OSD's vault time (the due floor), wait RC_BOUND + 60 s,
# scan again, rc_check against the dry-run scan (nothing released early, nothing late), and
# compare the released set with the dry run's list. statfs and ceph df before and after.
source "$(dirname "$0")/rcommon.sh"

STEP=$1; shift
KEEP=/data/rc-space

if [[ $STEP == dryrun ]]; then
  PA=$1 PB=$2 FILL=$3
  rc_init rc-space-dryrun
  D=$KEEP/$TS; mkdir -p "$D"
  cp "$RC_POLICY" "$D/policy-current.conf"; cp "$PA" "$D/policy-A.conf"; cp "$PB" "$D/policy-B.conf"
  echo "$FILL" > "$D/fill-ids.txt"
  rc_statfs "$D/statfs-before.json"
  RC_FSCK=quick rc_scan dry0 ""
  cp "$WORK"/scan-dry0-*.jsonl "$WORK"/scan-dry0-*.err "$WORK"/fsck-dry0-*.txt "$D/"
  for n in $(osd_ids); do
    for c in A B; do
      python3 "$RCS/rcdryrun.py" --current "$D/policy-current.conf" --candidate "$D/policy-$c.conf" \
        --scan "$D/scan-dry0-$n.jsonl" --pools "$FILL" --kinds "${RC_DRY_KINDS-stray}" --list "$D/due-$c-$n.jsonl" \
        > "$D/dry-$c-$n.json" || true
    done
  done
  python3 - "$D" "$OUT" "$TS" $(osd_ids) <<'EOF'
import json, sys
d, out, ts, osds = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4:]
res = {"scenario": "rc-space-dryrun", "timestamp": ts, "keep_dir": d,
       "fill_ids": open(d + "/fill-ids.txt").read().split()[0], "per_osd": {}, "fsck_quick": {}}
for c in "AB":
    tot = {"newly_due": 0, "newly_due_bytes": 0, "by": {}, "expected": True}
    for n in osds:
        r = json.load(open("%s/dry-%s-%s.json" % (d, c, n)))
        res["per_osd"].setdefault(n, {})[c] = {k: r.get(k) for k in
            ("h", "items", "due_now_current", "newly_due", "newly_due_bytes", "expected", "unexpected", "error")}
        res["per_osd"][n]["held_by_pool"] = r.get("held_by_pool")
        tot["expected"] = tot["expected"] and r.get("expected", False)
        tot["newly_due"] += r.get("newly_due", 0)
        tot["newly_due_bytes"] += r.get("newly_due_bytes", 0)
        for g, (k, b) in r.get("by", {}).items():
            t = tot["by"].setdefault(g, [0, 0]); t[0] += k; t[1] += b
    keys = set()
    for n in osds:
        keys |= {(n, l) for l in open("%s/due-%s-%s.jsonl" % (d, c, n))}
    tot["keys"] = len(keys)
    res[c] = tot
    res.setdefault("_keys", {})[c] = keys
res["A_equals_B"] = res["_keys"]["A"] == res["_keys"]["B"]
del res["_keys"]
for n in osds:
    res["fsck_quick"][n] = open("%s/fsck-dry0-%s.txt" % (d, n)).read().strip()
res["pass"] = res["A"]["expected"] and res["A_equals_B"]
json.dump(res, open(out, "w"), indent=1)
print(json.dumps({k: res[k] for k in ("pass", "A_equals_B")}), res["A"]["newly_due"], res["A"]["newly_due_bytes"])
EOF
  rc_keep "rc-space-dryrun-$TS" "$D"/dry-*.json "$D"/policy-*.conf "$D"/fsck-dry0-*.txt "$D"/statfs-before.json
  SCEN_FINISHED=1
  exit 0
fi

# apply_report D TAG CHK SETTLE_S: released set against the dry run's list, statfs, result
apply_report() {
  python3 - "$1" "$2" "$OUT" "$TS" "$3" "$4" $(osd_ids) <<'EOF'
import json, sys
d, tag, out, ts, chk, osds = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4], json.loads(sys.argv[5]), sys.argv[7:]
def keys(path):
    s = set()
    for l in open(path):
        x = json.loads(l); k = x.get("kind")
        if k is None and "vname" in x and not x["vname"].startswith("rvctl_"):
            s.add(("v", x["vname"]))
        elif k == "retired_object":
            s.add(("r", x["pgid"], x["nspace"], x["key"], x["name"], x["snap"]))
        elif k == "retired_collection":
            s.add(("c", x["pgid"]))
    return s
res = {"scenario": "rc-space-apply-" + tag, "timestamp": ts, "keep_dir": d, "check": chk, "per_osd": {},
       "settle_s_after_bound": int(sys.argv[6])}
ok = chk["pass"]
for n in osds:
    before, after = keys("%s/scan-dry0-%s.jsonl" % (d, n)), keys("%s/scan-s%s-%s.jsonl" % (d, tag, n))
    gone = before - after
    want = {tuple(json.loads(l)["key"]) for l in open("%s/due-A-%s.jsonl" % (d, n))}
    r = {"before": len(before), "after": len(after), "released": len(gone), "dry_run_due": len(want),
         "released_not_in_dry_run": len(gone - want), "due_not_released": len(want - gone),
         "fsck_quick": open("%s/fsck-s%s-%s.txt" % (d, tag, n)).read().strip()}
    ok = ok and r["released_not_in_dry_run"] == 0 and r["due_not_released"] == 0
    res["per_osd"][n] = r
for w in ("pre", "post", "after"):
    s = json.load(open("%s/statfs-%s-%s.json" % (d, w, tag)))
    res["statfs_" + w] = {n: v["allocated"] for n, v in s["osd"].items()}
    res["df_" + w] = s["df"]["stats"]
res["pass"] = ok
json.dump(res, open(out, "w"), indent=1)
print(json.dumps({"pass": ok, "per_osd": res["per_osd"]}))
EOF
  rc_keep "rc-space-apply-$2-$TS" "$1"/check-"s$2"-*.json "$1"/fsck-"s$2"-*.txt "$1"/floor-"$2".json "$1"/statfs-*-"$2".json
}

if [[ $STEP == report ]]; then
  P=$1 D=$2 TAG=$3 SETTLE=$4
  rc_init "rc-space-apply-$TAG"
  if [[ ${RC_RESCAN_FLOOR:-} ]]; then
    # a new scan sTAG (quick fsck), checked with the floor of the apply it follows
    for n in $(osd_ids); do cp "$D/scan-dry0-$n.jsonl" "$WORK/"; done
    cp "$D/floor-$RC_RESCAN_FLOOR.json" "$D/floor-$TAG.json"
    RC_FSCK=quick rc_scan "s$TAG" ""
    cp "$WORK"/scan-"s$TAG"-*.jsonl "$WORK"/fsck-"s$TAG"-*.txt "$D/"
    rc_statfs "$D/statfs-pre-$TAG.json"; cp "$D/statfs-pre-$TAG.json" "$D/statfs-post-$TAG.json"
    rc_statfs "$D/statfs-after-$TAG.json"
  fi
  for n in $(osd_ids); do cp "$D/scan-dry0-$n.jsonl" "$D/scan-s$TAG-$n.jsonl" "$WORK/"; done
  cp "$P" "$WORK/policy.conf"
  CHK=$(RC_FLOOR="$D/floor-$TAG.json" rc_check dry0 "s$TAG" "$WORK/policy.conf")
  cp "$WORK"/check-"s$TAG"-*.json "$D/"
  apply_report "$D" "$TAG" "$CHK" "$SETTLE"
  SCEN_FINISHED=1
  exit 0
fi

if [[ $STEP == apply ]]; then
  P=$1 D=$2 TAG=${3:-A}
  rc_init "rc-space-apply-$TAG"
  rc_statfs "$D/statfs-pre-$TAG.json"
  cp "$P" "$WORK/policy.conf"
  rc_policy_set "$WORK/policy.conf"
  sleep 40
  [[ $(rc_wait_policy_state 0 120) != -1 ]] || die "policy state not 0 on every OSD"
  rc_vt_now "$D/floor-$TAG.json"
  log "policy installed; waiting $((RC_BOUND + 60)) s"
  sleep $((RC_BOUND + 60))
  rc_statfs "$D/statfs-post-$TAG.json"
  # more than the bound's 10,000 due objects per OSD: also wait until BlueStore allocated stops
  # falling (two samples 120 s apart within 64 MiB on every OSD), at most 2 h
  local_t0=$SECONDS
  while (( SECONDS - local_t0 < 7200 )); do
    rc_statfs "$WORK/st-a.json"; sleep 120; rc_statfs "$WORK/st-b.json"
    python3 -c 'import json,sys
a, b = (json.load(open(f))["osd"] for f in sys.argv[1:3])
sys.exit(0 if all(abs(a[n]["allocated"] - b[n]["allocated"]) < 64 << 20 for n in a) else 1)' "$WORK/st-a.json" "$WORK/st-b.json" && break
  done
  log "allocated stable after $((SECONDS - local_t0)) s more"
  note_settle=$((SECONDS - local_t0))
  for n in $(osd_ids); do cp "$D/scan-dry0-$n.jsonl" "$WORK/"; done
  RC_FSCK=quick rc_scan "s$TAG" ""
  cp "$WORK"/scan-"s$TAG"-*.jsonl "$WORK"/fsck-"s$TAG"-*.txt "$D/"
  CHK=$(RC_FLOOR="$D/floor-$TAG.json" rc_check dry0 "s$TAG" "$WORK/policy.conf")
  cp "$WORK"/check-"s$TAG"-*.json "$D/"
  rc_statfs "$D/statfs-after-$TAG.json"
  apply_report "$D" "$TAG" "$CHK" "$note_settle"
  SCEN_FINISHED=1
  exit 0
fi
if [[ $STEP == drop ]]; then
  # drop IDS DRYRUN_DIR BEFORE_TAG: delete the live pools among IDS (each must already have a
  # short window in the installed policy), wait for the retired collections' windows, scan,
  # rc_check against scan BEFORE_TAG (nothing early, nothing late), and nothing of IDS left.
  IDS=$1 D=$2 BT=$3
  rc_init rc-space-drop
  [[ $(ceph fsid) == "$RV_EXPECTED_FSID" ]] || die "fsid mismatch"
  cp "$RC_POLICY" "$WORK/policy.conf"
  python3 - "$WORK/policy.conf" "$IDS" "$RCS" <<'EOF' || die "a pool to drop has no short window"
import sys
sys.path.insert(0, sys.argv[3])
import rcexpiry
p = rcexpiry.parse_policy(open(sys.argv[1]).read())
bad = [i for i in map(int, sys.argv[2].split(",")) if max(rcexpiry.windows(p, i)) > 3600]
print("long windows:", bad) if bad else None
sys.exit(1 if bad else 0)
EOF
  ceph osd pool ls detail -f json > "$D/pools-before-drop.json"
  rc_statfs "$D/statfs-pre-drop.json"
  for p in ${IDS//,/ }; do
    name=$(python3 -c 'import json,sys
print("".join(x["pool_name"] for x in json.load(open(sys.argv[1])) if x["pool_id"] == int(sys.argv[2])))' "$D/pools-before-drop.json" "$p")
    [[ -n $name ]] || { log "pool $p: not live"; continue; }
    log "pool rm $p $name"
    ceph osd pool rm "$name" "$name" --yes-i-really-really-mean-it >/dev/null || die "pool rm $name"
  done
  wait_clean 1800 || log "not clean after the deletes"
  rc_vt_now "$D/floor-drop.json"
  log "waiting $((RC_BOUND + 360)) s for the retired collections' windows"
  sleep $((RC_BOUND + 360))
  for n in $(osd_ids); do cp "$D/scan-$BT-$n.jsonl" "$WORK/"; done
  RC_FSCK=quick rc_scan sdrop ""
  cp "$WORK"/scan-sdrop-*.jsonl "$WORK"/fsck-sdrop-*.txt "$D/"
  CHK=$(RC_FLOOR="$D/floor-drop.json" rc_check "$BT" sdrop "$WORK/policy.conf")
  cp "$WORK"/check-sdrop-*.json "$D/"
  rc_statfs "$D/statfs-after-drop.json"
  python3 - "$D" "$IDS" "$OUT" "$TS" "$CHK" $(osd_ids) <<'EOF'
import json, sys
d, ids, out, ts, chk, osds = sys.argv[1], set(map(int, sys.argv[2].split(","))), sys.argv[3], sys.argv[4], json.loads(sys.argv[5]), sys.argv[6:]
res = {"scenario": "rc-space-drop", "timestamp": ts, "keep_dir": d, "ids": sorted(ids), "check": chk, "per_osd": {}}
ok = chk["pass"]
for n in osds:
    left = {}
    for l in open("%s/scan-sdrop-%s.jsonl" % (d, n)):
        x = json.loads(l); k = x.get("kind")
        if k is None and "vname" in x and not x["vname"].startswith("rvctl_"):
            pool = int((x.get("rv") or {}).get("rv.pool", (x.get("rv") or {}).get("rv.ow.pool", -1)))
        elif k in ("retired_object", "retired_collection"):
            pool = int(x["pgid"].split(".")[0])
        else:
            continue
        if pool in ids:
            left[pool] = left.get(pool, 0) + 1
    res["per_osd"][n] = {"left_of_ids": left, "fsck_quick": open("%s/fsck-sdrop-%s.txt" % (d, n)).read().strip()}
    ok = ok and not left
for w in ("pre", "after"):
    s = json.load(open("%s/statfs-%s-drop.json" % (d, w)))
    res["statfs_" + w] = {n: v["allocated"] for n, v in s["osd"].items()}
    res["df_" + w] = s["df"]["stats"]
res["pass"] = ok
json.dump(res, open(out, "w"), indent=1)
print(json.dumps({"pass": ok, "per_osd": res["per_osd"]}))
EOF
  rc_keep "rc-space-drop-$TS" "$D"/check-sdrop-*.json "$D"/fsck-sdrop-*.txt "$D"/floor-drop.json "$D"/statfs-*-drop.json "$D/pools-before-drop.json"
  SCEN_FINISHED=1
  exit 0
fi
die "usage: $0 dryrun POLICY_A POLICY_B FILL_IDS | apply POLICY DRYRUN_DIR [TAG] | drop IDS DRYRUN_DIR BEFORE_TAG"
