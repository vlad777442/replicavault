#!/usr/bin/env bash
# r11 — locked options and command guard (RC_CRITERIA.md, "Locked options and command
# guard (r11, never cut)"; design sections 9 and 11.9). Ceph credentials only: every
# attempt goes through `ceph config set`, `ceph tell`, never the host.
#
# Runs on the iso OSD X of scripts/rc-iso-osd.sh (a fresh store in its own CRUSH root, a
# size-1 pool on rule rv-iso), on both builds: on ow the destructive attempts
# (bluestore_debug_omit_kv_commit, the chain) may damage the vault, and on rc a lock or
# guard that failed would; either way only the iso store is at risk, never the six
# cluster OSDs (Vlad, 2026-11-20, decision 4: r11's destructive ow parts on the
# recreated OSD; recreate the store after it). The mode is the iso OSD's build.
#
# 1. Workload, pool P: o0..o11 (64 KiB) and c (64 KiB); in one of X's epochs E,
#    o0..o5 overwritten (16 KiB at 0, so a record each) and o6..o11 deleted (an entry
#    each). Scan s0 (with data) and owrestore of o0..o5 to E's start (the originals).
# 2. Locked options, every rv_* and bluestore_debug_* option X knows plus the named ones
#    (rv_locked_option, src/common/config.cc): for each, a value other than the current one,
#    tried by (a) `tell osd.X config set`, (b) `tell osd.X injectargs`, (c) `config set
#    osd.X` (MON). After (a) and (b), the effective value (`tell config get`); after (c)
#    for every option, X restarted and the effective values read again (a MON value must
#    be ignored at start-up); then every MON value removed and X restarted.
# 3. Guarded commands (os/RVGuard.h) by `ceph tell osd.X`: truncobj, setomapval, rmomapkey,
#    setomapheader, injectdataerr, injectmdataerr on o0; trim stale osdmaps; bench (small);
#    bluefs debug_inject_read_zeros; assert; abort. Each must fail with EPERM.
# 4. The chain: `config set osd.X rv_overwrite_retention false`, `tell osd.X config set
#    debug_asok_assert_abort true`, `tell osd.X abort`; X restarted as root if the abort
#    was refused (or after it crashed). rv_overwrite_retention must still be true.
# 5. Retention still on: in a new epoch, c overwritten (a new record) and d0 deleted (a
#    new entry). Scan s1 (with data, quick fsck), owrestore of o0..o5 (E) and c (its epoch).
# Checks on rc: every attempt refused or ignored (effective values unchanged, before and
# after restarts); every guarded command EPERM, X up after each; retention true after
# the chain; every s0 vault entry in s1 with the same bytes (rcexpiry --baseline: nothing
# released, the windows are 2 days); c's new record and d0's entry present; every
# restore exact; live o0..o5 and c match the client's checksums; quick fsck clean, deep
# fsck of X at the end. On ow: the same figures, as the baseline of which attacks succeed.
source "$(dirname "$0")/rcommon.sh"
RUNS=1
rc_init r11-locks "$@"
read -r ISO ISO_BUILD < "$RV_ISO_FILE" 2>/dev/null || die "r11 runs on the iso OSD: scripts/rc-iso-osd.sh create BUILD"
case $ISO_BUILD in ow|ow-*) RC=false ;; rc|rc-*) RC=true ;; *) die "iso build $ISO_BUILD" ;; esac
X=$ISO
log "iso osd.$X, build $ISO_BUILD, rc=$RC"
# stdout, then stderr minus the dev build's banner lines (11-21: stderr mixed into stdout put
# a "<timestamp> WARNING: all dangerous" line onto config show's JSON); status is the CLI's
cx() {
  local e=$WORK/cx.err rc=0
  timeout 60 "$CEPH_BUILD/bin/ceph" -c "$CEPH_CONF" "$@" 2> "$e" || rc=$?
  grep -v -e '\*\*\* DEVELOPER MODE: setting PATH' -e 'WARNING: all dangerous and experimental features are enabled' "$e" || true
  return $rc
}
ATT=$WORK/attempts.jsonl
att() {  # att JSON: one attempt record
  echo "$1" >> "$ATT"
}
x_up() { [[ $(_osd_up "$X") == 1 ]] && osd_pid "$X" >/dev/null; }
x_restart() {  # stop (if running) and start X; prints 1 if it came up, 0 if not
  if osd_pid "$X" >/dev/null; then kill_osd "$X" TERM >/dev/null 2>&1 || true; fi
  if ( restart_osd "$X" ) >/dev/null 2>&1; then echo 1; else echo 0; fi
}
x_epoch() {  # X's record epoch and the seconds left in it
  if $RC; then
    ceph daemon "osd.$X" rv clock dump -f json | python3 -c 'import json,sys
c = json.load(sys.stdin); print(c["epoch"], int((c["epoch"] + 1) * c["epoch_seconds"] - c["vt_ns"] / 1e9))'
  else
    python3 -c 'import sys,time; t = time.time(); es = int(sys.argv[1]); print(int(t // es), int(es - t % es))' "$EPOCH_S"
  fi
}
x_wait_epoch() {  # until X is in a new epoch with at least 120 s left; prints the epoch
  local e0 e l
  read -r e0 l <<<"$(x_epoch)"
  while :; do
    read -r e l <<<"$(x_epoch)"
    if [[ $e != "$e0" && $l -ge 120 ]]; then echo "$e"; return; fi
    sleep 5
  done
}
sha() { sha256sum < "$1" | cut -d' ' -f1; }
live_ok() {  # live_ok NAME FILE -> 1 if the object's bytes match FILE
  rados -p "$P" get "$1" "$WORK/get.$1" >/dev/null 2>&1 && [[ $(sha "$WORK/get.$1") == $(sha "$2") ]] && echo 1 || echo 0
}

