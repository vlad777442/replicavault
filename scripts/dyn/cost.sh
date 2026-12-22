#!/usr/bin/env bash
# Cost of dynamic mode (DYN_CRITERIA report-only items): client latency of destructive writes and
# reclaimer pass time, on the same pool and vault, in three configurations:
#   dyn-dynamic  the dyn build, pool dynbg in dynamic mode (counters, census, rule, extension)
#   dyn-fixed    the dyn build, the same pool in fixed mode
#   rc-eval      8fa1b44, the same pool in fixed mode (its policy has no dynamic key)
#   scripts/dyn/cost.sh [SECONDS]      default 600 s of load per configuration
# Load: fio (rbd engine), 64 KiB random overwrites on the three images of dynbg (each one a
# destructive operation, counted in dynamic mode), iodepth 4 per image. Pass time: the reclaimer
# logs one line at the end of every pass at debug_osd 5 (os/RVReclaim.cc:681), and the next pass
# starts interval_s (60 s) after the previous one ends (osd/OSD.cc:5770); so a gap between two
# such lines, less 60 s, is the time of one loop: census (when due), rule evaluation and pass.
# Gaps under 60 s (passes brought forward by a due entry or a policy change) are left out.
# debug_osd is set at run time and put back. Result: results/dyn/cost-<ts>/cost.json.
set -euo pipefail
source "$(dirname "$0")/env.sh"
rv_require_cluster
SECS=${1:-600}
grep -q '^dyn ' /data/dyn/bin/ceph-osd.build || die "start on the dyn build"
ceph osd pool ls | grep -qx dynbg || die "pool dynbg missing (scripts/dyn/regress-dynpool.sh makes it)"
PID=$(ceph osd pool ls detail -f json | python3 -c 'import json,sys; print([p["pool_id"] for p in json.load(sys.stdin) if p["pool_name"]=="dynbg"][0])')
TS=$(date -u +%Y%m%dT%H%M%SZ); D=$RV_ROOT/results/dyn/cost-$TS; mkdir -p "$D"
WORK=$(mktemp -d /data/dyn/cost.XXXX); trap 'rv_rm_work "$WORK"' EXIT
base=$RV_ROOT/scripts/dyn/policy-base.conf
{ cat "$base"; printf '\n[pool %s]\nwindows = 2h 2h 0\nmode = dynamic\ngroup = rbd\nincident = 4h\ncap = 10G\n' "$PID"; } > "$D/policy-dynamic.conf"
{ cat "$base"; printf '\n[pool %s]\nwindows = 2h 2h 0\n' "$PID"; } > "$D/policy-fixed.conf"
put() { sudo -n install -o root -g root -m 0644 "$1" /etc/ceph/replicavault-policy.conf.new
        sudo -n mv -f /etc/ceph/replicavault-policy.conf.new /etc/ceph/replicavault-policy.conf; }
DBG=$(ceph tell osd.0 config get debug_osd -f json | python3 -c 'import json,sys; print(json.load(sys.stdin)["debug_osd"])')
dbg() { for n in $(osd_ids); do ceph tell "osd.$n" config set debug_osd "$1" >/dev/null; done; }
run() {  # run CONFIG POLICY
  local c=$1 n i
  put "$2"; sleep 90   # rv_policy_check_interval, and one pass under the new policy
  dbg 5/5
  for n in $(osd_ids); do wc -l < "$CEPH_BUILD/out/osd.$n.log"; done > "$WORK/len-$c"
  cat > "$WORK/$c.fio" <<EOF
[global]
ioengine=rbd
clientname=admin
pool=dynbg
rw=randwrite
bs=64k
iodepth=4
time_based=1
runtime=$SECS
direct=1
EOF
  for i in img0 img1 img2; do printf '[%s]\nrbdname=%s\n' "$i" "$i" >> "$WORK/$c.fio"; done
  CEPH_CONF=$CEPH_CONF LD_LIBRARY_PATH=$CEPH_BUILD/lib fio --output-format=json --output="$D/fio-$c.json" "$WORK/$c.fio" >/dev/null
  sleep 130  # two more passes after the load
  i=0; for n in $(osd_ids); do i=$((i + 1))
    tail -n +"$(( $(sed -n "${i}p" "$WORK/len-$c") + 1 ))" "$CEPH_BUILD/out/osd.$n.log" | grep -a 'reclaim pass: items' > "$D/pass-$c-osd$n.log" || true
  done
  dbg "$DBG"
  log "cost: $c done"
}
run dyn-dynamic "$D/policy-dynamic.conf"
run dyn-fixed "$D/policy-fixed.conf"
"$RV_ROOT/scripts/dyn/use-build.sh" rc-eval
run rc-eval "$D/policy-fixed.conf"
"$RV_ROOT/scripts/dyn/use-build.sh" dyn
put "$D/policy-fixed.conf"
python3 - "$D" $(osd_ids) <<'PYEOF'
import json, re, sys, datetime, statistics as st
d, osds = sys.argv[1], sys.argv[2:]
res = {}
def ts(l):
    return datetime.datetime.strptime(l.split()[0][:23], "%Y-%m-%dT%H:%M:%S.%f").timestamp()
for c in ("dyn-dynamic", "dyn-fixed", "rc-eval"):
    f = json.load(open("%s/fio-%s.json" % (d, c)))
    lat = [j["write"]["clat_ns"]["percentile"] for j in f["jobs"]]
    iops = sum(j["write"]["iops"] for j in f["jobs"])
    gaps, items = [], []
    for n in osds:
        ls = open("%s/pass-%s-osd%s.log" % (d, c, n)).read().splitlines()
        t = [ts(l) for l in ls]
        items += [int(re.search(r"items=(\d+)", l).group(1)) for l in ls]
        gaps += [b - a - 60 for a, b in zip(t, t[1:]) if b - a >= 60]
    res[c] = {
        "iops": round(iops, 1),
        "clat_p50_ms": [round(x["50.000000"] / 1e6, 3) for x in lat],
        "clat_p99_ms": [round(x["99.000000"] / 1e6, 3) for x in lat],
        "pass_loop_s": {"n": len(gaps), "median": round(st.median(gaps), 3) if gaps else None,
                        "max": round(max(gaps), 3) if gaps else None},
        "vault_items_per_osd": {"median": st.median(items) if items else None},
    }
json.dump(res, open(d + "/cost.json", "w"), indent=1)
print(json.dumps(res, indent=1))
PYEOF
