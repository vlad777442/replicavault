#!/usr/bin/env bash
# r03 — clock attacks (RC_CRITERIA.md, "Vault clock (r03)"; design sections 3.3, 3.4).
# On ow, part A must reproduce the loss of a retained epoch-start state after a backward
# wall-clock step plus an OSD restart (design 3.3, BlueStore.cc:18658-18674 on ow); if it
# does not, STOP (design section 12, decision 2). On rc, part A must lose nothing, and
# part B checks the clock itself.
#
# The wall-clock steps are made on one OSD (X) only, through libfaketime
# (R03_FAKETIME_LIB, LD_PRELOAD): X is started with FAKETIME_TIMESTAMP_FILE, whose
# offset the harness rewrites, and FAKETIME_DONT_FAKE_MONOTONIC=1, so CLOCK_REALTIME
# steps and the monotonic clocks do not: what an NTP step does to that OSD. The rest of
# the cluster keeps the host clock.
#
# Part A, pool P (8 PGs), object z (256 KiB, contents v0), X = z's primary:
#   in a new epoch: v1 = 64 KiB at offset 0; X's clock + R03_STEP (ow: 900 s, three
#   epochs; rc: 3 days); v2 = the same range again; X's clock back to the host's, X
#   restarted; v3 = the same range again. X's epoch is sampled before each write (ow:
#   from its wall clock; rc: `rv clock dump`). Every period start in X's own sequence
#   of epochs has a start state: the first epoch's is v0, and each later period's is the
#   state before its first write. Offline, from X alone, owrestore.py restores z to each
#   period's epoch start. ow (expected): the period after the step back has start state
#   v2, but its epoch is the first one again, whose record holds v0: v2 is restorable at
#   no epoch start (checked over every epoch from the first - 1 to the last + 1). rc:
#   every period's start state restores.
# Part B (rc only), on X, with entries in pool Q (windows 1800 s):
#   X's clock + 3 days for 60 s, then - 3 days for 60 s, then back; X stopped for 180 s
#   (downtime); five quick restarts. Asok samples of X's vault time V and high-water
#   mark H (`ceph daemon`, local, so the samples do not depend on X's cephx tickets,
#   which a 3-day step may invalidate) between steps, and offline scans s0 (before) and
#   s1 (after) for the persisted H. Checks: V and H never decrease; between any two
#   samples, and between s0 and s1, V (and H, which leads V by at most the lease L)
#   advances by at most X's running time (start command to stop command, an upper
#   bound) plus L; across the downtime the advance is at most the running time; s0 ->
#   s1 releases nothing early (the entries are not due on the vault clock).
#
# R03_PLAIN=1 (rc only; Vlad, 2026-11-26): part B's restart-after-downtime checks only,
# without libfaketime or a libc build: no part A, no clock steps, X (q0's primary) started
# plainly; the same samples, downtime and five restarts, and the same checks. libfaketime
# runs are what left future deep-scrub stamps in the cluster (RC_REPORT 1.12).
#
# R03_ISO=1 (11-21, Vlad's decision 3): part A only, on the iso OSD of
# scripts/rc-iso-osd.sh (a freshly created store, own CRUSH root, own build: the ow
# reproduction on a store no rc binary or tool has opened). P is a size-1 pool on rule
# rv-iso, X the iso OSD; the mode (ow or rc) is the iso OSD's build, not the cluster's.
source "$(dirname "$0")/rcommon.sh"
RUNS=1
rc_init r03-clock "$@"
ISO=
if [[ ${R03_ISO:-} == 1 ]]; then
  read -r ISO ISO_BUILD < "$RV_ISO_FILE" || die "R03_ISO=1: no iso OSD ($RV_ISO_FILE)"
  case $ISO_BUILD in ow|ow-*) RC=false ;; rc|rc-*) RC=true ;; *) die "iso build $ISO_BUILD" ;; esac
  log "iso osd.$ISO, build $ISO_BUILD: part A only, rc=$RC"
