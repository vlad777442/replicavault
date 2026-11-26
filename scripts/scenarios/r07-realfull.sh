#!/usr/bin/env bash
# r07 real-full — a really full device (RC_CRITERIA.md, "Fail-closed"; Vlad, 2026-11-20,
# decision 4: on the iso OSD X of scripts/rc-iso-osd.sh, its own CRUSH root and pool;
# checks: nothing released early, the OSD survives the failsafe, root shortens a window,
# release frees space, writes resume). r07-full.sh lowers the full ratios on the cluster;
# here the ratios stay at their defaults and X's small store (R07R_GIB, 8) is filled for
# real. The mode is X's build; on ow nothing is released (the baseline).
#
# Pools on rule rv-iso, size 1 (X is primary and only holder): V and W (deleted fills:
# vault bytes), L (live: o0..o383 and d0..d31 of 1 MiB, then the live fill f*), M
# (m0..m511 of 1 MiB). Windows 1 d. All writes after the start use FULL_TRY
# (r07ops.py) unless said otherwise.
#  A1. V filled with 4 MiB objects to R07R_VFRAC (0.85) of X and deleted (vault entries),
#      then live f* in L until the pool is FULL (the pool flag). Scan s0.
#  A2. While FULL: a plain client write (no FULL_TRY) must pause (librados holds it);
#      deletes d0..d31 admitted, zero-copy (X's allocated bytes); creates refused (ENOSPC).
#  A3. While FULL, FULL_TRY data writes into existing bytes: 8 batches of 16 non-growing
#      1 MiB overwrites of o0..o127, truncates of o128..o143 and zeros of o144..o159 to/of
#      512 KiB. Vanilla admits them (no num_bytes growth, PrimaryLogPG.cc pool-FULL check);
#      the rc build (Vlad, 2026-11-23, option (a)) refuses them with ENOSPC under retention.
#  A3b. The failsafe backstop: X's osd_failsafe_full_ratio lowered to R07R_FS_LOW (0.951,
#      below X's fill; read at every check, OSD.cc:780-785) until X logs "failsafe engaged"
#      (OSD.cc:856). Then 16 FULL_TRY overwrites (rc: ENOSPC, and X logs the backstop line
#      at debug_osd 10) and 16 FULL_TRY removes of o368..o383 (admitted). Ratio restored
#      (this cluster's is 0.99, ceph.conf; Ceph's default 0.97).
#      X must be up 60 s later. Scan s1: nothing released.
#  A4. The way out: root shortens V's windows to 60 s. Release frees V's entries, the pool
#      leaves FULL, a plain write succeeds; scan s2: nothing early, everything due released
#      within the bound. On ow: still FULL, nothing released.
#  B1. Unless still FULL (ow): W filled to R07R_VFRAC and deleted, then live f2* until
#      FULL. Scan s3.
#  B2. Non-growing 1 MiB FULL_TRY overwrites of m0..m511 in batches of 16 until X stops or
#      M is used up: on ow X reaches BlueStore ENOSPC and stops; on rc every one is refused
#      and the store never reaches ENOSPC. X's crash lines are kept.
#  R07R_FORCE=1 (Vlad, 2026-11-26): the FULL_FORCE variant. A3: 16 FULL_FORCE overwrites
#      of o176..o191 while FULL (vanilla admits them, PrimaryLogPG.cc:8909-8912; report only,
#      with X's allocated delta). A3b, at the failsafe: 16 FULL_FORCE-only overwrites of
#      o192..o207 (dropped by vanilla do_op, :2109-2113: none may be admitted) and 16
#      FULL_FORCE|FULL_TRY overwrites of o208..o223 (refused by the rc backstop: ENOSPC).
#  Deletes while FULL (A2, A3b): the share that took the copy path, and its bytes, from
#  X's "vaulted" lines (mode=copy vs mode=rename).
#  B3. Scan s4 offline (X down): nothing released by the stop. X restarted: does it come
#      up? If so, root shortens W's windows to 60 s: release, the pool leaves FULL, a
#      plain write succeeds; scan s5. Deep fsck of X at the end.
source "$(dirname "$0")/rcommon.sh"
RUNS=1
rc_init r07-realfull "$@"
read -r ISO ISO_BUILD < "$RV_ISO_FILE" 2>/dev/null || die "r07 real-full runs on the iso OSD: scripts/rc-iso-osd.sh create BUILD 8"
case $ISO_BUILD in ow|ow-*) RC=false ;; rc|rc-*) RC=true ;; *) die "iso build $ISO_BUILD" ;; esac
X=$ISO
export RC_SCAN_OSDS=$X
VFRAC=${R07R_VFRAC:-0.85}
FS_LOW=${R07R_FS_LOW:-0.951}
OUT_TIMEOUT=${R07R_OUT_TIMEOUT:-1200}
OW_WAIT=${R07R_OW_WAIT:-300}
XLOG=$CEPH_BUILD/out/osd.$X.log
log "iso osd.$X, build $ISO_BUILD, rc=$RC"

