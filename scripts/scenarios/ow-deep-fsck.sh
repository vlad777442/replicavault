#!/usr/bin/env bash
# One deep fsck of every OSD (each stopped in turn, noout), as the end of a batch whose
# scenarios ran with RV_DEEP_FSCK_BATCH=0 (the ow regression's g01 and g07, Vlad's
# choice 2026-11-12: one deep fsck at the end instead of ~1.5 h per scenario).
#   ow-deep-fsck.sh LABEL      -> results/$RV_RESULTS_SUBDIR/deep-fsck-LABEL-<ts>.json
set -euo pipefail
source "$(dirname "$0")/common.sh"
rv_require_cluster
TS=$(date +%Y%m%dT%H%M%S)
out=$RV_ROOT/results/${RV_RESULTS_SUBDIR:-ow/regression}/deep-fsck-${1:-batch}-$TS.json
mkdir -p "$(dirname "$out")"
res=$(fsck_all_osds deep)
python3 -c 'import json,sys; r=json.loads(sys.argv[1]); r.update(mode=sys.argv[2], ceph_git=sys.argv[3], label=sys.argv[4]); json.dump(r, open(sys.argv[5], "w"), indent=1); print("deep fsck:", r["pass"], "->", sys.argv[5])' \
  "$res" "$(rv_build)" "$(rv_ceph_git)" "${1:-batch}" "$out"
python3 -c 'import json,sys; sys.exit(0 if json.load(open(sys.argv[1]))["pass"] else 1)' "$out"