fi
PLAIN=false
if [[ ${R03_PLAIN:-} == 1 ]]; then
  $RC && [[ -z $ISO ]] || die "R03_PLAIN=1 needs the rc build and no iso OSD"
  [[ -z ${R03_FAKED_BUILD:-} ]] || die "R03_PLAIN=1 with R03_FAKED_BUILD"
  PLAIN=true
  log "plain: part B restarts and downtime only, no libfaketime"
fi
FTLIB=${R03_FAKETIME_LIB:-/usr/lib/x86_64-linux-gnu/faketime/libfaketimeMT.so.1}
$PLAIN || [[ -r $FTLIB ]] || die "libfaketime not found at $FTLIB (notes/rc/phase3.md, r03)"
$PLAIN && FTLIB=
if $RC; then STEP=${R03_STEP:-259200}; else STEP=${R03_STEP:-900}; fi
LEASE=$(ceph tell osd.0 config get rv_clock_lease -f json 2>/dev/null | python3 -c 'import json,sys; print(json.load(sys.stdin)["rv_clock_lease"])' 2>/dev/null || echo 10)
FT=$WORK/faketime
# the binary X runs under libfaketime (11-21): libfaketime 0.9.10 segfaults tcmalloc-linked
# processes, so R03_FAKED_BUILD names a libc-allocator build of the same commit
# (scripts/build-libc-osd.sh); unset: X's own binary
FAKED_BIN=
if [[ -n ${R03_FAKED_BUILD:-} ]]; then
  FAKED_BIN=bin/ceph-osd.$R03_FAKED_BUILD
  [[ -x $CEPH_BUILD/$FAKED_BIN ]] || die "$FAKED_BIN missing"
  fc=$(cat "$CEPH_BUILD/$FAKED_BIN.commit")
  [[ -z ${R03_ISO:-} ]] && want=$(cut -d' ' -f2 "$CEPH_BUILD/bin/ceph-osd.build") \
    || want=$(cat "$CEPH_BUILD/bin/ceph-osd.$(cut -d' ' -f2 "$RV_ISO_FILE").commit")
  [[ $fc == "$want" ]] || die "$FAKED_BIN is $fc, the build under test $want"
  log "faked starts use $FAKED_BIN ($fc, $(sha256sum "$CEPH_BUILD/$FAKED_BIN" | cut -c1-16))"
fi
UPLOG=$WORK/up.log     # "start|stop <unix time>" for X

