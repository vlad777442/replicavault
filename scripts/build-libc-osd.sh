#!/usr/bin/env bash
# ceph-osd with the libc allocator, for r03 only (Vlad, 2026-11-21): libfaketime 0.9.10
# (Ubuntu 0.9.10-2.1) segfaults every tcmalloc-linked process before main, so the OSD
# under libfaketime must not link tcmalloc. Same source commit as the build under test,
# same cmake options as /data/ceph/build (every WITH_*, ENABLE_*, CMAKE_BUILD_TYPE and
# RV_* cache entry copied), ALLOCATOR=libc instead of the default (tcmalloc).
#
#   scripts/build-libc-osd.sh rc   # /data/ceph at HEAD (replicavault-rc) -> /data/ceph/build-libc
#   scripts/build-libc-osd.sh ow   # worktree /data/ceph-ow-wt at replicavault-ow (7eb31e3) -> its build-libc
#
# Installs the binary as $CEPH_BUILD/bin/ceph-osd.<rc|ow>-libc with a .commit file. Run as vlad777.
set -euo pipefail
source "$(dirname "$0")/lib.sh"
which=${1:-}
case $which in
  rc) src=/data/ceph ;;
  ow) src=/data/ceph-ow-wt
      [[ -d $src ]] || git -C /data/ceph worktree add --detach "$src" 7eb31e3
      [[ $(git -C "$src" rev-parse HEAD) == 7eb31e3* ]] || die "$src is not at 7eb31e3" ;;
  *) die "usage: $0 rc|ow" ;;
esac
commit=$(git -C "$src" rev-parse HEAD)
[[ -z $(git -C "$src" status --porcelain --untracked-files=no) ]] || die "$src has uncommitted changes"
bd=$src/build-libc
mkdir -p "$bd"
mapfile -t opts < <(grep -E '^(WITH_[A-Z0-9_]+|ENABLE_[A-Z0-9_]+|CMAKE_BUILD_TYPE|RV_[A-Z_]+):' /data/ceph/build/CMakeCache.txt \
  | sed -E 's/^([^:]+):[A-Z]+=(.*)$/-D\1=\2/')
log "configure $bd ($commit), ${#opts[@]} options from /data/ceph/build, ALLOCATOR=libc"
(cd "$bd" && cmake -G Ninja "${opts[@]}" -DALLOCATOR=libc .. > cmake.log 2>&1) || die "cmake failed ($bd/cmake.log)"
grep -q '^ALLOCATOR:STRING=libc' "$bd/CMakeCache.txt" || die "ALLOCATOR is not libc"
log "build ceph-osd"
(cd "$bd" && nice ninja -j 28 ceph-osd > ninja.log 2>&1) || die "build failed ($bd/ninja.log)"
! ldd "$bd/bin/ceph-osd" | grep -q tcmalloc || die "ceph-osd still links tcmalloc"
cp "$bd/bin/ceph-osd" "$CEPH_BUILD/bin/ceph-osd.$which-libc.new"
mv "$CEPH_BUILD/bin/ceph-osd.$which-libc.new" "$CEPH_BUILD/bin/ceph-osd.$which-libc"
echo "$commit" > "$CEPH_BUILD/bin/ceph-osd.$which-libc.commit"
log "installed bin/ceph-osd.$which-libc ($commit, $(sha256sum "$CEPH_BUILD/bin/ceph-osd.$which-libc" | cut -c1-16))"
