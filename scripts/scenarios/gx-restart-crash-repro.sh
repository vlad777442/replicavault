#!/usr/bin/env bash
# gx-restart-crash-repro — try to reproduce the osd.5 segfault of 2026-10-28 04:14
# (OSD::tick_without_osd_lock -> OSDSuperblock::get_newest_map, OSD.cc:6492 on
# replicavault-pgd = :6436 on v19.2.3) with the restart pattern it hit: g07's
# g_restart_all, i.e. every OSD in turn SIGTERM + start + wait until marked up,
# with no wait for clean between OSDs, so OSDs boot while maps keep changing.
#
#   gx-restart-crash-repro.sh [--cycles N]   (default 40; any build, meant for vanilla)
#
# Each cycle: restart all OSDs that way, wait 60 s, then look for a new
# "Caught signal" in any OSD log and for an OSD that is no longer running. Stops
# at the first crash: keeps the log excerpt, and the core file if the OSDs run
# with a core limit and core_pattern writes to a file (set up by the caller).
# Excerpts go to $RV_REPRO_KEEP (default /data/pgd-logs/repro-<ts>).
source "$(dirname "$0")/common.sh"
source "$(dirname "$0")/gcommon.sh"
CYCLES=40
args=()
while (($#)); do
  case $1 in --cycles) CYCLES=$2; shift 2 ;; *) args+=("$1"); shift ;; esac
done
RUNS=1
RV_RESULTS_SUBDIR=${RV_RESULTS_SUBDIR:-pgd}
scenario_init gx-restart-crash-repro "${args[@]}"
ulimit -c unlimited
KEEP=${RV_REPRO_KEEP:-/data/pgd-logs/repro-$TS}; mkdir -p "$KEEP"
run_begin 1 "{\"cycles\": $CYCLES, \"core_pattern\": \"$(cat /proc/sys/kernel/core_pattern)\", \"core_limit\": \"$(ulimit -c)\"}"
signals() { cat "$CEPH_BUILD"/out/osd.*.log | grep -c "Caught signal" || true; }
base=$(signals)
crash=null
for c in $(seq 1 "$CYCLES"); do
  declare -A off=()
  for n in $(osd_ids); do off[$n]=$(stat -c %s "$CEPH_BUILD/out/osd.$n.log"); done
  ceph osd set noout >/dev/null
  for n in $(osd_ids); do
    osd_pid "$n" >/dev/null || continue
    kill_osd "$n" TERM >/dev/null 2>&1
    restart_osd "$n" >/dev/null 2>&1 || log "osd.$n failed to restart in cycle $c"
  done
  sleep 60
  down=$(for n in $(osd_ids); do osd_pid "$n" >/dev/null || echo "$n"; done | paste -sd,)
  now=$(signals)
  log "cycle $c: signals $((now - base)) new, down [${down}]"
  if (( now > base )) || [[ -n $down ]]; then
    for n in $(osd_ids); do
      ex=$(tail -c +"$((off[$n] + 1))" "$CEPH_BUILD/out/osd.$n.log" | grep -A40 "Caught signal" | head -60)
      [[ -n $ex ]] && printf '%s\n' "$ex" > "$KEEP/crash-osd$n.txt"
    done
    crash=$(python3 -c 'import glob,json,sys
print(json.dumps({"cycle": int(sys.argv[1]), "down": sys.argv[2], "excerpts": sorted(glob.glob(sys.argv[3] + "/crash-osd*.txt"))}))' "$c" "$down" "$KEEP")
    log "crash in cycle $c: $crash"
    break
  fi
  ceph osd unset noout >/dev/null
  wait_clean 900 >/dev/null 2>&1 || log "not clean after cycle $c"
done
ceph osd unset noout >/dev/null
res=$(python3 -c 'import json,sys; print(json.dumps({"build": sys.argv[1], "cycles_run": int(sys.argv[2]), "crash": json.loads(sys.argv[3])}))' "$MODE" "$c" "$crash")
log "restart crash repro: $res"
RV_FSCK=off run_end "{\"repro\": $res}"
RV_DEEP_FSCK_BATCH=0 scenario_finish