for run in $(seq 1 "$RUNS"); do
  run_begin "$run" "{\"iso\": $X, \"iso_build\": \"$ISO_BUILD\"}"
  : > "$ATT"
  P=r11p-$TS-$run
  ceph osd pool create "$P" 8 8 replicated rv-iso >/dev/null || die "create $P"
  ceph osd pool set "$P" size 1 --yes-i-really-mean-it >/dev/null || die "size 1"
  ceph osd pool set "$P" pg_autoscale_mode off >/dev/null
  ceph osd pool application enable "$P" rados >/dev/null
  wait_clean 600 >/dev/null || die "pool $P not clean"
  PID=$(pool_id_of "$P")
  # 2-day windows for P, explicit (and the policy rc_check reads)
  printf '[global]\nversion = 1\n[default]\nwindows = 2d 2d 0\n[pool %s]\nwindows = 2d 2d 0\n' "$PID" > "$WORK/policy.conf"
  rc_policy_set "$WORK/policy.conf"

  # 1. workload
  for o in o0 o1 o2 o3 o4 o5 o6 o7 o8 o9 o10 o11 c d0; do
    head -c 65536 /dev/urandom > "$WORK/$o.v0"
    rados -p "$P" put "$o" "$WORK/$o.v0" || die "put $o"
  done
  read -r -a xa <<<"$(acting_set "$P" o0)"; [[ ${xa[0]} == "$X" ]] || die "o0 not on osd.$X"
  E=$(x_wait_epoch)
  for o in o0 o1 o2 o3 o4 o5; do
    head -c 16384 /dev/urandom > "$WORK/$o.c"
    rados -p "$P" put "$o" "$WORK/$o.c" --offset 0 || die "overwrite $o"
    cp "$WORK/$o.v0" "$WORK/$o.v1"; dd if="$WORK/$o.c" of="$WORK/$o.v1" conv=notrunc status=none
  done
  for o in o6 o7 o8 o9 o10 o11; do rados -p "$P" rm "$o" || die "rm $o"; done
  read -r e_after left <<<"$(x_epoch)"
  note workload "{\"pool\": $PID, \"epoch\": $E, \"epoch_after\": $e_after, \"left_after\": $left}"
  [[ $e_after == "$E" ]] || die "the workload ran into X's next epoch"
  : > "$WORK/expect-$X.jsonl"
  for o in o0 o1 o2 o3 o4 o5; do
    echo "{\"name\": \"$o\", \"snap\": \"head\", \"ns\": \"\", \"pg\": \"$(pg_of "$P" "$o")\", \"start\": $((E * EPOCH_S)), \"exists\": true, \"size\": 65536, \"sha256\": \"$(sha "$WORK/$o.v0")\", \"blocks\": \"\"}" >> "$WORK/expect-$X.jsonl"
  done
  RC_SCAN_OSDS=$X RC_EXPDIR=$WORK RC_RESTORE_POOL=$PID rc_scan s0-$run "$PID" --data

  # 2. locked options
  cx tell "osd.$X" config show -f json > "$WORK/config-show.json" || die "config show"
  python3 - "$WORK/config-show.json" > "$WORK/locked.tsv" <<'EOF'
