#!/usr/bin/env bash
# Fixed-mode state check (CLAUDE.md rule 4): with every pool in fixed mode, the dyn build keeps no
# dyn control object (rvctl_groups, rvctl_triggers) and stores the same policy text as 8fa1b44.
#   scripts/dyn/fixedstate.sh OUTDIR
# Every OSD is stopped in turn (TERM), its meta collection listed offline through a FuseStore
# mount (vault-scan.py --rv-ctl --rv-dyn, no pool's entries), and restarted. Then the build is
# switched to rc-eval, which re-reads the same policy file and rewrites its stored copy; the
# OSD logs after that start must show no policy change line; the scan is repeated, and the
# build switched back to dyn. Result: OUTDIR/fixedstate.json.
set -euo pipefail
source "$(dirname "$0")/env.sh"
rv_require_cluster
OUT=$1; mkdir -p "$OUT"
WORK=$(mktemp -d /data/dyn/fixedstate.XXXX); trap 'rv_rm_work "$WORK"' EXIT
grep -q '^dyn ' /data/dyn/bin/ceph-osd.build || die "start on the dyn build"
sudo -n cp /etc/ceph/replicavault-policy.conf "$OUT/policy-file.conf"
grep -qi 'mode *= *dynamic' "$OUT/policy-file.conf" && die "the policy file has a dynamic pool"
scan() {  # scan TAG
  ceph osd set noout >/dev/null
  for n in $(osd_ids); do
    kill_osd "$n" TERM; mkdir -p "$WORK/mnt$n"
    python3 "$RV_ROOT/scripts/vault-scan.py" "$CEPH_BUILD/bin/ceph-objectstore-tool" "$CEPH_BUILD/dev/osd$n" "$n" "$WORK/mnt$n" \
      --list-only --pools 999999 --rv-ctl --rv-dyn > "$OUT/ctl-$1-osd$n.jsonl" 2> "$WORK/scan-$1-$n.err" \
      || { tail -5 "$WORK/scan-$1-$n.err" >&2; die "scan osd.$n"; }
    restart_osd "$n"
  done
  ceph osd unset noout >/dev/null; wait_clean 600 || die "not clean after scan $1"
}
scan dyn
for n in $(osd_ids); do wc -l < "$CEPH_BUILD/out/osd.$n.log"; done > "$WORK/loglen"
"$RV_ROOT/scripts/dyn/use-build.sh" rc-eval
sleep 120   # rv_policy_check_interval and the first reclaimer pass
i=0; for n in $(osd_ids); do i=$((i + 1)); from=$(sed -n "${i}p" "$WORK/loglen")
  tail -n +"$((from + 1))" "$CEPH_BUILD/out/osd.$n.log" | grep 'replicavault: ' > "$OUT/rc-eval-start-osd$n.log" || true
done
scan rc-eval
"$RV_ROOT/scripts/dyn/use-build.sh" dyn
python3 - "$OUT" $(osd_ids) <<'EOF'
import json, re, sys
out, osds = sys.argv[1], sys.argv[2:]
res = {"osds": {}}
for n in osds:
    r = {}
    for tag in ("dyn", "rc-eval"):
        recs = [json.loads(l) for l in open("%s/ctl-%s-osd%s.jsonl" % (out, tag, n))]
        ctl = [x for x in recs if x.get("kind") == "rv_ctl"][0]
        dyn = [x for x in recs if x.get("kind") == "rv_dyn"]
        r[tag] = {"objects": ctl["objects"], "policy": ctl["policy"],
                  "dyn_objects_missing": all(x["missing"] for x in dyn)}
    log = open("%s/rc-eval-start-osd%s.log" % (out, n)).read().splitlines()
    # policy_changes() lines name a section and what changed; "loaded" names the file
    changes = [l for l in log if re.search(r"replicavault: (pool|default|global|windows|freeze)", l)
               or "shortened" in l or "lengthened" in l]
    r["no_dyn_objects"] = (r["dyn"]["dyn_objects_missing"]
                           and not any(o in ("rvctl_groups", "rvctl_triggers") for o in r["dyn"]["objects"]))
    r["policy_identical"] = r["dyn"]["policy"] is not None and r["dyn"]["policy"] == r["rc-eval"]["policy"]
    r["rc_eval_change_lines"] = changes
    r["pass"] = r["no_dyn_objects"] and r["policy_identical"] and not changes
    res["osds"][n] = r
res["pass"] = all(r["pass"] for r in res["osds"].values())
json.dump(res, open(out + "/fixedstate.json", "w"), indent=1)
print("fixedstate:", "PASS" if res["pass"] else "FAIL",
      {n: (r["no_dyn_objects"], r["policy_identical"], len(r["rc_eval_change_lines"])) for n, r in res["osds"].items()})
sys.exit(0 if res["pass"] else 1)
EOF
