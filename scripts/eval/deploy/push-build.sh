#!/usr/bin/env bash
# Copy /opt/ceph-<build> from node0 to the other nodes (rsync, checksummed), and check that
# every node's BUILDINFO hashes match node0's.   push-build.sh <build> [hosts...]
set -euo pipefail
. "$(dirname "$(readlink -f "$0")")/env.sh"
B=${1:?build}; shift; hosts=("$@"); [[ ${#hosts[@]} -gt 0 ]] || hosts=(node1 node2 node3 node4 node5)
[[ -r /opt/ceph-$B/BUILDINFO ]] || die "no /opt/ceph-$B/BUILDINFO"
want=$(cd /opt/ceph-$B && find bin sbin -type f -perm -u+x | sort | xargs sha256sum | sha256sum)
for h in "${hosts[@]}"; do
  rsync -a --delete --checksum /opt/ceph-$B/ root@"$h":/opt/ceph-$B/ &
done; wait
for h in "${hosts[@]}"; do
  got=$(on "$h" "cd /opt/ceph-$B && find bin sbin -type f -perm -u+x | sort | xargs sha256sum | sha256sum")
  [[ $got == "$want" ]] || die "$h: binaries differ from node0"
  log "$h: /opt/ceph-$B ok"
done
