#!/usr/bin/env bash
# o02 — database-like workload (CLAUDE.md Phase 3; OW_CRITERIA.md Q2, Q3, report-only
# latency and fragmentation). Also o05's o02 part (--setting).
#
# One RBD image (layering only, so its only data objects are rbd_data.*) in a new pool
# (32 PGs, size 3), filled with 4 MiB sequential writes. Then:
#   - a sequential read of the whole image ("before", fio bw);
#   - EPOCHS epochs, each: the epoch-start manifest (every object, per-4 KiB block
#     checksums and hole map), then fio 4 KiB random writes, zipf:1.2, iodepth 16,
#     for RUNTIME s, logged with write_iolog (the client op log);
#   - a sequential read of the whole image again ("after": fragmentation from redirect,
#     report only, pgd against ow);
#   - the offline restore of every touched object to each epoch's start, from its
#     primary and from its retainer; retained bytes per epoch against the unique bytes
#     first-changed and the image size.
#
#   o02-db-zipf.sh [--image-gib 10] [--epochs 2] [--runtime 180] [--setting S]...
#
# --setting S (o05): one run per setting, each a fresh image of --image-gib, with the
# attacker setting (ocommon.sh ow_setting_opts) applied before the fill and cleared
# after the run, and one epoch.
set -euo pipefail
IMG_GIB=10
EPOCHS=2
RUNTIME=180
SETTINGS=()
args=()
while [[ $# -gt 0 ]]; do
  case $1 in
    --image-gib) IMG_GIB=$2; shift 2 ;;
    --epochs) EPOCHS=$2; shift 2 ;;
    --runtime) RUNTIME=$2; shift 2 ;;
    --setting) SETTINGS+=("$2"); shift 2 ;;
    *) args+=("$1"); shift ;;
  esac
done
source "$(dirname "$0")/ocommon.sh"
if (( ${#SETTINGS[@]} )); then
  EPOCHS=1
  ow_init o05-o02 --runs "${#SETTINGS[@]}" "${args[@]}"
else
  SETTINGS=(default)
  ow_init o02 --runs 1 "${args[@]}"
fi

for run in $(seq 1 "$RUNS"); do
  S=${SETTINGS[$((run - 1))]}
  ow_run_begin "$run" "{\"image_gib\": $IMG_GIB, \"epochs\": $EPOCHS, \"runtime_s\": $RUNTIME, \"setting\": \"$S\"}"
  comp=()
  [[ $S == compress ]] && comp=(--buffer_compress_percentage=50 --refill_buffers)
  ow_setting_apply "$S"
  POOL=o02-$TS-r$run
  ow_pool "$POOL" 32 rbd
  PREFIX=$(ow_rbd_image "$POOL" img "${IMG_GIB}G")
  note prefix "\"$PREFIX\""
  t0=$SECONDS
  ow_fio_job fill "$POOL" img "$RUN_DIR/fill.json" --rw=write --bs=4M --iodepth=8 "${comp[@]}"
  note fill "$(ow_fio_summary "$RUN_DIR/fill.json")"
  log "filled ${IMG_GIB} GiB in $((SECONDS - t0)) s"
  wait_clean 900 || die "not clean after the fill"
  ow_fio_job seqread-before "$POOL" img "$RUN_DIR/seqread-before.json" --rw=read --bs=1M --iodepth=8
  ow_holders "$POOL" "$RUN_DIR/holders.json"
  m0=$RUN_DIR/m0.jsonl
  ow_manifest "$POOL" "$m0"
  fits=true
  fio_w="{"
  for ep in $(seq 1 "$EPOCHS"); do
    E=$(ow_wait_boundary)
    note "epoch_$ep" "$E"
    ow_fio_job "zipf-e$ep" "$POOL" img "$RUN_DIR/zipf-e$ep.json" --rw=randwrite --bs=4k \
      --random_distribution=zipf:1.2 --iodepth=16 --time_based --runtime="$RUNTIME" \
      --randseed=$((run * 100 + ep)) --write_iolog="$RUN_DIR/iolog-e$ep" "${comp[@]}"
    ow_check_epoch "$E" || { fits=false; log "epoch $ep did not fit in epoch $E"; }
    fio_w+="\"e$ep\": $(ow_fio_summary "$RUN_DIR/zipf-e$ep.json"),"
    python3 "$OWS/owrun.py" oplog-fio "$RUN_DIR/iolog-e$ep" "$E" "$PREFIX" > "$RUN_DIR/ops-e$ep.jsonl"
    if (( ep < EPOCHS )); then
      OW_SCAN_LATER=1 ow_evaluate "$POOL" "$E" "$m0" "$RUN_DIR/ops-e$ep.jsonl" "e$ep"
      m0=$RUN_DIR/ev-e$ep/m1.jsonl
    fi
  done
  # the last epoch's evaluation scans every OSD; the read "after" comes first, on the
  # live cluster, so it reads the same layout as the scan
  ow_fio_job seqread-after "$POOL" img "$RUN_DIR/seqread-after.json" --rw=read --bs=1M --iodepth=8
  ow_evaluate "$POOL" "$E" "$m0" "$RUN_DIR/ops-e$EPOCHS.jsonl" "e$EPOCHS"
  ow_run_end "{\"epoch_fit\": $fits, \"image_bytes\": $((IMG_GIB << 30)), \"fio_zipf\": ${fio_w%,}},
    \"seqread_before\": $(ow_fio_summary "$RUN_DIR/seqread-before.json"),
    \"seqread_after\": $(ow_fio_summary "$RUN_DIR/seqread-after.json")}"
  ow_setting_clear "$S"
  # deleted pools are retired on pgd/ow (no space back), but their PGs stop counting
  # against mon_max_pg_per_osd
  ceph osd pool rm "$POOL" "$POOL" --yes-i-really-really-mean-it >/dev/null || log "pool rm $POOL failed"
done
POOL=o02
ow_finish
