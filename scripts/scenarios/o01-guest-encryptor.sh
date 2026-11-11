#!/usr/bin/env bash
# o01 — an encryptor on a guest filesystem (CLAUDE.md Phase 3; OW_CRITERIA.md Q2, Q3).
#
# A real ext4 on a krbd-mapped RBD image (layering only; notes/environment.md: krbd
# works on node5). NFILES files of mixed sizes. Then five variants, each in its own
# epoch, one after the other on the same filesystem:
#   full            full in-place encryption (read, encrypt, write back)
#   chunks50        every other 1 MiB chunk in place (PLAY)
#   pct10           10 % of every 1 MiB chunk in place (Akira)
#   newfile-discard write an encrypted copy, delete the original; mounted -o discard
#   newfile-nodiscard  the same, mounted -o nodiscard
# Per variant: the filesystem is unmounted; the epoch-start manifest of the pool (per
# 4 KiB block checksums, hole map) and the files' block maps (FIEMAP); at the epoch
# start, a block_rq_issue trace of the rbd device (tracefs, the client op log at the
# block layer), mount, encrypt, sync, unmount, trace off. At the end, one offline scan
# of every OSD restores each variant's touched objects to that variant's epoch start
# from their primary and from their retainer. Files: every file whose blocks lie in an
# object that failed to restore is counted as not restored.
#
# Needs sudo (rbd device map, mkfs, mount, tracefs); the cluster commands run as the
# invoking user.
#
#   o01-guest-encryptor.sh [--image-gib 4] [--files 1000] [--variants "full chunks50 ..."]
set -euo pipefail
IMG_GIB=4
NFILES=1000
VARIANTS="full chunks50 pct10 newfile-discard newfile-nodiscard"
args=()
while [[ $# -gt 0 ]]; do
  case $1 in
    --image-gib) IMG_GIB=$2; shift 2 ;;
    --files) NFILES=$2; shift 2 ;;
    --variants) VARIANTS=$2; shift 2 ;;
    *) args+=("$1"); shift ;;
  esac
done
source "$(dirname "$0")/ocommon.sh"
ow_init o01 --runs 1 "${args[@]}"
sudo -n true || die "o01 needs sudo"
MNT=/mnt/ow-o01-$TS
TR=/sys/kernel/tracing/instances/ow-o01-$TS
DEV=""
o01_cleanup() {
  mountpoint -q "$MNT" 2>/dev/null && sudo umount "$MNT"
  [[ -n $DEV ]] && sudo env LD_LIBRARY_PATH="$CEPH_BUILD/lib" "$CEPH_BUILD/bin/rbd" -c "$CEPH_CONF" device unmap "$DEV" 2>/dev/null
  if [[ -d $TR ]]; then
    echo 0 | sudo tee "$TR/tracing_on" "$TR/events/block/block_rq_issue/enable" >/dev/null
    sudo rmdir "$TR"
  fi
  sudo rmdir "$MNT" 2>/dev/null || true
}
trap 'o01_cleanup || true; ceph osd unset noout >/dev/null 2>&1 || true
      [[ -n ${SCEN_FINISHED:-} || ! -s $RUNS_FILE ]] || cp "$RUNS_FILE" "${OUT%.json}.partial.jsonl"
      rv_rm_work "$WORK"' EXIT

trace_start() {
  sudo mkdir -p "$TR"
  echo 65536 | sudo tee "$TR/buffer_size_kb" >/dev/null
  echo "dev == $DEVT" | sudo tee "$TR/events/block/block_rq_issue/filter" >/dev/null
  echo 1 | sudo tee "$TR/events/block/block_rq_issue/enable" >/dev/null
  echo | sudo tee "$TR/trace" >/dev/null
  echo 1 | sudo tee "$TR/tracing_on" >/dev/null
}
trace_stop() {  # trace_stop OUT -> prints the total overrun count (must be 0)
  echo 0 | sudo tee "$TR/tracing_on" >/dev/null
  sudo cat "$TR/trace" > "$1"
  sudo sh -c "cat $TR/per_cpu/cpu*/stats" | awk '/^overrun:/ {s += $2} END {print s + 0}'
}

