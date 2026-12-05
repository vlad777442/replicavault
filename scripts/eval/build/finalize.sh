#!/usr/bin/env bash
# Strip debug info from an installed build (code and symbol table unchanged; the unstripped
# binaries stay in the build dir) and write its BUILDINFO.   finalize.sh <name> <src> <built-ts> <log>
set -euo pipefail
name=$1; src=$2; ts=$3; log=$4; prefix=/opt/ceph-$name
find "$prefix" -type f \( -perm -u+x -o -name '*.so*' -o -name '*.a' \) -print0 \
  | xargs -0 -P 16 -n 8 sh -c 'for f; do if head -c4 "$f" | grep -q ELF; then strip --strip-debug "$f"; fi; done' _
{
  echo "name=$name"; echo "commit=$(git -C "$src" rev-parse HEAD)"; echo "tree=$(git -C "$src" rev-parse 'HEAD^{tree}')"
  echo "built=$ts host=$(hostname) type=RelWithDebInfo radosgw=ON tests=ON debuginfo=stripped (kept in $src/build)"
  echo "log=$log"
  echo "# sha256 of every installed binary"
  (cd "$prefix" && find bin sbin -type f -perm -u+x 2>/dev/null | sort | xargs sha256sum)
} > "$prefix/BUILDINFO"
