#!/usr/bin/env bash
# The regression with a dynamic pool present (CLAUDE.md Phase 3, last paragraph), on the dyn build.
#   scripts/dyn/regress-dynpool.sh [STEP...]     default: every step of regress.sh
# A pool "dynbg" in dynamic mode (group rbd, the default k, w, history and floor; incident 4h,
# cap 10G) holds three 256 MiB RBD images, and a light background overwrite load runs on them
# (64 KiB random writes, 4 MiB a minute per image) for the whole pass, so its counters, its
# census and the rule run next to every fixed-mode scenario. Its section is in the site base
# (/etc/ceph/base.conf), which rcommon.sh merges into every scenario's policy, and in the
# policy smoke.sh installs; o04 and g01 use the installed policy as it is. r04 installs its
# broken files whole, as on 8fa1b44. Results: results/dyn/regression-dynpool/.
set -euo pipefail
source "$(dirname "$0")/env.sh"
rv_require_cluster
grep -q '^dyn ' /data/dyn/bin/ceph-osd.build || die "dyn build required"
D=$RV_ROOT/results/dyn/regression-dynpool; mkdir -p "$D"
WORK=$(mktemp -d /data/dyn/dynpool.XXXX)
P=dynbg; IMGS=(img0 img1 img2)
if ! ceph osd pool ls | grep -qx "$P"; then
  ceph osd pool create "$P" 32 32 replicated --autoscale-mode=off >/dev/null
  ceph osd pool application enable "$P" rbd >/dev/null
  rbd pool init "$P"
  for i in "${IMGS[@]}"; do
    rbd create "$P/$i" --size 256M
    rbd bench --io-type write --io-size 4M --io-total 256M --io-pattern seq "$P/$i" >/dev/null
  done
fi
PID=$(ceph osd pool ls detail -f json | python3 -c 'import json,sys; print([p["pool_id"] for p in json.load(sys.stdin) if p["pool_name"]==sys.argv[1]][0])' "$P")
{ cat "$RV_ROOT/scripts/dyn/policy-base.conf"
  printf '\n[pool %s]\nwindows = 2h 2h 0\nmode = dynamic\ngroup = rbd\nincident = 4h\ncap = 10G\n' "$PID"; } > "$WORK/base.conf"
sudo -n install -o root -g root -m 0644 "$WORK/base.conf" /etc/ceph/base.conf
sudo -n install -o root -g root -m 0644 "$WORK/base.conf" /etc/ceph/replicavault-policy.conf.new
sudo -n mv -f /etc/ceph/replicavault-policy.conf.new /etc/ceph/replicavault-policy.conf
cp "$WORK/base.conf" "$D/base.conf"
log "dynamic pool $P (id $PID) in the site base; background load starts"
( while :; do
    for i in "${IMGS[@]}"; do
      rbd bench --io-type write --io-size 64K --io-total 4M --io-pattern rand "$P/$i" >/dev/null 2>&1 || true
    done
    sleep 60
  done ) &
BG=$!
trap 'kill $BG 2>/dev/null; wait $BG 2>/dev/null; rv_rm_work "$WORK"' EXIT
START=$(date -u +%Y-%m-%dT%H:%M:%S)
rc=0
DYN_POLICY_BASE=/etc/ceph/base.conf "$RV_ROOT/scripts/dyn/regress.sh" dynpool "$@" || rc=$?
kill $BG 2>/dev/null; wait $BG 2>/dev/null || true
# the dynamic pool after the pass: still in the policy, its warnings (none expected: L = 3 d)
sudo -n cat /etc/ceph/replicavault-policy.conf > "$D/policy-at-end.conf"
grep -q "^\[pool $PID\]" "$D/policy-at-end.conf" || log "the policy at the end lacks pool $PID"
ceph log last 10000 cluster 2>/dev/null | awk -v s="$START" '$1 >= s' | grep -i 'replicavault' > "$D/cluster-log-replicavault.txt" || true
log "regress-dynpool rc=$rc; $(grep -ci trigger "$D/cluster-log-replicavault.txt" || true) trigger lines in the cluster log"
sudo -n rm -f /etc/ceph/base.conf   # later fixed-mode runs merge no dynamic section
exit $rc
