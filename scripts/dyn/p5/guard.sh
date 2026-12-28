# Sourced first by every Phase 5 script: only the Phase 5 experiment, never the evaluation's.
_nick=$(cat /var/emulab/boot/nickname 2>/dev/null || true)
[[ $_nick == node[0-5].vlad777-332410.scidm-PG0 ]] || { echo "not experiment vlad777-332410 ($_nick); refusing" >&2; exit 1; }
