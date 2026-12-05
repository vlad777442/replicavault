#!/usr/bin/env bash
# Replace the [osd] option lines of every host's local ceph.conf with profiles/<profile>.conf.
# Startup options: takes effect when the OSDs restart (rolling, unless --no-restart).
#   set-profile.sh --fsid <fsid> [--no-restart] <profile>
set -euo pipefail
. "$(dirname "$(readlink -f "$0")")/env.sh"
FSID=; RESTART=1
while [[ $# -gt 1 ]]; do case $1 in --fsid) FSID=$2; shift 2;; --no-restart) RESTART=0; shift;; *) die "usage";; esac; done
PROFILE=$1; PROF=$EVAL_DEPLOY/profiles/$PROFILE.conf; [[ -r $PROF ]] || die "no $PROF"
check_fsid "$FSID"
W=$(mktemp); trap 'rm -f $W' EXIT
sudo sed '/^\[osd\]/,$d' /etc/ceph/ceph.conf > "$W"
{ echo "[osd]"; echo "osd_objectstore = bluestore"; echo "osd_class_dir = /opt/ceph/lib/rados-classes"; grep -v '^#' "$PROF"; } >> "$W"
sed -i "1s/profile [^ ]*\$/profile $PROFILE/; 1s/profile [^ ]* /profile $PROFILE /" "$W"
for h in "${ALL_PRIMARY[@]}"; do
  if [[ $h == "$CLIENT_HOST" ]]; then sudo install -m 0644 "$W" /etc/ceph/ceph.conf
  else scp -q "$W" root@"$h":/etc/ceph/ceph.conf; on "$h" "chown root:root /etc/ceph/ceph.conf; chmod 644 /etc/ceph/ceph.conf"; fi
done
sudo sed -i "s/^profile=.*/profile=$PROFILE/" "$STATE"
(( RESTART )) && "$EVAL_DEPLOY/switch-build.sh" --fsid "$FSID" "$(state_get build)"
log "profile $PROFILE"