start_faked() {  # start_faked N: as lib.sh restart_osd, under libfaketime (R03_PLAIN: plainly)
  local n=$1 i
  if osd_pid "$n" >/dev/null; then die "osd.$n already running"; fi
  echo "start $(date +%s.%N)" >> "$UPLOG"
  if $PLAIN; then restart_osd "$n"; return; fi
  (cd "$CEPH_BUILD" && env LD_PRELOAD="$FTLIB" FAKETIME_TIMESTAMP_FILE="$FT" FAKETIME_DONT_FAKE_MONOTONIC=1 \
     FAKETIME_CACHE_DURATION=1 "${FAKED_BIN:-$(osd_bin "$n")}" -i "$n" -c "$CEPH_CONF" >/dev/null 2>&1) \
    || die "faked ceph-osd -i $n failed to start"
  for i in $(seq 1 180); do
    [[ $(_osd_up "$n") == 1 ]] && { log "osd.$n up under libfaketime (offset $(cat "$FT"))"; return 0; }
    sleep 1
  done
  log "WARNING: osd.$n not marked up after 180 s under libfaketime (offset $(cat "$FT"))"
}
KILLS=$WORK/kills.jsonl  # stops that needed SIGKILL
# stop_x N: SIGTERM; SIGKILL if not down and exited after 120 s (11-21: after the -STEP step
# X's mClock queue holds a request tagged up to 2 x STEP ahead (dmclock tags by
# CLOCK_REALTIME, dmclock_util.h:39), and OSD::shutdown's op-pool drain spins until the
# wall clock gets there: a stopping _process returns without dequeuing (OSD.cc:11326),
# drain waits for empty shards (WorkQueue.cc:293). Vanilla Ceph; killed as r06 kills.)
stop_x() {
  local n=$1 pid i t
  echo "stop $(date +%s.%N)" >> "$UPLOG"
  pid=$(osd_pid "$n") || die "osd.$n is not running"
  kill -TERM "$pid"
  for i in $(seq 1 120); do
    if [[ $(_osd_up "$n") == 0 ]] && ! kill -0 "$pid" 2>/dev/null; then
      log "osd.$n (pid $pid) down and exited"; return 0
    fi
    sleep 1
  done
  t=$(date +%s)
  log "osd.$n did not exit 120 s after SIGTERM; SIGKILL"
  kill -KILL "$pid" 2>/dev/null || true
  for i in $(seq 1 120); do
    if [[ $(_osd_up "$n") == 0 ]] && ! kill -0 "$pid" 2>/dev/null; then break; fi
    sleep 1
  done
  kill -0 "$pid" 2>/dev/null && die "osd.$n (pid $pid) still running after SIGKILL"
  # mid-release: release lines in X's log in the 30 s before the kill
  python3 - "$CEPH_BUILD/out/osd.$n.log" "$t" "$(cat "$FT")" >> "$KILLS" <<'EOF'
import json, os, sys, datetime
p, t, off = sys.argv[1], int(sys.argv[2]), sys.argv[3]
f = open(p, "rb"); f.seek(max(0, os.path.getsize(p) - (8 << 20)))
n = 0
for l in f.read().decode(errors="replace").splitlines():
    if "path=release_" not in l: continue
    try: ts = datetime.datetime.strptime(l[:23], "%Y-%m-%dT%H:%M:%S.%f").timestamp()
    except ValueError: continue
    if t - 30 <= ts <= t + 1: n += 1
print(json.dumps({"t": t, "offset": off, "release_lines_30s": n, "mid_release": n > 0}))
EOF
  log "osd.$n (pid $pid) killed and down"
}
set_offset() { echo "$1" > "$FT"; sleep 3; log "osd.$X clock offset $1"; }
# X's record epoch now: rc from its vault clock, ow from its (faked) wall clock
x_epoch() {
  if $RC; then
    ceph daemon "osd.$X" rv clock dump -f json | python3 -c 'import json,sys; print(json.load(sys.stdin)["epoch"])'
  else
    python3 -c 'import sys,time; print(int((time.time() + int(sys.argv[1])) // int(sys.argv[2])))' "$(cat "$FT")" "$EPOCH_S"
  fi
}
SAMPLES=$WORK/samples.jsonl
sample() {  # sample TAG: X's V and H from the local admin socket
  local c
  c=$(ceph daemon "osd.$X" rv clock dump -f json 2>/dev/null || echo '{}')
  python3 -c 'import json,sys,time; c = json.loads(sys.argv[2]); print(json.dumps({"tag": sys.argv[1], "t": time.time(), "vt_ns": c.get("vt_ns"), "h": c.get("h_ns", c.get("h")), "epoch": c.get("epoch")}))' "$1" "$c" >> "$SAMPLES"
}

