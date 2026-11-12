#!/usr/bin/env bash
# o07 — snapshot purge (CLAUDE.md Phase 3; OW_CRITERIA.md Q2, Q3).
#
# One RBD image (layering) in a new pool, filled with 4 MiB writes; then three rounds
# of "snapshot, then partial overwrite" (fio 64 KiB random writes over a share of the
# image, the last round also some 4 KiB ones). With no I/O running: the heads'
# manifest and every clone's content (o07clones.py: the object read as of the newest
# snap the clone covers), named <object>@<clone hex>. In one epoch: `rbd snap purge`,
# then wait until snap trimming has finished (no PG in snaptrim/snaptrim_wait, every
# snaptrimq_len 0, and no clone left on any data object). Every trimmed clone is then
# restored offline from its PG's primary and from its retainer and compared with the
# client's checksums; retained bytes per clone are bounded by the clone's data extents.
#
#   o07-snap-purge.sh [--image-mib 1024] [--share 0.25] [--runs 1]
#
# The trim must finish within the epoch: on ow, clones share their blobs with the
# head and are retained by copy (OW_CRITERIA.md decision 3), so it is slower than on
# pgd (1 GiB: 388 s against 80 s, 2026-11-10).
set -euo pipefail
IMG_MIB=1024
SHARE=0.25
args=()
while [[ $# -gt 0 ]]; do
  case $1 in
    --image-mib) IMG_MIB=$2; shift 2 ;;
    --share) SHARE=$2; shift 2 ;;
    *) args+=("$1"); shift ;;
  esac
done
source "$(dirname "$0")/ocommon.sh"
ow_init o07 --runs 1 "${args[@]}"

# trim_done POOL PREFIX: no PG trimming and no clone left
trim_done() {
  ceph pg ls-by-pool "$1" -f json | python3 -c '
import json, sys
s = json.load(sys.stdin)["pg_stats"]
busy = [p["pgid"] for p in s if "snaptrim" in p["state"] or p.get("snaptrimq_len", 0)]
sys.exit(1 if busy else 0)' || return 1
  local n
  for n in $(rados -p "$1" ls | grep "^$2\."); do
    rados -p "$1" listsnaps "$n" --format json | python3 -c '
import json, sys
sys.exit(1 if [c for c in json.load(sys.stdin).get("clones", []) if c.get("id") != "head"] else 0)' || return 1
  done
}

for run in $(seq 1 "$RUNS"); do
  ow_run_begin "$run" "{\"image_mib\": $IMG_MIB, \"share\": $SHARE}"
  POOL=o07-$TS-r$run
  ow_pool "$POOL" 32 rbd
  PREFIX=$(ow_rbd_image "$POOL" img "${IMG_MIB}M")
  io_size=$(python3 -c "print(int($IMG_MIB * 2**20 * $SHARE) // 65536 * 65536)")
  ow_fio_job fill "$POOL" img "$RUN_DIR/fill.json" --rw=write --bs=4M --iodepth=8
  for s in 1 2 3; do
    rbd snap create "$POOL/img@s$s" || die "snap create s$s"
    ow_fio_job "ow$s" "$POOL" img "$RUN_DIR/ow$s.json" --rw=randwrite --bs=64k --iodepth=8 \
      --io_size="$io_size" --randseed=$((run * 10 + s))
  done
  ow_fio_job ow4k "$POOL" img "$RUN_DIR/ow4k.json" --rw=randwrite --bs=4k --iodepth=8 \
    --io_size=$((io_size / 16)) --randseed=$((run * 10 + 9))
  rbd snap ls "$POOL/img" --format json > "$RUN_DIR/snaps.json"
  note snaps "$(cat "$RUN_DIR/snaps.json")"
  wait_clean 900 || die "not clean before the purge"
  ow_holders "$POOL" "$RUN_DIR/holders.json"
  ow_manifest "$POOL" "$RUN_DIR/heads.jsonl"
  python3 "$SCEN_DIR/o07clones.py" "$CEPH_BUILD/bin/rados" "$CEPH_CONF" "$OWSPARSE" "$POOL" "$PREFIX" \
    "$RUN_DIR/clones.jsonl" "$RUN_DIR/clones.json" 2>"$RUN_DIR/clones.err" || die "o07clones failed: $(tail -3 "$RUN_DIR/clones.err")"
  note clones "$(cat "$RUN_DIR/clones.err")"
  cat "$RUN_DIR/heads.jsonl" "$RUN_DIR/clones.jsonl" > "$RUN_DIR/m0.jsonl"
  E=$(ow_wait_boundary)
  note epoch "$E"
  t0=$SECONDS
  rbd snap purge "$POOL/img" || die "snap purge"
  for k in $(seq 1 120); do
    sleep 2
    trim_done "$POOL" "$PREFIX" && break
  done
  trim_done "$POOL" "$PREFIX" || die "snap trimming not finished after 240 s"
  note trim_seconds "$((SECONDS - t0))"
  fit=true; ow_check_epoch "$E" || fit=false
  # the op log: every clone removed by the trim (owrun.py: remove -> [0, size0))
  python3 - "$RUN_DIR/clones.jsonl" "$E" > "$RUN_DIR/ops.jsonl" <<'EOF'
import json, sys
for e in map(json.loads, open(sys.argv[1])):
    print(json.dumps({"epoch": int(sys.argv[2]), "name": e["name"], "op": "remove", "off": 0, "len": 0}))
EOF
  ow_evaluate "$POOL" "$E" "$RUN_DIR/m0.jsonl" "$RUN_DIR/ops.jsonl" e1
  ow_run_end "{\"epoch_fit\": $fit, \"image_bytes\": $((IMG_MIB << 20)), \"clones\": $(python3 -c 'import json,sys; print(len(json.load(open(sys.argv[1]))))' "$RUN_DIR/clones.json")}"
  ceph osd pool rm "$POOL" "$POOL" --yes-i-really-really-mean-it >/dev/null || log "pool rm $POOL failed"
done
POOL=o07
ow_finish
