#!/usr/bin/env bash
# Development check of eligibility, triggers and extensions on a real cluster (Phase 2 steps
# 3-4; not a gate scenario). One dynamic pool, w = 60 s, L = 24 min, fixed windows 3 min,
# incident 20 min. Three images of 64 MiB:
#   old    aged past L; on the way renamed, moved to the trash and restored, and one OSD
#          SIGKILLed; then removed with `rbd rm`
#   young  created just before, and removed at the same time
#   quiet  aged like old; one object of 64 KiB removed at the same time (under the threshold)
# Expected, from offline scans after a SIGKILL of every OSD: a trigger for `old` only, on every
# OSD that retains its data; after the fixed windows every entry of old is on both holders,
# and none of quiet's on any; after the incident window, none of old either. Young's entries may
# outlive their window with their creation records; trigger-recheck.py judges those.
#   scripts/dyn/trigger.sh       needs the dyn build (use-build.sh dyn); about 75 min
set -euo pipefail
source "$(dirname "$0")/env.sh"
rv_require_cluster
[[ $(rv_build) == dyn ]] || die "the dyn build is not installed"
POLICY=/etc/ceph/replicavault-policy.conf
TS=$(date -u +%Y%m%dT%H%M%SZ); D=$RV_ROOT/results/dyn/trigger-$TS; mkdir -p "$D"
WORK=$(mktemp -d /data/dyn/trigger.XXXX); trap 'rv_rm_work "$WORK"' EXIT
rbd() { "$CEPH_BUILD/bin/rbd" -c "$CEPH_CONF" "$@" 2>/dev/null; }
put_policy() { sudo -n install -o root -g root -m 0644 "$1" "$POLICY.new"; sudo -n mv "$POLICY.new" "$POLICY"; }
scan() {
  ceph osd set noout >/dev/null
  for n in $(osd_ids); do
    kill_osd "$n" KILL; mkdir -p "$WORK/mnt$n"
    python3 "$RV_ROOT/scripts/vault-scan.py" "$CEPH_BUILD/bin/ceph-objectstore-tool" "$CEPH_BUILD/dev/osd$n" "$n" "$WORK/mnt$n" \
      --rv-clock --rv-dyn --list-only > "$D/scan-$1-osd$n.jsonl" 2> "$WORK/err" || { tail -5 "$WORK/err" >&2; die "scan osd.$n"; }
    restart_osd "$n"; wait_clean 600 || die "not clean"
  done
  ceph osd unset noout >/dev/null
}
prefix() { rbd info "$P/$1" --format json | python3 -c 'import json,sys; print(json.load(sys.stdin)["block_name_prefix"])'; }
ev() { echo "$(date +%s) $*" | tee -a "$D/events.txt" >&2; }
P=trg-$TS
ceph osd pool create "$P" 16 16 replicated --autoscale-mode=off >/dev/null; rbd pool init "$P"
PID=$(ceph osd pool ls detail -f json | python3 -c 'import json,sys; print([p["pool_id"] for p in json.load(sys.stdin) if p["pool_name"]==sys.argv[1]][0])' "$P")
{ cat "$RV_ROOT/scripts/dyn/policy-base.conf"
  printf '[pool %s]\nwindows = 3m 3m 0\nmode = dynamic\ngroup = rbd\nw = 60s\nhistory = 24m\nincident = 20m\ncap = 10G\n' "$PID"; } > "$WORK/dyn"
