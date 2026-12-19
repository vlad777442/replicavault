#!/usr/bin/env bash
# Set rv_epoch_seconds (a startup option) in the dyn cluster's ceph.conf. Takes effect when
# the OSDs restart: run use-build.sh afterwards.   scripts/dyn/set-epoch.sh 60
set -euo pipefail
source "$(dirname "$0")/env.sh"; rv_require_cluster
[[ $1 =~ ^[0-9]+$ ]] || die "usage: $0 SECONDS"
cp "$CEPH_CONF" "$CEPH_CONF.bak-epoch"
sed -i "s/^\( *rv_epoch_seconds = \).*/\1$1/" "$CEPH_CONF"; grep -c "rv_epoch_seconds = $1$" "$CEPH_CONF"
