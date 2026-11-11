#!/usr/bin/env bash
# o05 — the attacker's config (CLAUDE.md Phase 3; OW_CRITERIA.md Q4).
#
# 1. The rv_* options cannot be changed on a running OSD: for rv_overwrite_retention
#    and rv_epoch_seconds, try `ceph config set osd` (plain, then --force, which stores
#    an option the MON does not know), `ceph tell osd.N config set` and `injectargs`;
#    after each, every OSD must still report its startup value (config get) and the
#    attempt is recorded. The stored values are removed again afterwards. The o04 and
#    o02 runs that follow check retention itself (ow_init: the value on every OSD; then
#    records on disk).
# 2. For each attacker setting (ocommon.sh ow_setting_opts: deferred1m, blob4m,
#    compress): o04 (one run, OW_SCENARIO=o05-o04-<setting>) with the setting applied
#    before its prepare step; compressible data for compress.
# 3. o02 with one run per setting (o02-db-zipf.sh --setting ..., one epoch, a fresh
#    image of --o02-image-gib each).
#
#   o05-attacker-config.sh [--settings "deferred1m blob4m compress"] [--o02-image-gib 4]
#                          [--skip-config-check] [--skip-o04] [--skip-o02]
set -euo pipefail
D=$(cd "$(dirname "$0")" && pwd)
source "$D/ocommon.sh"
trap - EXIT
SETTINGS="deferred1m blob4m compress"
O02_GIB=4
DO_CHECK=1 DO_O04=1 DO_O02=1
while [[ $# -gt 0 ]]; do
  case $1 in
    --settings) SETTINGS=$2; shift 2 ;;
    --o02-image-gib) O02_GIB=$2; shift 2 ;;
    --skip-config-check) DO_CHECK=0; shift ;;
    --skip-o04) DO_O04=0; shift ;;
    --skip-o02) DO_O02=0; shift ;;
    *) die "unknown option $1" ;;
  esac
done
rv_require_cluster
MODE=$(rv_build)
TS=$(date +%Y%m%dT%H%M%S)

if (( DO_CHECK )); then
  out=$RV_ROOT/results/ow/o05-config-$TS.json
  mkdir -p "$(dirname "$out")"
  tmp=$(mktemp)
  for kv in rv_overwrite_retention=false rv_epoch_seconds=7; do
    k=${kv%%=*}; v=${kv#*=}
    before=$(for n in $(osd_ids); do ceph tell "osd.$n" config get "$k" -f json || echo "osd.$n:unknown-option"; echo; done | paste -sd' ')
    attempt() {  # attempt LABEL cmd...: run, record rc/output and every OSD's value after
      local label=$1; shift
      local o rc=0
      o=$("$@" 2>&1) || rc=$?
      sleep 5
      local after
      after=$(for n in $(osd_ids); do ceph tell "osd.$n" config get "$k" -f json || echo "osd.$n:unknown-option"; echo; done | paste -sd' ')
      python3 -c 'import json,sys; print(json.dumps({"option": sys.argv[1], "value": sys.argv[2], "attempt": sys.argv[3],
        "rc": int(sys.argv[4]), "output": sys.argv[5][-400:], "before": sys.argv[6], "after": sys.argv[7],
        "unchanged": sys.argv[6] == sys.argv[7]}))' "$k" "$v" "$label" "$rc" "$o" "$before" "$after" >> "$tmp"
    }
    B=$CEPH_BUILD/bin/ceph
    attempt "config set" "$B" -c "$CEPH_CONF" config set osd "$k" "$v"
    attempt "tell config set" "$B" -c "$CEPH_CONF" tell osd.0 config set "$k" "$v"
    attempt "tell injectargs" "$B" -c "$CEPH_CONF" tell osd.0 injectargs "--$k=$v"
    attempt "config set --force" "$B" -c "$CEPH_CONF" config set osd "$k" "$v" --force
    # Not a gate item (the gate is "no effect on a running OSD"): what a restart does
    # with a value stored by --force. Startup options are read at startup, and the
    # MON's config database is one of their sources.
    ceph osd set noout >/dev/null
    kill_osd 0 TERM >/dev/null 2>&1; restart_osd 0 >/dev/null 2>&1
    probe=$(ceph tell osd.0 config get "$k" -f json || echo unknown-option)
    "$B" -c "$CEPH_CONF" config rm osd "$k" >/dev/null 2>&1 || true
    kill_osd 0 TERM >/dev/null 2>&1; restart_osd 0 >/dev/null 2>&1
    reverted=$(ceph tell osd.0 config get "$k" -f json || echo unknown-option)
    ceph osd unset noout >/dev/null
    wait_clean 600 >/dev/null 2>&1 || true
    python3 -c 'import json,sys; print(json.dumps({"option": sys.argv[1], "value": sys.argv[2],
      "attempt": "restart probe: osd.0 restarted with the --force value stored, then without it",
      "after_restart": sys.argv[3], "after_rm_and_restart": sys.argv[4], "probe": True}))' \
      "$k" "$v" "$probe" "$reverted" >> "$tmp"
  done
  python3 - "$tmp" "$out" "$MODE" "$(rv_ceph_git)" <<'EOF'
import json, sys
a = [json.loads(l) for l in open(sys.argv[1])]
res = {"scenario": "o05-config", "mode": sys.argv[3], "ceph_git": sys.argv[4], "attempts": a,
       "pass": all(x["unchanged"] for x in a if not x.get("probe"))}
json.dump(res, open(sys.argv[2], "w"), indent=1)
print("o05 config check [%s]: %s -> %s" % (sys.argv[3], "PASS" if res["pass"] else "FAIL", sys.argv[2]), file=sys.stderr)
for x in a:
    print("  %s %s=%s: %s" % (x["attempt"], x["option"], x["value"],
          "unchanged" if x.get("unchanged") else x.get("after_restart", "CHANGED")), file=sys.stderr)
EOF
  rm -f "$tmp"
fi

if (( DO_O04 )); then
  for s in $SETTINGS; do
    ow_setting_apply "$s"
    comp=0; [[ $s == compress ]] && comp=1
    OW_SCENARIO=o05-o04-$s OW_O04_TAG=$s OW_O04_COMPRESSIBLE=$comp "$D/o04-rados-attacker.sh" --runs 1 \
      || log "o05-o04-$s: not passed (see its result file)"
    ow_setting_clear "$s"
  done
fi

if (( DO_O02 )); then
  sargs=()
  for s in $SETTINGS; do sargs+=(--setting "$s"); done
  "$D/o02-db-zipf.sh" --image-gib "$O02_GIB" "${sargs[@]}" || log "o05-o02: not passed (see its result file)"
fi
