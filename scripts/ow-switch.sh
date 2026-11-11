#!/usr/bin/env bash
# Switch the vstart cluster to the overwrite-retention build with retention on.
#
#   scripts/ow-switch.sh on    add rv_overwrite_retention = true and rv_epoch_seconds
#                              (OW_EPOCH_S, default 300) to the [osd] section of
#                              $CEPH_CONF (startup options: read once at mount), then
#                              use-build.sh ow, then check every OSD's values
#   scripts/ow-switch.sh off   remove those lines again (the pgd build ignores them,
#                              but a later vanilla/pgd phase should not carry them)
#
# The previous ceph.conf is kept as ceph.conf.pre-ow-<ts>.
set -euo pipefail
source "$(dirname "$0")/lib.sh"
rv_require_cluster
ES=${OW_EPOCH_S:-300}
ts=$(date +%Y%m%dT%H%M%S)
case ${1:-} in
  on)
    cp "$CEPH_CONF" "$CEPH_CONF.pre-ow-$ts"
    sed -i '/^rv_overwrite_retention\|^rv_epoch_seconds\|^# ow spike/d' "$CEPH_CONF"
    sed -i "0,/^\[osd\]\$/s//[osd]\n# ow spike (scripts\/ow-switch.sh)\nrv_overwrite_retention = true\nrv_epoch_seconds = $ES/" "$CEPH_CONF"
    grep -A3 '^\[osd\]$' "$CEPH_CONF" | head -4 >&2
    "$(dirname "$0")/use-build.sh" ow
    for n in $(osd_ids); do
      v=$(ceph tell "osd.$n" config get rv_overwrite_retention -f json)
      e=$(ceph tell "osd.$n" config get rv_epoch_seconds -f json)
      log "osd.$n: $v $e"
      [[ $v == *true* && $e == *"\"$ES\""* ]] || die "osd.$n did not start with retention on"
    done
    ;;
  off)
    cp "$CEPH_CONF" "$CEPH_CONF.pre-ow-off-$ts"
    sed -i '/^rv_overwrite_retention\|^rv_epoch_seconds\|^# ow spike/d' "$CEPH_CONF"
    ;;
  *) die "usage: $0 on|off" ;;
esac