for run in $(seq 1 "$RUNS"); do
  ow_run_begin "$run" "{\"image_gib\": $IMG_GIB, \"files\": $NFILES, \"variants\": \"$VARIANTS\"}"
  POOL=o01-$TS-r$run
  ow_pool "$POOL" 32 rbd
  PREFIX=$(ow_rbd_image "$POOL" img "${IMG_GIB}G")
  DEV=$(sudo env LD_LIBRARY_PATH="$CEPH_BUILD/lib" "$CEPH_BUILD/bin/rbd" -c "$CEPH_CONF" device map "$POOL/img" \
        -o ms_mode=prefer-crc 2>/dev/null) || die "rbd device map"
  read -r maj min < <(stat -c '%t %T' "$DEV")
  DEVT=$(( (16#$maj << 20) | 16#$min ))
  note device "{\"dev\": \"$DEV\", \"devt\": $DEVT}"
  sudo mkfs.ext4 -q -E lazy_itable_init=0,lazy_journal_init=0 "$DEV" || die "mkfs"
  sudo mkdir -p "$MNT"
  sudo mount -o discard "$DEV" "$MNT"
  sudo chown "$(id -u):$(id -g)" "$MNT"
  note fill "$(python3 "$SCEN_DIR/o01enc.py" fill "$MNT" "$NFILES" "$run")"
  sudo umount "$MNT"
  wait_clean 900 || die "not clean after the fill"
  ow_holders "$POOL" "$RUN_DIR/holders.json"
  m0=$RUN_DIR/m0.jsonl
  ow_manifest "$POOL" "$m0"
  fits=true
  nv=$(wc -w <<<"$VARIANTS"); iv=0
  vres="{"
  for v in $VARIANTS; do
    iv=$((iv + 1))
    # the files' block maps at this epoch start (read-only mount: nothing is written)
    sudo mount -o ro,noload "$DEV" "$MNT"
    python3 "$SCEN_DIR/o01enc.py" fiemap "$MNT" > "$RUN_DIR/fiemap-$v.json"
    sudo umount "$MNT"
    E=$(ow_wait_boundary)
    note "epoch_$v" "$E"
    trace_start
    opt=discard; [[ $v == *nodiscard ]] && opt=nodiscard
    t0=$(date +%s.%N)
    sudo mount -o "$opt" "$DEV" "$MNT"
    enc=$(python3 "$SCEN_DIR/o01enc.py" encrypt "$MNT" "${v%%-*}" "$((run * 10 + iv))")
    sudo umount "$MNT"
    secs=$(python3 -c "import time; print(round(time.time() - $t0, 2))")
    ovr=$(trace_stop "$RUN_DIR/trace-$v.txt")
    ow_check_epoch "$E" || { fits=false; log "variant $v did not fit in epoch $E"; }
    python3 "$OWS/owrun.py" oplog-blk "$RUN_DIR/trace-$v.txt" "$E" "$PREFIX" > "$RUN_DIR/ops-$v.jsonl"
    nops=$(wc -l < "$RUN_DIR/ops-$v.jsonl")
    log "variant $v: $enc in $secs s, $nops RADOS-level pieces traced, overrun $ovr"
    vres+="\"$v\": {\"epoch\": $E, \"encrypt\": $enc, \"seconds\": $secs, \"trace_pieces\": $nops, \"trace_overrun\": $ovr},"
    [[ $ovr == 0 ]] || fits=false
    if (( iv < nv )); then
      OW_SCAN_LATER=1 ow_evaluate "$POOL" "$E" "$m0" "$RUN_DIR/ops-$v.jsonl" "$v"
      m0=$RUN_DIR/ev-$v/m1.jsonl
    else
      ow_evaluate "$POOL" "$E" "$m0" "$RUN_DIR/ops-$v.jsonl" "$v"
    fi
  done
  # files whose blocks lie in an object that failed to restore (from the primary or
  # from the retainer), per variant
  files=$(python3 - "$RUN_DIR" "$PREFIX" "$VARIANTS" <<'EOF'
import json, os, sys
rd, prefix, variants = sys.argv[1], sys.argv[2], sys.argv[3].split()
OBJ = 4 << 20
out = {}
for v in variants:
    ev = json.load(open(os.path.join(rd, "eval-%s.json" % v)))
    bad = set(ev["q3"].get("failed_names", []))
    fm = json.load(open(os.path.join(rd, "fiemap-%s.json" % v)))
    nbad = 0
    for p, ext in fm.items():
        objs = {"%s.%016x" % (prefix, o // OBJ) for ph, ln in ext for o in range(ph - ph % OBJ, ph + ln, OBJ)}
        nbad += bool(objs & bad)
    out[v] = {"files": len(fm), "files_with_failed_objects": nbad}
print(json.dumps(out))
EOF
)
  ow_run_end "{\"epoch_fit\": $fits, \"image_bytes\": $((IMG_GIB << 30)), \"variants\": ${vres%,}}, \"files\": $files}"
  sudo env LD_LIBRARY_PATH="$CEPH_BUILD/lib" "$CEPH_BUILD/bin/rbd" -c "$CEPH_CONF" device unmap "$DEV" 2>/dev/null || true
  DEV=""
  ceph osd pool rm "$POOL" "$POOL" --yes-i-really-really-mean-it >/dev/null || log "pool rm $POOL failed"
done
POOL=o01
ow_finish
