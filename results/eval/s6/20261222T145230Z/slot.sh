#!/usr/bin/env bash
# deploy, runner steps and the added steps, in order; compare's verdict does not stop the final scan and fsck
set -euo pipefail
cd /build/vlad777/research/replicavault; D=$1
. scripts/eval/deploy/env.sh; . /usr/local/lib/rv-env
export PYTHONDONTWRITEBYTECODE=1
P() { sudo -E env PATH="$PATH" PYTHONPATH="${PYTHONPATH:-}" LD_LIBRARY_PATH="$LD_LIBRARY_PATH" python3 "$@"; }
slot() { P scripts/eval/s6-slot.py "$1" "$D"; }
run() { P sim/s6/run_s6.py "$1" "$D"; }
slot deploy; run preflight; run setup; slot before; run replay; slot after; run rgw; run scan
run compare || echo "compare exit $?"
slot final
echo "S6 SLOT DONE"
