# Source first in every dyn script: the dyn cluster only (notes/dyn/environment.md), never
# the evaluation's. lib.sh's rv_require_cluster then checks this fsid.
[[ $(cat /var/emulab/boot/nickname 2>/dev/null) == node0.dyn.* ]] || { echo "not the dyn node; refusing" >&2; exit 1; }
export CEPH_BUILD=/data/dyn RV_RESULTS_SUBDIR=${RV_RESULTS_SUBDIR:-dyn}
export PYTHONPATH=/data/ceph/src/pybind:/data/ceph/build/lib/cython_modules/lib.3:/data/ceph/src/python-common
RV_EXPECTED_FSID=$(cat "$(dirname "${BASH_SOURCE[0]}")/fsid"); export RV_EXPECTED_FSID
source "$(dirname "${BASH_SOURCE[0]}")/../lib.sh"
