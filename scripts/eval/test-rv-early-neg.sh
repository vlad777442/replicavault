#!/usr/bin/env bash
# Negative control for rv-early.py (about 45 minutes): the checker must report early release.
# Pool en2: deletes of 40 objects under T1 = 30 min, T2 = 20 min, then root shortens en2's
# windows to 1 min. A deleted object also leaves an overwrite record, held two epochs from
# its epoch start, which holds the delete entry too (chain rule). So the incident is placed
# 8 min into every OSD's epoch (rv-epochs.py wait): release then comes about 12-13 min after
# the incident, before the pre-probes at deadline - 5 min (15 and 25 min), which must find
# the entries absent while the OSDs' vault time is below the manifest's deadlines.
#   test-rv-early-neg.sh <outdir>
set -euo pipefail
. "$(dirname "$(readlink -f "$0")")/deploy/env.sh"
. /usr/local/lib/rv-env
OUT=${1:?outdir}; mkdir -p "$OUT"; OUT=$(readlink -f "$OUT")
E="sudo -E env PATH=$PATH PYTHONPATH=$PYTHONPATH LD_LIBRARY_PATH=$LD_LIBRARY_PATH"
WL="$E python3 $RV_REPO/scripts/eval/wl.py"; RE="$E python3 $RV_REPO/scripts/eval/rv-early.py"
C="sudo /usr/local/bin/ceph"
FSID=$(sudo sed -n 's/^fsid=//p' $STATE)
[[ $($C fsid) == "$FSID" ]] || die "not the primary"
[[ $(sudo sed -n 's/^build=//p' $STATE) == rc-eval ]] || die "needs the rc-eval build"

policy() {   # policy FILE: install on every OSD host (root:root 0644), wait for the re-read
  for h in "${OSD_HOSTS[@]}"; do
    scp -q "$1" root@$h:/tmp/rv-policy.new
    on $h "install -o root -g root -m 0644 /tmp/rv-policy.new /etc/ceph/replicavault-policy.conf"
  done
  read -t 40 < <(tail -f /dev/null) || true   # rv_policy_check_interval = 30
}
$C osd pool create en2 16 >/dev/null; $C osd pool application enable en2 rados >/dev/null
EN=$($C osd pool ls detail -f json | python3 -c 'import json,sys; print([p["pool_id"] for p in json.load(sys.stdin) if p["pool_name"]=="en2"][0])')
printf '# test-rv-early-neg.sh: T1 30 min, T2 20 min\n[global]\nversion = 1\nfreeze = false\nvault_warn_ratio = 0.30\n\n[default]\nwindows = 30m 20m 0\n' > "$OUT/policy-test.conf"
policy "$OUT/policy-test.conf"
$WL rados-write --pool en2 --count 40 --size 65536 --out $OUT/en2.m0.json >/dev/null
sudo chmod a+r $OUT/en2.m0.json
$E python3 $RV_REPO/scripts/eval/rv-epochs.py wait --margin 480 | tee $OUT/epoch-wait.txt
log "incident"
$RE stamp --out $OUT/s0.json
$E python3 - $OUT <<'EOP'
import json, sys, rados
o = sys.argv[1]
c = rados.Rados(conffile="/etc/ceph/ceph.conf"); c.connect()
io = c.open_ioctx("en2")
for n in json.load(open("%s/en2.m0.json" % o))["items"]:
    io.remove_object(n)
EOP
$RE stamp --out $OUT/s1.json
$RE expect --pool en2 --kind delete --names $OUT/en2.m0.json --s0 $OUT/s0.json --s1 $OUT/s1.json --out $OUT/en2.expect.json
cp "$OUT/policy-test.conf" "$OUT/policy-shortened.conf"
printf '\n[pool %s]\nwindows = 1m 1m 0\n' "$EN" >> "$OUT/policy-shortened.conf"
policy "$OUT/policy-shortened.conf"
log "probes"
$RE run --expect $OUT/en2.expect.json --dir $OUT/probes --margin 300 | tee $OUT/run.log
$RE judge --expect $OUT/en2.expect.json --dir $OUT/probes --out $OUT/en2.judge.json | sed "s/^/en2: /" | tee -a $OUT/summary.txt || true
policy "$RV_REPO/scripts/eval/deploy/policy-default.conf"
$C tell 'mon.*' config set mon_allow_pool_delete true >/dev/null; $C osd pool rm en2 en2 --yes-i-really-really-mean-it >/dev/null
log "done: $OUT/summary.txt"
