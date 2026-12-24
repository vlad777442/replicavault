#!/bin/bash
set -uo pipefail
P=/users/vlad777/research/replicavault/ceph-patch
V=/data/verify-dyn6
[[ -e $V ]] && { echo "$V exists"; exit 1; }
cd /data
t0=$(date +%s)
git clone -q --branch v19.2.3 --depth 1 --recurse-submodules --shallow-submodules https://github.com/ceph/ceph.git verify-dyn6 || { echo clone failed; exit 1; }
cd $V
echo "clone $(( $(date +%s) - t0 )) s; HEAD $(git rev-parse HEAD)"
git checkout -q -b verify-dyn
export GIT_AUTHOR_NAME=vlad777442 GIT_AUTHOR_EMAIL=$(git -C /data/ceph log -1 --format=%ae 8fa1b44)
export GIT_COMMITTER_NAME=$GIT_AUTHOR_NAME GIT_COMMITTER_EMAIL=$GIT_AUTHOR_EMAIL
git -c user.name="$GIT_AUTHOR_NAME" -c user.email="$GIT_AUTHOR_EMAIL" am -q --committer-date-is-author-date $P/rc/*.patch $P/eval/*.patch || { echo am rc/eval failed; exit 1; }
echo "after rc+eval: $(git rev-parse HEAD) (want 8fa1b4498c1d37530408bbc7c6e2891db2189c9b)"
git -c user.name="$GIT_AUTHOR_NAME" -c user.email="$GIT_AUTHOR_EMAIL" am -q --committer-date-is-author-date $P/dyn/*.patch || { echo am dyn failed; exit 1; }
echo "after dyn: $(git rev-parse HEAD) tree $(git rev-parse HEAD^{tree}) (want 1c85a275f1e02c19bde0b2d1085e1e783e0fc003 tree da32366874123d88e0baaf0c93d07325b8d26aba)"
t0=$(date +%s)
./do_cmake.sh -DCMAKE_BUILD_TYPE=Debug -DWITH_PYTHON3=3.12 -DENABLE_GIT_VERSION=OFF -DWITH_TESTS=ON \
  -DWITH_MGR_DASHBOARD_FRONTEND=OFF -DWITH_MANPAGE=OFF -DWITH_SPDK=OFF -G Ninja > $V/cmake.log 2>&1
echo "cmake rc=$? $(( $(date +%s) - t0 )) s"
cd build; t0=$(date +%s)
nice -n 19 ionice -c3 ninja -j 12 ceph-osd ceph_test_objectstore ceph-objectstore-tool > $V/ninja.log 2>&1; echo "ninja rc=$? $(( $(date +%s) - t0 )) s"
d=$(mktemp -d /data/verify-dyn6/ut.XXXX); cd $d
env -u CEPH_CONF nice -n 19 $V/build/bin/ceph_test_objectstore --gtest_filter='*RV*' --plugin_dir $V/build/lib > $V/unit-tests.txt 2>&1; echo "units rc=$?"
tail -3 $V/unit-tests.txt