put_policy "$WORK/dyn"; cp "$WORK/dyn" "$D/policy.conf"
wait_clean 300 || die "not clean"; sleep 45
head -c $((64 << 20)) /dev/urandom > "$WORK/img"
imp() { rbd import --image-feature layering --no-progress "$WORK/img" "$P/$1"; ev "created $1 $(prefix "$1")"; }
imp old; imp quiet
OLD=$(prefix old); QUIET=$(prefix quiet)
small=$QUIET.00000000000000ff; head -c 65536 /dev/urandom > "$WORK/64k"; rados -p "$P" put "$small" "$WORK/64k"
sleep 600
rbd rename "$P/old" "$P/renamed"; rbd trash mv "$P/renamed"
rbd trash restore -p "$P" "${OLD#rbd_data.}" --image restored
[[ $(prefix restored) == "$OLD" ]] || die "the prefix changed"
ev "renamed, trashed, restored"
victim=$(acting_set "$P" "$OLD.0000000000000000" | cut -d' ' -f1)
kill_osd "$victim" KILL; restart_osd "$victim"; wait_clean 600 || die "not clean"; ev "osd.$victim killed and restarted"
# L, one census period, and the vault clock's hold at the restart
sleep $(( 24 * 60 + 206 + 120 - 600 ))
imp young; YOUNG=$(prefix young); sleep 5
for x in old:$OLD young:$YOUNG; do for i in $(seq 0 15); do o=$(printf '%s.%016x' "${x#*:}" "$i"); echo "${x%%:*} $o $(acting_set "$P" "$o")"; done; done > "$D/objects.txt"
echo "quiet $small $(acting_set "$P" "$small")" >> "$D/objects.txt"
ev "destroying"
rbd rm --no-progress "$P/restored" || die "rbd rm"; rbd rm --no-progress "$P/young" || die "rbd rm"; rados -p "$P" rm "$small"
ev "destroyed"
sleep $(( 180 + 180 )); ev "scan after the fixed windows"; scan fixed
sleep $(( 20 * 60 )); ev "scan after the incident window"; scan incident
put_policy "$RV_ROOT/scripts/dyn/policy-base.conf"
python3 - "$D" "$PID" "$OLD" "$YOUNG" "$QUIET" "$(rv_ceph_git)" "$RV_EXPECTED_FSID" <<'PY'
import glob, json, sys
d, pid, old, young, quiet, git, fsid = sys.argv[1:]
want = {}
for l in open(d + "/objects.txt"):
    f = l.split(); want.setdefault(f[0], set()).update((int(o), f[1]) for o in f[2:4])
def load(tag):
    ent, trg, seen = set(), {}, {}
    for p in sorted(glob.glob(f"{d}/scan-{tag}-osd*.jsonl")):
        for x in map(json.loads, open(p)):
            if x.get("kind") == "rv_dyn" and not x["missing"]:
                for k, v in x["omap"].items():
                    f = k.split(".")
                    if f[0] == "t" and f[1] == pid: trg.setdefault(bytes.fromhex(f[2]).decode(), []).append([x["osd"], v])
                    if f[0] == "s" and f[1] == pid: seen.setdefault(bytes.fromhex(f[2]).decode(), {})[x["osd"]] = int(v)
            rv = x.get("rv") or {}
            if rv.get("rv.pool") == pid and rv.get("rv.kind") == "delete": ent.add((x["osd"], rv["rv.oid"]))
    return ent, trg, seen
(e1, t1, seen), (e2, t2, _) = load("fixed"), load("incident")
data = lambda e, g: {x for x in e if x[1].startswith(g + ".")}
holders = {o for o, _ in want["old"]}
res = {"ceph_git": git, "fsid": fsid, "pool": int(pid), "holders_of_old": sorted(holders), "triggers": t1,
       "seen_vt": seen,
       "trigger_old_only": set(t1) == {old} and {o for o, _ in t1[old]} == holders,
       "old_kept_on_both_holders": data(e1, old) == want["old"],
       "old_expected": len(want["old"]), "old_found": len(data(e1, old)),
       "young_left": len(data(e1, young)), "quiet_left": len(data(e1, quiet)),
       "old_left_after_incident": len(data(e2, old))}
res["pass"] = (res["trigger_old_only"] and res["old_kept_on_both_holders"] and
               not (res["quiet_left"] or res["old_left_after_incident"]))
json.dump(res, open(d + "/result.json", "w"), indent=1); print(json.dumps(res, indent=1)); sys.exit(not res["pass"])
PY
python3 "$RV_ROOT/scripts/dyn/trigger-recheck.py" "$D"
