#!/usr/bin/env bash
# Phase 0 smoke (CLAUDE.md Phase 0 step 4), fixed mode: one delete vaulted on the primary and
# the retainer and nowhere else, one overwrite record on both, both released after a short
# window, a deep fsck of every OSD. Everything is checked on disk (vault-scan.py).
#   scripts/dyn/smoke.sh        about 30 min; result in results/dyn/
set -euo pipefail
source "$(dirname "$0")/env.sh"
rv_require_cluster
W=600; BOUND=180
POLICY=/etc/ceph/replicavault-policy.conf
TS=$(date -u +%Y%m%dT%H%M%SZ); D=$RV_ROOT/results/${RV_RESULTS_SUBDIR:-dyn}/smoke-$TS; mkdir -p "$D"
WORK=$(mktemp -d /data/dyn/smoke.XXXX); trap 'rv_rm_work "$WORK"' EXIT
P=smoke-$TS
wait_clean 300 || die "not clean"
ceph osd pool create "$P" 8 8 replicated --autoscale-mode=off >/dev/null
ceph osd pool application enable "$P" rados >/dev/null
PID=$(ceph osd pool ls detail -f json | python3 -c 'import json,sys; print([p["pool_id"] for p in json.load(sys.stdin) if p["pool_name"]==sys.argv[1]][0])' "$P")
{ cat "${DYN_POLICY_BASE:-$RV_ROOT/scripts/dyn/policy-base.conf}"; printf '[pool %s]\nwindows = %ss %ss 0\n' "$PID" $W $W; } > "$WORK/policy"
sudo -n install -o root -g root -m 0644 "$WORK/policy" "$POLICY.new"; sudo -n mv "$POLICY.new" "$POLICY"
wait_clean 300 || die "not clean"
for o in del ow keep; do head -c 4194304 /dev/urandom > "$WORK/$o"; rados -p "$P" put $o "$WORK/$o"; done
read -r -a DA <<<"$(acting_set "$P" del)"; read -r -a OA <<<"$(acting_set "$P" ow)"
now=$(date +%s); s=$(( 600 - now % 600 + 5 )); log "waiting $s s for a new wall epoch"; sleep $s
rados -p "$P" rm del
head -c 65536 /dev/urandom > "$WORK/new"; rados -p "$P" put ow "$WORK/new" --offset 0
T0=$(date +%s)
scan() {  # scan TAG: every OSD stopped in turn, its vault listed offline
  ceph osd set noout >/dev/null
  for n in $(osd_ids); do
    kill_osd "$n" TERM; mkdir -p "$WORK/mnt$n"
    python3 "$RV_ROOT/scripts/vault-scan.py" "$CEPH_BUILD/bin/ceph-objectstore-tool" "$CEPH_BUILD/dev/osd$n" "$n" "$WORK/mnt$n" \
      --rv-clock --list-only --pools "$PID" > "$D/scan-$1-osd$n.jsonl" 2> "$WORK/scan-$1-$n.err" || { tail -5 "$WORK/scan-$1-$n.err" >&2; die "scan osd.$n"; }
    restart_osd "$n"
  done
  ceph osd unset noout >/dev/null; wait_clean 600 || die "not clean after scan"
}
scan s0
w=$(( T0 + 600 + W + BOUND + 60 - $(date +%s) )); log "waiting $w s for the windows and the release bound"; (( w > 0 )) && sleep $w
scan s1
fs=0; ceph osd set noout >/dev/null
for n in $(osd_ids); do
  kill_osd "$n" TERM
  "$CEPH_BUILD/bin/ceph-bluestore-tool" fsck --deep 1 --path "$CEPH_BUILD/dev/osd$n" > "$D/fsck-osd$n.txt" 2>&1 || fs=1
  tail -1 "$D/fsck-osd$n.txt"; restart_osd "$n"
done
ceph osd unset noout >/dev/null; wait_clean 600 || die "not clean after fsck"
live=0; [[ $(get_sha "$P" keep) == $(sha "$WORK/keep") ]] || live=1
# a scan that read nothing must not pass as "released": every file needs its clock line
for f in "$D"/scan-s?-osd*.jsonl; do grep -q '"rv_clock".*"missing": false' "$f" || die "no vault clock in $f"; done
python3 - "$D" "$fs" "$live" "${DA[*]}" "${OA[*]}" "$(rv_ceph_git)" "$RV_EXPECTED_FSID" <<'PY'
import glob, json, re, sys
d, fs, live, da, oa, git, fsid = sys.argv[1:]
da, oa = [int(x) for x in da.split()], [int(x) for x in oa.split()]
def load(tag):
    out = []
    for f in sorted(glob.glob(f"{d}/scan-{tag}-osd*.jsonl")):
        n = int(re.search(r"osd(\d+)", f).group(1))
        for l in open(f):
            x = json.loads(l)
            if "vname" in x and not x["vname"].startswith("rvctl_"):
                a = x["rv"]; out.append((n, a.get("rv.oid") or a.get("rv.ow.oid"), a.get("rv.kind"), a.get("rv.role"), x["vname"][:6] + ("+" if a.get("rv.ow.existed0") == "1" else "")))
    return out
s0, s1 = load("s0"), load("s1")
dele = sorted((n, r) for n, o, k, r, v in s0 if o == "del" and v.startswith("rv1_"))
# existed0=1: the overwrite's record, not the one the object's creation made an epoch earlier
rec = sorted((n, r) for n, o, k, r, v in s0 if o == "ow" and v == "rvow1_+")
hold = lambda a: {(a[0], "primary"), (a[1], "retainer")}
res = {"ceph_git": git, "fsid": fsid, "del_acting": da, "ow_acting": oa, "delete_entries": dele, "records": rec,
       "delete_ok": set(dele) == hold(da) and len(dele) == 2, "record_ok": set(rec) == hold(oa) and len(rec) == 2,
       "left_after_window": s1, "released_ok": not s1, "fsck_ok": fs == "0", "live_ok": live == "0"}
res["pass"] = all(res[k] for k in ("delete_ok", "record_ok", "released_ok", "fsck_ok", "live_ok"))
json.dump(res, open(d + "/result.json", "w"), indent=1); print(json.dumps(res, indent=1)); sys.exit(not res["pass"])
PY
