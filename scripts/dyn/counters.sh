#!/usr/bin/env bash
# Development check of the per-group counters on a real cluster (Phase 2 step 1-2; not a gate
# scenario). The bytes each OSD must have counted per image are computed from the client's own
# writes and the PG map, and compared with rvctl_groups read from disk after a SIGKILL.
#   scripts/dyn/counters.sh      needs the dyn build (use-build.sh dyn); about 30 min
set -euo pipefail
source "$(dirname "$0")/env.sh"
rv_require_cluster
[[ $(rv_build) == dyn ]] || die "the dyn build is not installed"
POLICY=/etc/ceph/replicavault-policy.conf
TS=$(date -u +%Y%m%dT%H%M%SZ); D=$RV_ROOT/results/dyn/counters-$TS; mkdir -p "$D"
WORK=$(mktemp -d /data/dyn/counters.XXXX); trap 'rv_rm_work "$WORK"' EXIT
rbd() { "$CEPH_BUILD/bin/rbd" -c "$CEPH_CONF" "$@" 2>/dev/null; }
put_policy() { sudo -n install -o root -g root -m 0644 "$1" "$POLICY.new"; sudo -n mv "$POLICY.new" "$POLICY"; }
scan() {  # scan TAG SIGNAL: each OSD stopped in turn, control objects and entries listed
  ceph osd set noout >/dev/null
  for n in $(osd_ids); do
    kill_osd "$n" "$2"; mkdir -p "$WORK/mnt$n"
    python3 "$RV_ROOT/scripts/vault-scan.py" "$CEPH_BUILD/bin/ceph-objectstore-tool" "$CEPH_BUILD/dev/osd$n" "$n" "$WORK/mnt$n" \
      --rv-clock --rv-dyn --list-only > "$D/scan-$1-osd$n.jsonl" 2> "$WORK/err" || { tail -5 "$WORK/err" >&2; die "scan osd.$n"; }
    restart_osd "$n"; wait_clean 600 || die "not clean"
  done
  ceph osd unset noout >/dev/null
}
# 1. every pool in fixed mode: no trace
cp "$RV_ROOT/scripts/dyn/policy-base.conf" "$WORK/fixed"; put_policy "$WORK/fixed"; sleep 45
scan fixed TERM
# 2. one dynamic pool, three images
P=cnt-$TS
ceph osd pool create "$P" 16 16 replicated --autoscale-mode=off >/dev/null; rbd pool init "$P"
PID=$(ceph osd pool ls detail -f json | python3 -c 'import json,sys; print([p["pool_id"] for p in json.load(sys.stdin) if p["pool_name"]==sys.argv[1]][0])' "$P")
{ cat "$WORK/fixed"; printf '[pool %s]\nmode = dynamic\ngroup = rbd\nincident = 4h\ncap = 10G\n' "$PID"; } > "$WORK/dyn"; put_policy "$WORK/dyn"
wait_clean 300 || die "not clean"; sleep 45
head -c $((64 << 20)) /dev/urandom > "$WORK/img"
declare -A ID
for i in a b c; do
  rbd import --image-feature layering --no-progress "$WORK/img" "$P/$i"
  ID[$i]=$(rbd info "$P/$i" --format json | python3 -c 'import json,sys; print(json.load(sys.stdin)["block_name_prefix"])')
done
rados -p rvtest put cntdel "$WORK/img"
# what is written now must predate the epoch in which it is destroyed
s=$(( 600 - $(date +%s) % 600 + 5 )); log "waiting $s s for a new wall epoch"; sleep $s
E0=$(( $(date +%s) / 600 ))
obj() { printf '%s.%016x' "${ID[$1]}" "$2"; }
: > "$WORK/ops"
note() { echo "$1 $2 $3 $(acting_set "$P" "$2")" >> "$WORK/ops"; }  # KIND OBJECT BYTES ACTING
head -c $((4 << 20)) /dev/urandom > "$WORK/4m"; head -c 65536 /dev/urandom > "$WORK/64k"
for i in 0 1 2 3 4 5 6 7; do o=$(obj a $i); rados -p "$P" put "$o" "$WORK/4m" --offset 0; note ow "$o" $((4 << 20)); done
o=$(obj a 9); rados -p "$P" put "$o" "$WORK/64k" --offset 131072; note ow "$o" 65536
rados -p "$P" put "$o" "$WORK/64k" --offset 131072       # same bytes again: not counted twice
for i in $(seq 0 15); do note del "$(obj b $i)" $((4 << 20)); done
rbd rm --no-progress "$P/b" || die "rbd rm"
rados -p rvtest rm cntdel                                # fixed pool: not counted
[[ $(( $(date +%s) / 600 )) == "$E0" ]] || die "epoch rolled during the operations; rerun"
cp "$WORK/ops" "$D/client-ops.txt"
log "waiting 20 s for the flush, then SIGKILL"; sleep 20
scan kill KILL
python3 - "$D" "$PID" "${ID[a]}" "${ID[b]}" "${ID[c]}" "$(rv_ceph_git)" "$RV_EXPECTED_FSID" <<'PY'
import collections, glob, json, re, sys
d, pid, a, b, c, git, fsid = sys.argv[1:]
want, got = collections.Counter(), collections.Counter()
for l in open(d + "/client-ops.txt"):
    f = l.split(); kind, obj, n, acting = f[0], f[1], int(f[2]), [int(x) for x in f[3:]]
    for o in acting[:2]: want[(o, obj.rsplit(".", 1)[0], kind)] += n
res = {"ceph_git": git, "fsid": fsid, "pool": int(pid)}
other = []
for f in sorted(glob.glob(d + "/scan-kill-osd*.jsonl")):
    for x in map(json.loads, open(f)):
        if x.get("kind") != "rv_dyn" or x["object"] != "rvctl_groups": continue
        for k, v in x["omap"].items():
            m = re.fullmatch(r"g\.(\d+)\.(\d+)\.([0-9a-f]{16})\.([0-9a-f]+)", k)
            if not m:
                if k != "p." + pid: other.append([x["osd"], k, v])
                continue
            g = bytes.fromhex(m[4]).decode()
            if m[1] != pid: other.append([x["osd"], k, v]); continue
            for p in v.split():
                col, n = p.split("=")
                if g in (a, b, c): got[(x["osd"], g, col)] += int(n)
                else: other.append([x["osd"], g, p])
fixed = [x for f in glob.glob(d + "/scan-fixed-osd*.jsonl") for x in map(json.loads, open(f)) if x.get("kind") == "rv_dyn"]
res["fixed_objects_absent"] = len(fixed) == 12 and all(x["missing"] for x in fixed)
res["counts_ok"] = got == want
res["diff"] = [[*k, want[k], got[k]] for k in sorted(set(want) | set(got)) if want[k] != got[k]]
res["per_osd"] = [[*k, n] for k, n in sorted(got.items())]
res["other_keys"] = other
res["untouched_image_counted"] = any(k[1] == c for k in got)
res["pass"] = res["fixed_objects_absent"] and res["counts_ok"] and not res["untouched_image_counted"]
json.dump(res, open(d + "/result.json", "w"), indent=1); print(json.dumps(res, indent=1)); sys.exit(not res["pass"])
PY
