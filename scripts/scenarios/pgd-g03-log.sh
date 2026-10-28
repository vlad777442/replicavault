#!/usr/bin/env bash
# Extra g03 batch on pgd with log-triggered kills (G03_TRIGGER=log): the 12-run
# time-triggered batch (results/pgd/g03-kill-mid-delete-20261027T211008.json)
# landed mid-deletion in 4 runs, short of the gate's 5. Waits for the main
# pgd-phase3.sh runner to finish first.
set -uo pipefail
D=$(cd "$(dirname "$0")" && pwd)
cd "$D/../.."
until grep -qE "^=== (done|FAILED)" /data/pgd-logs/phase3-pgd.log; do sleep 60; done
grep -q "^=== FAILED" /data/pgd-logs/phase3-pgd.log && { echo "=== main runner failed; not starting"; exit 1; }
scripts/use-build.sh pgd || exit 1
echo "=== $D/g03-kill-mid-delete.sh --runs 10 [trigger=log] ($(date +%T))"
G03_TRIGGER=log "$D/g03-kill-mid-delete.sh" --runs 10 || { echo "=== FAILED"; exit 1; }
echo "=== done ($(date +%T))"