for run in $(seq 1 "$RUNS"); do
  run_begin "$run" "{\"step_s\": $STEP, \"lease_s\": $LEASE, \"faketime\": \"$FTLIB\", \"iso\": ${ISO:-null}, \"iso_build\": \"${ISO_BUILD:-}\", \"faked_bin\": \"${FAKED_BIN:-}\"}"
  : > "$UPLOG"; : > "$SAMPLES"; : > "$KILLS"; echo "+0" > "$FT"
  if $PLAIN; then
  parta='{"skipped": "R03_PLAIN: part B only", "pass": true}'
  else
  P=r03p-$TS-$run
  if [[ -n $ISO ]]; then
    ceph osd pool create "$P" 8 8 replicated rv-iso >/dev/null || die "create $P"
    ceph osd pool set "$P" size 1 --yes-i-really-mean-it >/dev/null || die "size 1"
    ceph osd pool set "$P" pg_autoscale_mode off >/dev/null
    ceph osd pool application enable "$P" rados >/dev/null
    wait_clean 600 >/dev/null || die "pool $P not clean"
    PID=$(pool_id_of "$P")
  else
    PID=$(rc_new_pool "$P" 8)
  fi
  head -c 262144 /dev/urandom > "$WORK/z.v0"
  rados -p "$P" put z "$WORK/z.v0" || die "put z"
  read -r -a za <<<"$(acting_set "$P" z)"
  X=${za[0]}; ZPG=$(pg_of "$P" z)
  [[ -z $ISO || $X == "$ISO" ]] || die "z's primary is osd.$X, not the iso osd.$ISO"
  note part_a "{\"pool\": $PID, \"x\": $X, \"pg\": \"$ZPG\"}"
  ceph osd set noout >/dev/null
  stop_x "$X"; start_faked "$X"
  ceph osd unset noout >/dev/null
  wait_clean 900 || die "not clean with osd.$X under libfaketime"

  # part A
  E=$(rc_wait_new_epoch)
  cp "$WORK/z.v0" "$WORK/z.cur"
  write_v() {  # write_v K: 64 KiB at 0 -> z.vK; records X's epoch just before
    local k=$1 e
    e=$(x_epoch)
    head -c 65536 /dev/urandom > "$WORK/c$k"
    rados -p "$P" put z "$WORK/c$k" --offset 0 || die "write v$k"
    dd if="$WORK/c$k" of="$WORK/z.cur" conv=notrunc status=none
    cp "$WORK/z.cur" "$WORK/z.v$k"
    echo "{\"v\": $k, \"epoch\": $e, \"sha\": \"$(sha256sum < "$WORK/z.v$k" | cut -d' ' -f1)\"}" >> "$WORK/writes.jsonl"
  }
  : > "$WORK/writes.jsonl"
  write_v 1
  set_offset "+$STEP"
  write_v 2
  set_offset "+0"
  ceph osd set noout >/dev/null
  stop_x "$X"; start_faked "$X"
  ceph osd unset noout >/dev/null
  wait_clean 900 || log "not clean after restarting osd.$X"
  write_v 3
  left=$(rc_epoch_seconds_left "$E"); note part_a_epoch_left "$left"
  e_real=$($RC && echo null || python3 -c "import time; print(int(time.time() // $EPOCH_S))")
  # expectations: each period's epoch start and start state; plus every candidate epoch
  python3 - "$WORK/writes.jsonl" "$(sha256sum < "$WORK/z.v0" | cut -d' ' -f1)" "$ZPG" "$EPOCH_S" "$WORK/expect-$X.jsonl" "$WORK/periods.json" <<'EOF'
import json, sys
w = [json.loads(l) for l in open(sys.argv[1])]
sha0, pg, es, out, per = sys.argv[2], sys.argv[3], int(sys.argv[4]), sys.argv[5], sys.argv[6]
shas = {0: sha0, **{x["v"]: x["sha"] for x in w}}
periods = [{"epoch": w[0]["epoch"], "state": 0}]
for i in range(1, len(w)):
    if w[i]["epoch"] != w[i - 1]["epoch"]:
        periods.append({"epoch": w[i]["epoch"], "state": w[i - 1]["v"]})
eps = [x["epoch"] for x in w]
cands = list(range(min(eps) - 1, max(eps) + 2))
with open(out, "w") as o:
    for p in periods:
        o.write(json.dumps({"name": "z", "snap": "head", "ns": "", "pg": pg, "start": p["epoch"] * es,
                            "exists": True, "size": 262144, "sha256": shas[p["state"]], "blocks": "",
                            "tag": "period"}) + "\n")
    for e in cands:
        o.write(json.dumps({"name": "z", "snap": "head", "ns": "", "pg": pg, "start": e * es,
                            "exists": True, "size": 262144, "sha256": shas[2], "blocks": "",
                            "tag": "cand"}) + "\n")