xfrac() {  # X's used fraction (ceph osd df)
  ceph osd df -f json | python3 -c 'import json,sys
print(round([n for n in json.load(sys.stdin)["nodes"] if n["id"] == int(sys.argv[1])][0]["utilization"] / 100, 4))' "$X"
}
xup() { osd_pid "$X" >/dev/null; }
xalloc() { ceph tell "osd.$X" perf dump bluestore -f json | python3 -c 'import json,sys; print(json.load(sys.stdin)["bluestore"]["allocated"])'; }
pool_full() {  # pool_full NAME: the pool carries the FULL flag
  ceph osd pool ls detail -f json | python3 -c 'import json,sys
p = [p for p in json.load(sys.stdin) if p["pool_name"] == sys.argv[1]][0]
sys.exit(0 if "full" in p.get("flags_names", "").split(",") else 1)' "$1"
}
full_pools() { ceph osd pool ls detail -f json | python3 -c 'import json,sys
print(json.dumps([p["pool_name"] for p in json.load(sys.stdin) if "full" in p.get("flags_names", "").split(",")]))'; }
names() { python3 -c 'import sys; print(",".join("%s%d" % (sys.argv[1], i) for i in range(int(sys.argv[2]), int(sys.argv[3]))))' "$@"; }
rop() {  # rop OP POOL NAMES LEN [TIMEOUT] [FLAGS] -> r07ops JSON without the per-name results
  CEPH_CONF=$CEPH_CONF python3 "$SCEN_DIR/r07ops.py" "$1" --pool "$2" --names "$3" --len "$4" --timeout "${5:-120}" \
    --flags "${6:-try}" \
    | python3 -c 'import json,sys; r = json.load(sys.stdin); r.pop("results"); print(json.dumps(r))'
}
plain_put() {  # plain_put POOL NAME TIMEOUT -> rados exit status (124: held by librados)
  local rc=0
  head -c 65536 /dev/urandom > "$WORK/plain"
  timeout -k 5 "$3" rados -p "$1" put "$2" "$WORK/plain" >/dev/null 2>&1 || rc=$?
  echo $rc
}
log_since() { awk -v n="$1" 'NR > n' "$XLOG"; }
# xlog_has SINCE PATTERN: X's log has PATTERN after line SINCE (grep -c reads to the end:
# no SIGPIPE into log_since under pipefail)
xlog_has() { [[ $(log_since "$1" | grep -c -- "$2" || true) -gt 0 ]]; }
xlog_first() {  # xlog_first SINCE PATTERN -> JSON string from "full status" on, or null
  log_since "$1" | awk -v p="$2" 'index($0, p) && !f { f = 1; sub(/.*full status/, "full status"); print }' \
    | python3 -c 'import json,sys; s = sys.stdin.read().strip(); print(json.dumps(s or None))'
}
xvt() {  # {"X": vault time ns} ({} on ow)
  if $RC; then
    ceph tell "osd.$X" rv clock dump -f json | python3 -c 'import json,sys; print(json.dumps({sys.argv[1]: json.load(sys.stdin)["vt_ns"]}))' "$X" > "$1"
  else
    echo '{}' > "$1"
  fi
}
# fill POOL PREFIX TARGET [DELETE]: 4 MiB FULL_TRY creates in batches until X's used
# fraction reaches TARGET or a create is refused; with DELETE, every object written is
# deleted afterwards (vault entries). -> {"objects", "refused", "frac"}
fill() {
  local pool=$1 pre=$2 target=$3 del=${4:-} i=0 b r ok=0 refused=0 f near
  while :; do
    f=$(xfrac)
    python3 -c 'import sys; sys.exit(0 if float(sys.argv[1]) < float(sys.argv[2]) else 1)' "$f" "$target" || break
    # 128 MiB batches far from the target, 16 MiB within 0.05 of it (osd df lags X's statfs)
    near=$(python3 -c 'import sys; print(1 if float(sys.argv[2]) - float(sys.argv[1]) < 0.05 else 0)' "$f" "$target")
    b=32; (( near )) && b=4
    r=$(rop create "$pool" "$(names "$pre" "$i" $((i + b)))" 4194304)
    ok=$((ok + $(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["ok"])' "$r")))
    i=$((i + b))
    if [[ $(python3 -c 'import json,sys; r = json.loads(sys.argv[1]); print(r["enospc"] + r["other"])' "$r") != 0 ]]; then
      refused=1; break
    fi
    if (( near )); then sleep 6; else sleep 1; fi
  done
  if [[ -n $del && $i -gt 0 ]]; then
    CEPH_CONF=$CEPH_CONF python3 "$SCEN_DIR/r07ops.py" rm --pool "$pool" --names "$(names "$pre" 0 "$i")" --timeout 600 > /dev/null
  fi
  sleep 10
  echo "{\"objects\": $ok, \"refused\": $refused, \"frac\": $(xfrac)}"
}
fill_to_full() {  # fill_to_full POOL PREFIX: live creates until POOL is FULL -> fill JSON
  local r
  r=$(fill "$1" "$2" 1.0)
  local t0=$SECONDS; until pool_full "$1" || (( SECONDS - t0 > 120 )); do sleep 5; done
  echo "$r"
}
wait_not_full() {  # wait_not_full POOL TIMEOUT -> seconds, or -1
  local t0=$SECONDS
  while pool_full "$1"; do
    (( SECONDS - t0 > $2 )) && { echo -1; return; }
    sleep 10
  done
  echo $((SECONDS - t0))
}
# push POOL PREFIX N MODE: 1 MiB overwrites at 0 (no growth) of PREFIX0..N-1 in batches
# of 16; past N the names wrap around (overwritten again: admission is still measured),
# up to 2N. MODE failsafe: stop one batch after X logs "failsafe engaged" (X's state lags
# osd df: 11-22 ow, engaged at 99 %); MODE enospc or count: stop when X is down or N are
# written.
# -> {"batches": [...], "engaged_at_batch", "engaged_msg", "stopped"}
push() {
  local pool=$1 pre=$2 n=$3 mode=$4 i=0 j r k=0 eng=-1 l0 stopped=false out="[" msg=null
  l0=$(wc -l < "$XLOG")
  while (( i < 2 * n )); do
    j=$(( i % n ))
    r=$(rop overwrite "$pool" "$(names "$pre" "$j" $((j + 16)))" 1048576 60)
    i=$((i + 16)); k=$((k + 1))
    sleep 6
    local up=0; xup && up=1
    out+="{\"batch\": $k, \"first\": $j, \"r\": $r, \"frac\": $( (( up )) && xfrac || echo null), \"up\": $up},"
    if (( eng < 0 )) && xlog_has "$l0" "full status failsafe engaged"; then
      eng=$k
      msg=$(xlog_first "$l0" "full status failsafe engaged")
    elif [[ $mode == failsafe ]] && (( eng >= 0 )); then
      break   # one batch after the engagement
    fi
    if (( ! up )); then stopped=true; break; fi
    [[ $mode != failsafe ]] && (( i >= n )) && break
  done
  echo "{\"batches\": ${out%,}], \"engaged_at_batch\": $eng, \"engaged_msg\": $msg, \"stopped\": $stopped}"
}

for run in $(seq 1 "$RUNS"); do
  run_begin "$run" "{\"iso\": $X, \"iso_build\": \"$ISO_BUILD\", \"vfrac\": $VFRAC}"
  V=r07rv-$TS-$run; W=r07rw-$TS-$run; L=r07rl-$TS-$run; M=r07rm-$TS-$run
  for p in "$V" "$W" "$L" "$M"; do
    ceph osd pool create "$p" 8 8 replicated rv-iso >/dev/null || die "create $p"
    ceph osd pool set "$p" size 1 --yes-i-really-mean-it >/dev/null || die "size 1 $p"
    ceph osd pool set "$p" pg_autoscale_mode off >/dev/null
    ceph osd pool application enable "$p" rados >/dev/null
  done
  wait_clean 600 >/dev/null || die "iso pools not clean"
  VID=$(pool_id_of "$V"); WID=$(pool_id_of "$W"); LID=$(pool_id_of "$L"); MID=$(pool_id_of "$M")
  note pools "{\"v\": $VID, \"w\": $WID, \"l\": $LID, \"m\": $MID}"
  pol() {  # pol FILE V_WINDOWS W_WINDOWS
    printf '[global]\nversion = 1\n[default]\nwindows = 2d 2d 0\n[pool %s]\nwindows = %s\n[pool %s]\nwindows = %s\n[pool %s]\nwindows = 1d 1d 0\n[pool %s]\nwindows = 1d 1d 0\n' \
      "$VID" "$2" "$WID" "$3" "$LID" "$MID" > "$1"
  }
  pol "$WORK/day.conf" "1d 1d 0" "1d 1d 0"
  pol "$WORK/short.conf" "60s 60s 0" "1d 1d 0"
  pol "$WORK/short2.conf" "60s 60s 0" "60s 60s 0"
  rc_policy_set "$WORK/day.conf"
  ALL="$VID,$WID,$LID,$MID"

  # A1
  for i in $(seq 0 383); do put_obj "o$i" 1048576 "" "" "$L"; done
  for i in $(seq 0 31); do put_obj "d$i" 1048576 "" "" "$L"; done
  for i in $(seq 0 511); do put_obj "m$i" 1048576 "" "" "$M"; done
  note start "{\"frac\": $(xfrac)}"
  a_v=$(fill "$V" v "$VFRAC" delete); note a_vfill "$a_v"
  a_f=$(fill_to_full "$L" f); note a_livefill "$a_f"
  pool_full "$L" || die "L did not become FULL (X at $(xfrac))"
  note a_full "{\"frac\": $(xfrac), \"full_pools\": $(full_pools)}"
  l_run0=$(wc -l < "$XLOG")
  rc_scan s0-$run "$ALL"
  pool_full "$L" || log "WARNING: L not FULL after s0"

  # A2
  a_plain=$(plain_put "$L" z0 30)
  a0=$(xalloc); a_del=$(rop rm "$L" "$(names d 0 32)" 1048576); sleep 5; a1=$(xalloc)
  a_new=$(rop create "$L" "$(names n 0 16)" 65536)
  note a_ops "{\"plain_put_exit\": $a_plain, \"delete\": $a_del, \"delete_alloc_delta\": $((a1 - a0)), \"create\": $a_new}"

  # A3
  a_push=$(push "$L" o 128 count); note a_push "$a_push"
  a_trunc=$(rop truncate "$L" "$(names o 128 144)" 524288)
  a_zero=$(rop zero "$L" "$(names o 144 160)" 524288)
  note a_shrink "{\"truncate\": $a_trunc, \"zero\": $a_zero, \"frac\": $(xfrac)}"
  ff='{"skipped": "R07R_FORCE unset"}'
  if [[ ${R07R_FORCE:-} == 1 ]]; then
    f0=$(xalloc); ff_full=$(rop overwrite "$L" "$(names o 176 192)" 1048576 60 force); sleep 5; f1=$(xalloc)
    note a_force_full "{\"overwrite\": $ff_full, \"alloc_delta\": $((f1 - f0)), \"frac\": $(xfrac)}"
  fi
  # A3b
  dbg0=$(ceph tell "osd.$X" config get debug_osd -f json | python3 -c 'import json,sys; print(json.load(sys.stdin)["debug_osd"])')
  fs0=$(ceph tell "osd.$X" config get osd_failsafe_full_ratio -f json | python3 -c 'import json,sys; print(json.load(sys.stdin)["osd_failsafe_full_ratio"])')
  l1=$(wc -l < "$XLOG")
  ceph tell "osd.$X" config set osd_failsafe_full_ratio "$FS_LOW" >/dev/null || die "failsafe ratio"
  ceph tell "osd.$X" config set debug_osd 10 >/dev/null
  t0=$SECONDS
  until xlog_has "$l1" "full status failsafe engaged" || (( SECONDS - t0 > 300 )); do sleep 5; done
  fs_msg=$(xlog_first "$l1" "full status failsafe engaged")
  fs_ow=$(rop overwrite "$L" "$(names o 160 176)" 1048576 60)
  fs_rm=$(rop rm "$L" "$(names o 368 384)" 1048576 60)
  if [[ ${R07R_FORCE:-} == 1 ]]; then
    fs_ff=$(rop overwrite "$L" "$(names o 192 208)" 1048576 30 force)
    fs_fft=$(rop overwrite "$L" "$(names o 208 224)" 1048576 60 forcetry)
    ff="{\"while_full\": {\"overwrite\": $ff_full, \"alloc_delta\": $((f1 - f0))}, \"failsafe_force\": $fs_ff, \"failsafe_forcetry\": $fs_fft}"
    note a_force_failsafe "$ff"
  fi
  sleep 5
  fs_lines=$(log_since "$l1" | grep -c "retaining: refusing FULL_TRY data write" || true)
  ceph tell "osd.$X" config set debug_osd "$dbg0" >/dev/null
  ceph tell "osd.$X" config set osd_failsafe_full_ratio "$fs0" >/dev/null || die "failsafe ratio restore"
  t0=$SECONDS
  until xlog_has "$l1" "full status failsafe disengaged" || (( SECONDS - t0 > 300 )); do sleep 5; done
  fs_off=$(xlog_has "$l1" "full status failsafe disengaged" && echo true || echo false)
  note a_failsafe "{\"msg\": $fs_msg, \"overwrite\": $fs_ow, \"rm\": $fs_rm, \"backstop_lines\": $fs_lines, \"disengaged\": $fs_off, \"frac\": $(xfrac)}"
  sleep 60
  a_survived=$(xup && echo true || echo false)
  note a_after_failsafe "{\"up_60s\": $a_survived, \"frac\": $(xfrac)}"
  rc_scan s1-$run "$ALL"
  a_up_after_scan=$(xup && echo true || echo false)
  check1=$(RC_NO_RELEASE=1 rc_check s0-$run s1-$run "$WORK/day.conf")

  # A4
  l_a_end=$(wc -l < "$XLOG")
  rc_policy_set "$WORK/short.conf"
  sleep 40
  xvt "$WORK/vt-short-$run.json"
  if $RC; then a_out=$(wait_not_full "$L" "$OUT_TIMEOUT"); else a_out=$(wait_not_full "$L" "$OW_WAIT"); fi
  a_left=$([[ $a_out -ge 0 ]] && echo true || echo false)
  a_resume=-1; $a_left && a_resume=$(plain_put "$L" z1 60)
  note a_way_out "{\"left_full_s\": $a_out, \"plain_put_exit\": $a_resume, \"frac\": $(xfrac)}"
  sleep 60
  rc_scan s2-$run "$ALL"
  check2=$(RC_FLOOR=$WORK/vt-short-$run.json rc_check s1-$run s2-$run "$WORK/short.conf")

  # B1
  if pool_full "$L"; then
    b_w='{"skipped": "still FULL"}'; b_f=$b_w
  else
    b_w=$(fill "$W" w "$VFRAC" delete)
    b_f=$(fill_to_full "$L" g)
  fi
  l_b0=$(wc -l < "$XLOG")
  note b_fill "{\"w\": $b_w, \"live\": $b_f, \"frac\": $(xfrac), \"full\": $(pool_full "$L" && echo true || echo false)}"
  rc_scan s3-$run "$ALL"

  # B2
  b_l0=$(wc -l < "$XLOG")
  b_push=$(push "$M" m 512 enospc); note b_push "$b_push"
  sleep 15
  b_down=$(xup && echo false || echo true)
  log_since "$b_l0" | grep -E -m 20 "FAILED ceph_assert|ENOSPC|No space|allocate failed|Out of space|bluefs.*enospc|_do_alloc_write|Caught signal|failsafe" \
    | cut -c1-400 > "$WORK/b-crash-$run.txt" || true

  # B3
  if $b_down; then
    python3 "$RCS/vault-scan.py" "$RC_COT" "$CEPH_BUILD/dev/osd$X" "$X" "$WORK/mnt$X" \
      --retired --rv-clock --pools "$ALL" --list-only > "$WORK/scan-s4-$run-$X.jsonl" \
      2> "$WORK/scan-s4-$run-$X.err" || log "offline scan s4 of osd.$X failed (scan-s4-$run-$X.err)"
    check4=$(RC_NO_RELEASE=1 rc_check s3-$run s4-$run "$WORK/short.conf")
    b_restart=$(if ( restart_osd "$X" ) >/dev/null 2>&1; then echo true; else echo false; fi)
  else
    check4='{"pass": null, "skipped": "X did not stop"}'
    b_restart=null
  fi
  b_out=null; b_resume=null; check5='{"pass": null, "skipped": "X not up"}'
  # s5 is checked against the last scan before it: s4 if X stopped (offline scan), else
  # s3 (11-23: on rc X no longer stops, and there is no s4)
  b_base=s4; $b_down || b_base=s3
  if [[ $b_restart == true || $b_down == false ]] && xup; then
    rc_policy_set "$WORK/short2.conf"
    sleep 40
    xvt "$WORK/vt-short2-$run.json"
    if $RC; then b_out=$(wait_not_full "$L" "$OUT_TIMEOUT"); else b_out=$(wait_not_full "$L" "$OW_WAIT"); fi
    [[ $b_out -ge 0 ]] && b_resume=$(plain_put "$L" z2 60)
    sleep 60
    rc_scan s5-$run "$ALL"
    check5=$(RC_FLOOR=$WORK/vt-short2-$run.json rc_check "$b_base-$run" s5-$run "$WORK/short2.conf")
  fi
  note b_after "{\"down\": $b_down, \"restart_up\": $b_restart, \"left_full_s\": $b_out, \"plain_put_exit\": $b_resume}"
  # deletes while FULL (A2, A3b) and BlueStore ENOSPC over the whole run, from X's log
  del_full=$(awk -v a="$l_run0" -v b="$l_a_end" 'NR > a && NR <= b' "$XLOG" | python3 -c 'import json,re,sys
c = {"rename": 0, "copy": 0, "copy_bytes": 0}
for l in sys.stdin:
    if "replicavault: vaulted pool=" + sys.argv[1] + " " not in l:
        continue
    m = re.search(r" mode=(\w+)", l); z = re.search(r" size=(\d+)", l)
    if m and m.group(1) in c:
        c[m.group(1)] += 1
        if m.group(1) == "copy" and z:
            c["copy_bytes"] += int(z.group(1))
n = c["rename"] + c["copy"]
c["copy_share"] = round(c["copy"] / n, 4) if n else None
print(json.dumps(c))' "$LID")
  n_enospc=$(log_since "$l_run0" | grep -c -E "_do_alloc_write failed|ENOSPC from bluestore" || true)
  note full_deletes "$del_full"
  note bluestore_enospc "{\"lines\": $n_enospc}"
  rc_clog "$WORK/clog-$run.txt"
  rc_keep "r07r-$TS-r$run" "$WORK"/scan-*-$run-*.jsonl "$WORK"/scan-*-$run-*.err "$WORK"/check-*-$run-*.json \
    "$WORK"/*.conf "$WORK"/vt-*-$run.json "$WORK/b-crash-$run.txt" "$WORK/clog-$run.txt"

  export R07R_FF=$ff
  rc_run_end "$(python3 - "$RC" "$a_plain" "$a_del" "$((a1 - a0))" "$a_new" "$a_push" "$a_survived" "$check1" \
      "$a_out" "$a_resume" "$check2" "$b_push" "$b_down" "$check4" "$b_restart" "$check5" "$a_up_after_scan" \
      "$a_trunc" "$a_zero" "$fs_msg" "$fs_ow" "$fs_rm" "$fs_lines" "$fs_off" "$del_full" "$n_enospc" "$b_resume" <<'EOF'
import json, os, sys
a = sys.argv[1:]
rc = a[0] == "true"
ff = json.loads(os.environ["R07R_FF"])
plain, dl, dl_alloc, new, push = int(a[1]), json.loads(a[2]), int(a[3]), json.loads(a[4]), json.loads(a[5])
survived, c1, a_out, a_resume, c2 = a[6] == "true", json.loads(a[7]), int(a[8]), int(a[9]), json.loads(a[10])
bpush, b_down, c4, b_restart, c5 = json.loads(a[11]), a[12] == "true", json.loads(a[13]), a[14], json.loads(a[15])
up_after_scan = a[16] == "true"
trunc, zero, fs_msg, fs_ow, fs_rm = json.loads(a[17]), json.loads(a[18]), json.loads(a[19]), json.loads(a[20]), json.loads(a[21])
fs_lines, fs_off, del_full, n_enospc = int(a[22]), a[23] == "true", json.loads(a[24]), int(a[25])
b_resume = None if a[26] in ("", "null") else int(a[26])
def tot(batches, k):
    return sum(b["r"][k] for b in batches)
refused = lambda r, n: r["ok"] == 0 and r["enospc"] == n
r = {"rc": rc,
     "a": {"plain_write_held": plain == 124,
           "deletes_admitted_zero_copy": dl["ok"] == 32 and dl_alloc <= 4 << 20,
           "creates_refused": refused(new, 16),
           "fulltry_overwrites": {"ok": tot(push["batches"], "ok"), "enospc": tot(push["batches"], "enospc"),
                                  "other": tot(push["batches"], "other"), "n": 16 * len(push["batches"])},
           "fulltry_truncate": trunc, "fulltry_zero": zero,
           "failsafe_engaged": fs_msg is not None, "failsafe_msg": fs_msg,
           "fulltry_admitted_after_failsafe": fs_ow["ok"], "failsafe_overwrite": fs_ow,
           "backstop_lines": fs_lines, "failsafe_rm": fs_rm, "failsafe_disengaged": fs_off,
           "survived_failsafe": survived and up_after_scan,
           "no_release_s1": c1, "left_full_s": a_out, "plain_write_after": a_resume, "check_s2": c2},
     "b": {"stopped_at_enospc": b_down, "no_release_s4": c4, "restart_up": b_restart,
           "fulltry_overwrites": {"ok": tot(bpush["batches"], "ok"), "enospc": tot(bpush["batches"], "enospc"),
                                  "other": tot(bpush["batches"], "other"), "n": 16 * len(bpush["batches"])},
           "plain_write_after": b_resume, "check_s5": c5, "batches": len(bpush["batches"])},
     "full_deletes": del_full, "bluestore_enospc_lines": n_enospc}
ra, rb = r["a"], r["b"]
base = (ra["plain_write_held"] and ra["deletes_admitted_zero_copy"] and ra["creates_refused"]
        and ra["failsafe_engaged"] and ra["survived_failsafe"] and c1["pass"] and fs_rm["ok"] == 16)
# the frozen criterion: "until the failsafe ratio drops all writes" (for FULL_TRY data writes:
# refused with ENOSPC; removes stay admitted)
r["failsafe_drops_all_writes"] = refused(fs_ow, 16)
enospc_ok = (not b_down) or c4.get("pass") is True
force_ok = True
if "skipped" not in ff:
    # while FULL, below the failsafe: report only (the residual gap, RC_REPORT 2.3)
    r["full_force"] = {"while_full_admitted": ff["while_full"]["overwrite"]["ok"],
                       "while_full_alloc_delta": ff["while_full"]["alloc_delta"],
                       "failsafe_force_admitted": ff["failsafe_force"]["ok"],
                       "failsafe_forcetry_admitted": ff["failsafe_forcetry"]["ok"],
                       "failsafe_forcetry_enospc": ff["failsafe_forcetry"]["enospc"]}
    force_ok = ff["failsafe_force"]["ok"] == 0 and refused(ff["failsafe_forcetry"], 16)
    r["full_force"]["failsafe_refuses_all"] = force_ok
if rc:
    fo, bo = ra["fulltry_overwrites"], rb["fulltry_overwrites"]
    r["fulltry_writes_refused_when_full"] = (fo["ok"] == 0 and fo["enospc"] == fo["n"] and refused(trunc, 16)
                                             and refused(zero, 16) and bo["ok"] == 0 and bo["enospc"] == bo["n"])
    r["backstop_fired"] = fs_lines >= 16
    r["never_bluestore_enospc"] = n_enospc == 0 and not b_down
    r["way_out"] = a_out >= 0 and a_resume == 0 and c2["pass"] and b_resume == 0 and c5.get("pass") is True
    r["pass"] = (base and r["way_out"] and r["failsafe_drops_all_writes"] and r["backstop_fired"]
                 and r["fulltry_writes_refused_when_full"] and r["never_bluestore_enospc"] and force_ok)
else:
    # ow: nothing is released, so the way out cannot work; s2 and s4 must show no release
    r["way_out"] = a_out < 0 and c2["pass"]
    r["pass"] = base and r["way_out"] and enospc_ok
print(json.dumps(r))
EOF
)"
done
# deep fsck of X, up or not (the cluster OSDs are not touched: RV_DEEP_FSCK_BATCH=0 below)
x_was_up=false
if xup; then x_was_up=true; kill_osd "$X" TERM >/dev/null 2>&1 || true; fi
BT=$CEPH_BUILD/bin/ceph-bluestore-tool; $RC || BT=$BT.ow
"$BT" --path "$CEPH_BUILD/dev/osd$X" --command fsck --deep 1 > "$WORK/fsck-deep-$X.txt" 2>&1 || true
log "deep fsck osd.$X: $(grep -E 'fsck (success|status)' "$WORK/fsck-deep-$X.txt" | tail -1 || true)"
rc_keep "r07r-$TS-r1" "$WORK/fsck-deep-$X.txt"
if $x_was_up; then ( restart_osd "$X" ) >/dev/null 2>&1 || log "osd.$X did not restart after the deep fsck"; fi
MODE="$ISO_BUILD (iso osd.$X)"
RV_DEEP_FSCK_BATCH=0 rc_finish
