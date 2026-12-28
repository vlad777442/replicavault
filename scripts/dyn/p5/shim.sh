#!/usr/bin/env bash
# Phase 5, node0, once: /data/dyn as d0102.py expects it, pointing at the installed build; images
# and scratch on the build disk. owsparse is built from this repository.
set -euo pipefail
. "$(dirname "$(readlink -f "$0")")/guard.sh"
R=$(cd "$(dirname "$(readlink -f "$0")")/../../.." && pwd)
mkdir -p /build/data; [[ -e /data ]] || sudo ln -s /build/data /data
mkdir -p /data/dyn/owtools; ln -sfn /opt/ceph/bin /data/dyn/bin; ln -sfn /opt/ceph/lib /data/dyn/lib
g++ -O2 -std=c++17 -I/build/src/ceph-dyn/src/include -I/build/src/ceph-dyn/src "$R/scripts/owsparse.cc" -L/opt/ceph-dyn/lib -lrados -o /data/dyn/owtools/owsparse
ls -la /data/dyn /data/dyn/owtools