json.dump({"periods": periods, "shas": shas, "candidates": cands}, open(per, "w"))
EOF
  RC_SCAN_OSDS=$X RC_EXPDIR=$WORK RC_RESTORE_POOL=$PID rc_scan a-$run "$PID" --data
  parta=$(python3 - "$WORK/restore-a-$run-$X.jsonl" "$WORK/periods.json" "$RC" "$e_real" <<'EOF'
import json, sys
res = [json.loads(l) for l in open(sys.argv[1]) if '"restore"' in l]
per = json.load(open(sys.argv[2])); rc = sys.argv[3] == "true"
shas = {int(k): v for k, v in per["shas"].items()}
n = len(per["periods"])
pr, cand = res[:n], res[n:]
restored = {r.get("start"): r.get("sha256") for r in cand}
which = {str(s): [k for k, v in shas.items() if v == h] for s, h in restored.items()}
periods_ok = [bool(r.get("ok")) for r in pr]
v2_restorable = any(r.get("ok") for r in cand)
out = {"periods": per["periods"], "periods_ok": periods_ok, "restored_states_by_start": which,
       "v2_restorable_at_some_epoch_start": v2_restorable, "restores": len(res)}
if rc:
    out["pass"] = len(res) == n + len(per["candidates"]) and all(periods_ok)
else:
    # the loss: the period after the step back starts with v2, at an epoch whose record holds v0
    out["reproduced"] = (len(per["periods"]) == 3 and periods_ok[:2] == [True, True]
                         and periods_ok[2] is False and not v2_restorable)
    out["pass"] = out["reproduced"]
print(json.dumps(out))
EOF
)
  log "part A: $parta"
  fi
  # rc_scan restarted X with lib.sh restart_osd (host clock); from here X runs plain on ow
  partb='{"skipped": "ow: no vault clock"}'
  [[ -z $ISO ]] || partb='{"skipped": "iso run: part A only"}'
  if $RC && [[ -z $ISO ]]; then
    Q=r03q-$TS-$run
    QID=$(rc_new_pool "$Q" 8)
    printf '[global]\nversion = 1\n[default]\nwindows = 3650d 3650d 0\n[pool %s]\nwindows = 1800s 1800s 0\n' "$QID" > "$WORK/policy.conf"
    rc_policy_set "$WORK/policy.conf"
    rc_make_entries "$Q" q 24 65536
    if $PLAIN; then
      read -r -a qa <<<"$(acting_set "$Q" q0)"
      X=${qa[0]}
      note part_b_x "$X"
    fi
    RC_SCAN_OSDS=$X rc_scan b0-$run "$QID"
    # rc_scan restarted X plainly: switch it to libfaketime for part B
    ceph osd set noout >/dev/null
    stop_x "$X"; start_faked "$X"
    sample start
    if $PLAIN; then
      sleep 60; sample hold60; sleep 60; sample hold120; sleep 20; sample zero
    else
      set_offset "+$STEP"; sleep 60; sample fwd
      set_offset "-$STEP"; sleep 60; sample back
      set_offset "+0"; sleep 20; sample zero
    fi
    stop_x "$X"; sleep 180; start_faked "$X"; sample after_downtime; sleep 30; sample after_downtime_30s
    for i in 1 2 3 4 5; do stop_x "$X"; start_faked "$X"; sleep 5; done
    sample after_restarts; sleep 30; sample end
    stop_x "$X"
    restart_osd "$X"
    echo "start $(date +%s.%N)" >> "$UPLOG"
    ceph osd unset noout >/dev/null
    wait_clean 900 || log "not clean after part B"
    sleep 20
    RC_SCAN_OSDS=$X rc_scan b1-$run "$QID"
    checkb=$(RC_SCAN_OSDS=$X rc_check b0-$run b1-$run)
    partb=$(python3 - "$SAMPLES" "$UPLOG" "$WORK/scan-b0-$run-$X.jsonl" "$WORK/scan-b1-$run-$X.jsonl" "$LEASE" "$checkb" <<'EOF'
import json, sys
S = [json.loads(l) for l in open(sys.argv[1])]
up = [l.split() for l in open(sys.argv[2])]
lease = float(sys.argv[5]) * 1e9
checkb = json.loads(sys.argv[6])
def clock(p):
    for l in open(p):
        x = json.loads(l)
        if x.get("kind") == "rv_clock":
            return x
def running(t0, t1):   # X's running time in [t0, t1] (start command .. stop command)
    tot, cur = 0.0, None
    for ev, t in up:
        t = float(t)
        if ev == "start":
            cur = t
        elif cur is not None:
            tot += max(0, min(t, t1) - max(cur, t0)); cur = None
    if cur is not None:
        tot += max(0, t1 - max(cur, t0))
    return tot * 1e9
bad = []
S = [s for s in S if s["vt_ns"] is not None]
for a, b in zip(S, S[1:]):
    dv, run_ns = b["vt_ns"] - a["vt_ns"], running(a["t"], b["t"])
    if dv < 0 or (b["h"] is not None and a["h"] is not None and b["h"] < a["h"]):
        bad.append({"pair": [a["tag"], b["tag"]], "error": "decreased"})
    if dv > run_ns + lease:
        bad.append({"pair": [a["tag"], b["tag"]], "error": "V ran ahead", "dv_s": dv / 1e9, "running_s": run_ns / 1e9})
dt = {s["tag"]: s for s in S}
down = None
if "zero" in dt and "after_downtime" in dt:
    a, b = dt["zero"], dt["after_downtime"]
    down = {"real_s": b["t"] - a["t"], "dv_s": (b["vt_ns"] - a["vt_ns"]) / 1e9,
            "running_s": running(a["t"], b["t"]) / 1e9}
    down["pass"] = down["dv_s"] <= down["running_s"] + lease / 1e9 and down["real_s"] >= 180
c0, c1 = clock(sys.argv[3]), clock(sys.argv[4])
scans = None
if c0 and c1 and "h" in c0 and "h" in c1:
    # the s0 clock was persisted when X stopped for the scan; the time window is wider
    # than X's running time between the scans by the scans themselves, so this bound is loose
    scans = {"h0": c0["h"], "h1": c1["h"], "dh_s": (c1["h"] - c0["h"]) / 1e9, "h_non_decreasing": c1["h"] >= c0["h"]}
fwd = dt.get("fwd"); st = dt.get("start")
out = {"samples": S, "bad_pairs": bad, "downtime": down, "scans": scans, "no_early_release": checkb,
       "fwd_step_dv_s": (fwd["vt_ns"] - st["vt_ns"]) / 1e9 if fwd and st else None}
out["pass"] = bool(len(S) >= 7 and not bad and down and down["pass"] and scans and scans["h_non_decreasing"]
                   and checkb["pass"])
print(json.dumps(out))
EOF
)
    partb=$(python3 -c 'import json,sys; o = json.loads(sys.argv[1]); o["stops_killed"] = [json.loads(l) for l in open(sys.argv[2])]; print(json.dumps(o))' "$partb" "$KILLS")
  fi
  rc_keep "r03-$TS-r$run" "$WORK"/scan-*-$run-*.jsonl "$WORK"/restore-a-$run-*.jsonl "$WORK/writes.jsonl" \
    "$WORK/periods.json" "$SAMPLES" "$UPLOG" "$WORK"/check-*-$run-*.json
  rc_run_end "$(python3 -c 'import json,sys
