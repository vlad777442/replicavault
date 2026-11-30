#!/usr/bin/env bash
# Release build of one Ceph tree for the eval phase (CLAUDE.md ground rule 5).
# Usage: build.sh <name> [<src dir>]   e.g. build.sh vanilla, build.sh rc
#   <src dir> defaults to /build/src/ceph-<name>; build dir <src>/build;
#   installs into /opt/ceph-<name> (rsynced to the other nodes by deploy/push-build.sh).
# Writes /build/logs/build-<name>-<ts>.log and /opt/ceph-<name>/BUILDINFO.
set -euo pipefail
name=$1
src=${2:-/build/src/ceph-$name}
prefix=/opt/ceph-$name
ts=$(date -u +%Y%m%dT%H%M%SZ)
log=/build/logs/build-$name-$ts.log
jobs=${JOBS:-30}
export CCACHE_DIR=/build/ccache CCACHE_BASEDIR=/build/src CCACHE_NOHASHDIR=1 CCACHE_MAXSIZE=120G
cd "$src"
commit=$(git rev-parse HEAD); tree=$(git rev-parse 'HEAD^{tree}')
[ -z "$(git status --porcelain --untracked-files=no)" ] || { echo "tracked files modified" >&2; exit 1; }
{
  echo "== $name $commit tree $tree start $(date -u +%FT%TZ) on $(hostname)"
  t0=$(date +%s)
  [ -d build ] || BUILD_DIR=build ./do_cmake.sh -G Ninja \
      -DCMAKE_BUILD_TYPE=RelWithDebInfo -DWITH_RADOSGW=ON -DWITH_TESTS=ON \
      -DWITH_PYTHON3=3.12 -DWITH_MGR_DASHBOARD_FRONTEND=OFF -DWITH_MANPAGE=OFF \
      -DWITH_SPDK=OFF -DWITH_CCACHE=ON \
      -DCMAKE_INSTALL_PREFIX=$prefix -DCMAKE_INSTALL_SYSCONFDIR=/etc \
      -DCMAKE_INSTALL_LOCALSTATEDIR=/var
  cd build
  t1=$(date +%s)
  ninja -j "$jobs"
  t2=$(date +%s)
  sudo rm -rf "$prefix"; sudo mkdir -p "$prefix"; sudo chown "$USER": "$prefix"
  # staged install: sysconfdir stays /etc (binaries read /etc/ceph/ceph.conf), but nothing is
  # written to node0's /etc; python modules install with --root (no .pth check)
  stage=/build/stage/$name; rm -rf "$stage"
  DESTDIR=$stage ninja install >/dev/null
  cp -a "$stage$prefix/." "$prefix/"
  echo "== staged outside the prefix (not deployed): $(cd "$stage" && find . -mindepth 1 -maxdepth 2 ! -path "./opt*" | tr '\n' ' ')"
  # test and tool binaries the eval needs that `install` leaves out
  for b in ceph_test_objectstore; do cp -a bin/$b "$prefix/bin/"; done
  t3=$(date +%s)
  echo "== cmake $((t1-t0)) s, ninja $((t2-t1)) s, install $((t3-t2)) s"
} > "$log" 2>&1
{
  echo "name=$name"; echo "commit=$commit"; echo "tree=$tree"
  echo "built=$ts host=$(hostname) type=RelWithDebInfo radosgw=ON tests=ON"
  echo "log=$log"
  echo "# sha256 of every installed binary"
  (cd "$prefix" && find bin sbin -type f -perm -u+x 2>/dev/null | sort | xargs sha256sum)
} > "$prefix/BUILDINFO"
tail -1 "$log"
