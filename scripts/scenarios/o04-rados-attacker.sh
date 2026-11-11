#!/usr/bin/env bash
# o04 — RADOS-level attacker (CLAUDE.md Phase 3; OW_CRITERIA.md Q2, Q3).
#
# Per run, in a new pool (16 PGs, size 3): N objects of mixed sizes, some sparse, with
# xattrs and omap (o04ops.py prepare); the epoch-start manifest; then, in one epoch,
# writefull, write at offsets, truncate (shrink and extend), zero, append, remove and
# new objects through librados, plus omap_clear and rmxattr on a tenth of the objects
# (not retained: the known gap, not a failure). After the epoch: every touched object
# is restored offline from its primary and from its retainer and compared with the
# client's epoch-start checksums; retained bytes are checked against the unique bytes
# first-changed. The pool is deleted at the end of the run.
#
#   o04-rados-attacker.sh [--runs N] [--objects N]
#
# OW_O04_COMPRESSIBLE=1 writes compressible data (o05, compression_mode=force).
# OW_O04_TAG names the attacker setting in the run params (o05).
set -euo pipefail
OBJS=200
args=()
while [[ $# -gt 0 ]]; do
  case $1 in
    --objects) OBJS=$2; shift 2 ;;
    *) args+=("$1"); shift ;;
  esac
done
source "$(dirname "$0")/ocommon.sh"
ow_init "${OW_SCENARIO:-o04}" --runs 3 "${args[@]}"
comp=()
[[ ${OW_O04_COMPRESSIBLE:-0} == 1 ]] && comp=(--compressible)

for run in $(seq 1 "$RUNS"); do
  ow_run_begin "$run" "{\"objects\": $OBJS, \"setting\": \"${OW_O04_TAG:-default}\", \"compressible\": ${OW_O04_COMPRESSIBLE:-0}}"
  POOL=o04-$TS-r$run
  ow_pool "$POOL" 16
  prep=$(python3 "$SCEN_DIR/o04ops.py" prepare "$CEPH_CONF" "$POOL" "$OBJS" "$run" "${comp[@]}") || die "prepare failed"
  note prepare "$prep"
  wait_clean 600 || die "not clean after prepare"
  ow_holders "$POOL" "$RUN_DIR/holders.json"
  ow_manifest "$POOL" "$RUN_DIR/m0.jsonl"
  E=$(ow_wait_boundary)
  note epoch "$E"
  att=$(python3 "$SCEN_DIR/o04ops.py" attack "$CEPH_CONF" "$POOL" "$OBJS" "$run" "$E" "$RUN_DIR/ops.jsonl" "${comp[@]}") \
    || die "attack failed"
  fit=true; ow_check_epoch "$E" || fit=false
  note attack "$att"
  log "attack done in epoch $E (fit=$fit, $(ow_seconds_left "$E") s left)"
  ow_evaluate "$POOL" "$E" "$RUN_DIR/m0.jsonl" "$RUN_DIR/ops.jsonl" e1
  ow_run_end "{\"epoch_fit\": $fit}"
  ceph osd pool rm "$POOL" "$POOL" --yes-i-really-really-mean-it >/dev/null || log "pool rm $POOL failed"
done
POOL=o04
ow_finish
