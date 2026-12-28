#!/usr/bin/env bash
# Phase 5, on node0: v19.2.3 from GitHub, the patches, and the release builds rc-eval and dyn.
set -euo pipefail
. "$(dirname "$(readlink -f "$0")")/guard.sh"
R=/users/vlad777/research/replicavault; P=$R/ceph-patch; cd /build/src
WANT_EVAL=8fa1b4498c1d37530408bbc7c6e2891db2189c9b; WANT_DYN=3b5dd4b7aeeae778c7323dedda5c73beefa5e946
say() { echo "$(date +%T) $*"; }
if [[ ! -d ceph-rc-eval ]]; then
  say "clone"; rm -rf ceph-base
  git clone -q --branch v19.2.3 --depth 1 --recurse-submodules --shallow-submodules https://github.com/ceph/ceph.git ceph-base
  # committer identity: that of the patches' author, so that the commit ids come out the same
  export GIT_AUTHOR_NAME GIT_AUTHOR_EMAIL GIT_COMMITTER_NAME GIT_COMMITTER_EMAIL
  GIT_COMMITTER_NAME=$(git mailinfo /dev/null /dev/null < "$P/eval/$(ls "$P/eval" | grep patch | head -1)" | sed -n 's/^Author: //p')
  GIT_COMMITTER_EMAIL=$(git mailinfo /dev/null /dev/null < "$P/eval/$(ls "$P/eval" | grep patch | head -1)" | sed -n 's/^Email: //p')
  GIT_AUTHOR_NAME=$GIT_COMMITTER_NAME; GIT_AUTHOR_EMAIL=$GIT_COMMITTER_EMAIL
  cd ceph-base; git checkout -q -b rv
  git am -q --committer-date-is-author-date "$P"/rc/*.patch "$P"/eval/*.patch
  [[ $(git rev-parse HEAD) == "$WANT_EVAL" ]] || { say "FATAL rc-eval is $(git rev-parse HEAD)"; exit 1; }
  cd ..; cp -a ceph-base ceph-dyn; mv ceph-base ceph-rc-eval
  cd ceph-dyn; git am -q --committer-date-is-author-date "$P"/dyn/*.patch
  [[ $(git rev-parse HEAD) == "$WANT_DYN" ]] || { say "FATAL dyn is $(git rev-parse HEAD)"; exit 1; }
  cd ..
fi
say "rc-eval $(git -C ceph-rc-eval rev-parse HEAD), dyn $(git -C ceph-dyn rev-parse HEAD): as wanted"
if [[ ! -e /build/deps.ok ]]; then
  say "install-deps"; (cd ceph-dyn && DEBIAN_FRONTEND=noninteractive ./install-deps.sh) > /build/logs/install-deps.log 2>&1
  sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -q ccache ninja-build python3-prettytable >> /build/logs/install-deps.log 2>&1
  touch /build/deps.ok
fi
for b in rc-eval dyn; do
  [[ -r /opt/ceph-$b/BUILDINFO ]] && { say "$b already built"; continue; }
  say "build $b"; "$R/scripts/eval/build/build.sh" $b
  sed -n 1,4p /opt/ceph-$b/BUILDINFO
done
for b in rc-eval dyn; do
  d=$(mktemp -d /build/ut.XXXX); say "unit tests $b"
  (cd "$d" && LD_LIBRARY_PATH=/opt/ceph-$b/lib:/opt/ceph-$b/lib/ceph "/opt/ceph-$b/bin/ceph_test_objectstore" --gtest_filter='*RV*' \
     --plugin_dir /build/src/ceph-$b/build/lib) > /build/logs/units-$b.txt 2>&1 && rc=0 || rc=$?
  say "units $b rc=$rc: $(grep -aE '^\[  (PASSED|FAILED)' /build/logs/units-$b.txt | head -3 | tr '\n' ' ')"; rm -rf "$d"
done
say BUILDDONE
