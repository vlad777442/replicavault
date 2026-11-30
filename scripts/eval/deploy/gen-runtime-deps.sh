#!/usr/bin/env bash
# On the build host: list the Ubuntu packages the installed build needs at runtime
# (every shared library of every binary and library under /opt/ceph-<build>, plus the
# python modules of the mgr and CLI, plus tools the eval uses). Writes runtime-deps.txt.
set -euo pipefail
B=/opt/ceph-${1:?build}
OUT=$(dirname "$(readlink -f "$0")")/runtime-deps.txt
libs=$(find "$B" -type f \( -perm -u+x -o -name '*.so*' \) -print0 | xargs -0 -n 50 env LD_LIBRARY_PATH=$B/lib ldd 2>/dev/null \
       | awk '$2=="=>" && $3 ~ /^\// {print $3}' | grep -v "^$B" | sort -u || true)
pk=$(for l in $libs; do dpkg -S "$l" 2>/dev/null || dpkg -S "/usr$l" 2>/dev/null || dpkg -S "$(readlink -f "$l")" 2>/dev/null \
       || echo "UNOWNED:$l" >&2; done | cut -d: -f1 | sort -u || true)
{
  echo "# generated $(date -u +%FT%TZ) from $B"
  echo "$pk"
  # mgr / CLI / ceph-volume python deps (debian/control of v19.2.3: ceph-mgr, ceph-common, ceph-volume)
  printf '%s\n' python3-bcrypt python3-cherrypy3 python3-jwt python3-natsort python3-pecan python3-werkzeug \
    python3-yaml python3-jinja2 python3-openssl python3-packaging python3-prettytable python3-requests \
    python3-routes python3-setuptools python3-dateutil python3-cryptography python3-numpy python3-scipy \
    python3-sklearn python3-kubernetes python3-cachetools python3-pyinotify
  printf '%s\n' lvm2 gdisk parted xfsprogs fio iperf3 chrony uuid-runtime sysstat linux-tools-common \
    "linux-tools-$(uname -r)" jq rsync python3-boto3 s3cmd e2fsprogs
} | sort -u > "$OUT"
wc -l < "$OUT"