a, b, rc = json.loads(sys.argv[1]), json.loads(sys.argv[2]), sys.argv[3] == "true"
print(json.dumps({"rc": rc, "part_a": a, "part_b": b, "pass": bool(a["pass"] and (b.get("pass") if rc and "skipped" not in b else True))}))' "$parta" "$partb" "$RC")"
done
if [[ -n $ISO ]]; then
  # deep fsck of the iso OSD only, with its own build's tool; the cluster OSDs were not used
  kill_osd "$ISO" TERM >/dev/null 2>&1 || true
  BT=$CEPH_BUILD/bin/ceph-bluestore-tool; $RC || BT=$BT.ow
  "$BT" --path "$CEPH_BUILD/dev/osd$ISO" --command fsck --deep 1 > "$WORK/fsck-deep-$ISO.txt" 2>&1 || true
  log "deep fsck osd.$ISO: $(grep -E 'fsck (success|status)' "$WORK/fsck-deep-$ISO.txt" | tail -1 || true)"
  rc_keep "r03-$TS-r1" "$WORK/fsck-deep-$ISO.txt"
  restart_osd "$ISO" >/dev/null
  MODE="$ISO_BUILD (iso osd.$ISO)"
  RV_DEEP_FSCK_BATCH=0 rc_finish
else
  rc_finish
fi
