#!/usr/bin/env bash
# Phase 3 runner for the overwrite-retention spike: the o-scenarios on the installed
# build, in order, each logged to /data/ow-logs/<scenario>-<build>-<ts>.log. A scenario
# that fails is logged and the next one runs (the result files say what failed).
#
#   ow-phase3.sh "o02 o03 o07 o01 o05 o06" [extra args per scenario via O0x_ARGS]
#
# pgd (baselines): one run each (o04 3 on ow), o06 one run on pgd.
set -uo pipefail
D=$(cd "$(dirname "$0")" && pwd)
source "$D/../lib.sh"
rv_require_cluster
B=$(rv_build)
L=/data/ow-logs
mkdir -p "$L"
for s in ${1:-o04 o02 o03 o07 o01 o05 o06}; do
  case $s in
    o01) cmd=("$D/o01-guest-encryptor.sh" ${O01_ARGS:-}) ;;
    o02) cmd=("$D/o02-db-zipf.sh" ${O02_ARGS:-}) ;;
    o03) cmd=("$D/o03-seq-rewrite.sh" ${O03_ARGS:-}) ;;
    o04) cmd=("$D/o04-rados-attacker.sh" ${O04_ARGS:-}) ;;
    o05) cmd=("$D/o05-attacker-config.sh" ${O05_ARGS:-}) ;;
    o06) cmd=("$D/o06-alloc-crash.sh" ${O06_ARGS:-}) ;;
    o07) cmd=("$D/o07-snap-purge.sh" ${O07_ARGS:-}) ;;
    *) log "unknown scenario $s"; continue ;;
  esac
  f=$L/$s-$B-$(date +%Y%m%dT%H%M%S).log
  log "$s on $B -> $f"
  "${cmd[@]}" > "$f" 2>&1
  log "$s on $B: rc=$? ($(grep -E '^o0|runs passed|STOP|FATAL' "$f" | tail -2 | paste -sd' '))"
done