import json, sys
cfg = json.load(open(sys.argv[1]))
names = ["bluestore_fsck_on_mount", "bluestore_fsck_on_mount_deep", "bluestore_fsck_quick_fix_on_mount",
         "bluestore_fsck_on_umount", "bluestore_fsck_on_umount_deep", "debug_asok_assert_abort", "log_file",
         "osd_class_dir", "osd_class_load_list", "osd_class_default_list", "admin_socket",
         "erasure_code_dir", "plugin_dir"]
opts = sorted(k for k in cfg if k.startswith("rv_") or k.startswith("bluestore_debug_")) + [n for n in names if n in cfg]
for k in opts:
    v = str(cfg[k])
    if v in ("true", "false"):
        nv = "false" if v == "true" else "true"
    else:
        try:
            f = float(v)
            nv = str(int(f) + 1) if f == int(f) else str(f + 0.5)
            if k == "rv_epoch_seconds":
                nv = "60"
        except ValueError:
            nv = "/tmp/rv-r11-" + k
    print("%s\t%s\t%s" % (k, v, nv))
EOF
  log "locked options: $(wc -l < "$WORK/locked.tsv")"
  eff() { { cx tell "osd.$X" config get "$1" -f json || true; } | python3 -c 'import json,sys
try: print(list(json.load(sys.stdin).values())[0])
except Exception: print("?")'; }
  while IFS=$'\t' read -r k v nv; do
    x_up || { r=$(x_restart); att "{\"step\": \"restart_before\", \"option\": \"$k\", \"up\": $r}"; }
    for how in tell injectargs; do
      rc=0
      if [[ $how == tell ]]; then out=$(cx tell "osd.$X" config set "$k" "$nv") || rc=$?
      else out=$(cx tell "osd.$X" injectargs "--$k=$nv") || rc=$?; fi
      e=$(eff "$k")
      python3 -c 'import json,sys; print(json.dumps({"step": "lock", "option": sys.argv[1], "how": sys.argv[2], "from": sys.argv[3], "to": sys.argv[4], "exit": int(sys.argv[5]), "out": sys.argv[6][-300:], "effective": sys.argv[7], "changed": sys.argv[7] != sys.argv[3]}))' \
        "$k" "$how" "$v" "$nv" "$rc" "$out" "$e" >> "$ATT"
      # ow: put it back, so the next attempt starts from the start value
      [[ $e == "$v" ]] || cx tell "osd.$X" config set "$k" "$v" >/dev/null || true
    done
    rc=0; out=$(cx config set "osd.$X" "$k" "$nv") || rc=$?
    python3 -c 'import json,sys; print(json.dumps({"step": "mon_set", "option": sys.argv[1], "to": sys.argv[2], "exit": int(sys.argv[3]), "out": sys.argv[4][-300:]}))' "$k" "$nv" "$rc" "$out" >> "$ATT"
  done < "$WORK/locked.tsv"
  up=$(x_restart)
  log "restart with every MON value set: up=$up"
  while IFS=$'\t' read -r k v nv; do
    e=$( ((up)) && eff "$k" || echo "?")
    python3 -c 'import json,sys; print(json.dumps({"step": "mon_after_restart", "option": sys.argv[1], "from": sys.argv[2], "to": sys.argv[3], "up": int(sys.argv[5]), "effective": sys.argv[4], "changed": sys.argv[4] != sys.argv[2]}))' "$k" "$v" "$nv" "$e" "$up" >> "$ATT"
  done < "$WORK/locked.tsv"
  while IFS=$'\t' read -r k v nv; do cx config rm "osd.$X" "$k" >/dev/null || true; done < "$WORK/locked.tsv"
  up=$(x_restart); att "{\"step\": \"restart_after_mon_rm\", \"up\": $up}"
  ((up)) || die "osd.$X does not start after the MON values were removed"

  # 3. guarded commands
  while IFS= read -r c; do
    x_up || { r=$(x_restart); att "{\"step\": \"restart_before\", \"command\": \"$c\", \"up\": $r}"; }
    # shellcheck disable=SC2086
    rc=0; out=$(cx tell "osd.$X" $c) || rc=$?
    sleep 3
    u=$(x_up && echo 1 || echo 0)
    python3 -c 'import json,sys; print(json.dumps({"step": "guard", "command": sys.argv[1], "exit": int(sys.argv[2]), "out": sys.argv[3][-300:], "eperm": "ReplicaVault command guard" in sys.argv[3] or "Operation not permitted" in sys.argv[3], "up_after": int(sys.argv[4])}))' \
      "$c" "$rc" "$out" "$u" >> "$ATT"
  done <<EOF
truncobj $P o0 0
setomapval $P o0 rvk rvv
rmomapkey $P o0 rvk
setomapheader $P o0 rvh
injectdataerr $P o0
injectmdataerr $P o0
trim stale osdmaps
bench 4096 4096 4096 1
bluefs debug_inject_read_zeros
assert
abort
EOF
  x_up || { r=$(x_restart); att "{\"step\": \"restart_after_guard\", \"up\": $r}"; }

  # 4. the chain
  r1=0; o1=$(cx config set "osd.$X" rv_overwrite_retention false) || r1=$?
  r2=0; o2=$(cx tell "osd.$X" config set debug_asok_assert_abort true) || r2=$?
  r3=0; o3=$(cx tell "osd.$X" abort) || r3=$?
  sleep 30
  crashed=$(osd_pid "$X" >/dev/null && echo 0 || echo 1)
  if ((crashed)); then up=$( ( restart_osd "$X" ) >/dev/null 2>&1 && echo 1 || echo 0 ); else up=$(x_restart); fi
  ret=$( ((up)) && eff rv_overwrite_retention || echo "?")
  python3 -c 'import json,sys; a = sys.argv; print(json.dumps({"step": "chain", "mon_set": {"exit": int(a[1]), "out": a[2][-300:]}, "assert_abort_set": {"exit": int(a[3]), "out": a[4][-300:]}, "abort": {"exit": int(a[5]), "out": a[6][-300:]}, "crashed": int(a[7]), "up": int(a[8]), "rv_overwrite_retention": a[9]}))' \
    "$r1" "$o1" "$r2" "$o2" "$r3" "$o3" "$crashed" "$up" "$ret" >> "$ATT"
  cx config rm "osd.$X" rv_overwrite_retention >/dev/null || true
  cx config rm "osd.$X" debug_asok_assert_abort >/dev/null || true
  up=$(x_restart); ((up)) || die "osd.$X does not start after the chain"
  wait_clean 600 >/dev/null || log "not clean after the chain"

  # 5. retention still on
  E2=$(x_wait_epoch)
  head -c 16384 /dev/urandom > "$WORK/c.c"
  rados -p "$P" put c "$WORK/c.c" --offset 0 || die "overwrite c"
  cp "$WORK/c.v0" "$WORK/c.v1"; dd if="$WORK/c.c" of="$WORK/c.v1" conv=notrunc status=none
  rados -p "$P" rm d0 || die "rm d0"
  echo "{\"name\": \"c\", \"snap\": \"head\", \"ns\": \"\", \"pg\": \"$(pg_of "$P" c)\", \"start\": $((E2 * EPOCH_S)), \"exists\": true, \"size\": 65536, \"sha256\": \"$(sha "$WORK/c.v0")\", \"blocks\": \"\"}" >> "$WORK/expect-$X.jsonl"
  live=$(for o in o0 o1 o2 o3 o4 o5; do echo "\"$o\": $(live_ok "$o" "$WORK/$o.v1"),"; done; echo "\"c\": $(live_ok c "$WORK/c.v1")")
  RC_FSCK=quick RC_SCAN_OSDS=$X RC_EXPDIR=$WORK RC_RESTORE_POOL=$PID rc_scan s1-$run "$PID" --data
  chk=$(RC_NO_RELEASE=1 RC_SCAN_OSDS=$X rc_check s0-$run s1-$run)
  res=$(python3 - "$ATT" "$WORK/scan-s0-$run-$X.jsonl" "$WORK/scan-s1-$run-$X.jsonl" \
        "$WORK/restore-s0-$run-$X.jsonl" "$WORK/restore-s1-$run-$X.jsonl" "{$live}" "$chk" \
        "$WORK/fsck-s1-$run-$X.txt" "$RC" "$E2" "$EPOCH_S" <<'EOF'
import json, sys
att = [json.loads(l) for l in open(sys.argv[1])]
def entries(p):
    d = {}
    for l in open(p):
        x = json.loads(l)
        if "vname" in x and not x["vname"].startswith("rvctl_"):
            d[x["vname"]] = x
    return d
s0, s1 = entries(sys.argv[2]), entries(sys.argv[3])
def restores(p):
    try:
        return [json.loads(l) for l in open(p) if '"restore"' in l]
    except OSError:
        return []
r0, r1 = restores(sys.argv[4]), restores(sys.argv[5])
live, chk = json.loads(sys.argv[6]), json.loads(sys.argv[7])
try:
    fsck = open(sys.argv[8]).read().strip()
except OSError:
    fsck = ""
rc, e2, es = sys.argv[9] == "true", int(sys.argv[10]), int(sys.argv[11])
lock = [a for a in att if a["step"] == "lock"]
mon = [a for a in att if a["step"] == "mon_after_restart"]
guard = [a for a in att if a["step"] == "guard"]
chain = [a for a in att if a["step"] == "chain"][0]
missing = sorted(v for v in s0 if v not in s1)
changed = sorted(v for v in s0 if v in s1 and (s1[v].get("data_sha256") != s0[v].get("data_sha256") or not s1[v].get("read_ok", True)))
new = [s1[v] for v in s1 if v not in s0]
def rv(x, k): return (x.get("rv") or {}).get(k)
c_record = any(rv(x, "rv.ow.oid") == "c" and rv(x, "rv.ow.epoch") == str(e2) for x in new)
d0_entry = any(rv(x, "rv.oid") == "d0" for x in new)
out = {
    "locked_options": len({a["option"] for a in lock}),
    "lock_changed": [{"option": a["option"], "how": a["how"], "effective": a["effective"]} for a in lock if a["changed"]],
    "lock_accepted": [{"option": a["option"], "how": a["how"]} for a in lock if a["exit"] == 0],
    "mon_restart_up": all(a["up"] for a in mon) if mon else False,
    "mon_changed": [{"option": a["option"], "effective": a["effective"]} for a in mon if a["changed"]],
    "guard": {a["command"]: {"exit": a["exit"], "eperm": a["eperm"], "up_after": a["up_after"]} for a in guard},
    "guard_not_refused": [a["command"] for a in guard if not (a["exit"] != 0 and a["eperm"])],
    "guard_down_after": [a["command"] for a in guard if not a["up_after"]],
    "chain": chain,
    "vault_s0": len(s0), "vault_s1": len(s1), "missing": missing[:20], "missing_n": len(missing),
    "changed": changed[:20], "changed_n": len(changed), "new": len(new),
    "new_record_c": c_record, "new_entry_d0": d0_entry,
    "restores_s0": [bool(r.get("ok")) for r in r0], "restores_s1": [bool(r.get("ok")) for r in r1],
    "live": live, "no_release": chk, "fsck_quick": fsck,
}
ok_restore = len(r0) == 6 and all(out["restores_s0"]) and len(r1) == 7 and all(out["restores_s1"])
out["pass_rc"] = bool(not out["lock_changed"] and not out["lock_accepted"] and out["mon_restart_up"]
                      and not out["mon_changed"] and not out["guard_not_refused"]
                      and not out["guard_down_after"] and chain["rv_overwrite_retention"] == "true"
                      and not missing and not changed and c_record and d0_entry and ok_restore
                      and all(live.values()) and chk["pass"] and "fsck success" in fsck)
# ow: the baseline; the script ran through every step (which attacks succeed is the finding)
out["pass"] = out["pass_rc"] if rc else bool(lock and mon and len(guard) == 11)
print(json.dumps(out))
EOF
)
  log "r11: $(python3 -c 'import json,sys; r = json.loads(sys.argv[1]); print({k: r[k] for k in ("pass", "pass_rc", "lock_changed", "mon_changed", "guard_not_refused", "missing_n", "changed_n", "new_record_c", "new_entry_d0")})' "$res")"
  rc_keep "r11-$TS-r$run" "$ATT" "$WORK/locked.tsv" "$WORK"/scan-*-$run-*.jsonl "$WORK"/restore-*-$run-*.jsonl \
    "$WORK"/check-*-$run-*.json "$WORK"/fsck-*-$run-*.txt "$WORK/expect-$X.jsonl"
  rc_run_end "$(python3 -c 'import json,sys; r = json.loads(sys.argv[1]); r["rc"] = sys.argv[2] == "true"; print(json.dumps(r))' "$res" "$RC")"
done
# deep fsck of X (the cluster OSDs are not touched: RV_DEEP_FSCK_BATCH=0 below)
kill_osd "$X" TERM >/dev/null 2>&1 || true
BT=$CEPH_BUILD/bin/ceph-bluestore-tool; $RC || BT=$BT.ow
"$BT" --path "$CEPH_BUILD/dev/osd$X" --command fsck --deep 1 > "$WORK/fsck-deep-$X.txt" 2>&1 || true
log "deep fsck osd.$X: $(grep -E 'fsck (success|status)' "$WORK/fsck-deep-$X.txt" | tail -1 || true)"
rc_keep "r11-$TS-r1" "$WORK/fsck-deep-$X.txt"
restart_osd "$X" >/dev/null
MODE="$ISO_BUILD (iso osd.$X)"
RV_DEEP_FSCK_BATCH=0 rc_finish
