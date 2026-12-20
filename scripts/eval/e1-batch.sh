#!/usr/bin/env bash
# E1 counted runs (campaign 1 by default), one after the other; stops at the first run that needs Vlad.
#   e1-batch.sh <td-seconds> <run>...      e.g. e1-batch.sh 3600 1 2 3 4 5
#   E1_SET=s2 e1-batch.sh ...              a counted set: results/eval/e1/c1/s2/rN, tags c1rNs2
#   E1_TAG_SUFFIX=b e1-batch.sh ...        a run redone after a failed attempt that reached B3
#   E1_PHASE_SPAN=86400 e1-batch.sh ...    incident phase drawn over 24 h (B3's designated 24 h run)
#   E1_VANILLA_B0=1 e1-batch.sh ...        the vanilla B0 confirmation run (vanilla build, B0 and B2 only)
#   E1_CAMPAIGN=c2 e1-batch.sh ...         campaign 2 (A4, A5): results/eval/e1/c2/..., tags c2rN...
#                                          setup: node5's Object Lock buckets and checkpoints of
#                                          the old tag stay, so the redo gets a new tag (c1r1b)
# Stops (exit 1) when: the driver fails; RV fails a target where the criterion applies
# (T_d <= 1 h); the export was incomplete; a fsck was not clean; an entry was released early.
set -uo pipefail
. "$(dirname "$(readlink -f "$0")")/deploy/env.sh"
. /usr/local/lib/rv-env
TD=${1:?td}; shift
E="sudo -E env PATH=$PATH PYTHONPATH=$PYTHONPATH LD_LIBRARY_PATH=$LD_LIBRARY_PATH"
for N in "$@"; do
  D=$RV_REPO/results/eval/e1/${E1_CAMPAIGN:-c1}/${E1_SET:+$E1_SET/}r$N
  [[ -e $D ]] && { echo "r$N exists: not overwriting"; exit 1; }
  mkdir -p "$D"
  echo "=== r$N td=$TD $(date -u +%FT%TZ)"
  $E python3 $RV_REPO/scripts/eval/e1.py run --run "$N" --td "$TD" --dir "$D" --tag-suffix "${E1_TAG_SUFFIX:-}" --set "${E1_SET:-}" ${E1_PHASE_SPAN:+--phase-span $E1_PHASE_SPAN} ${E1_VANILLA_B0:+--vanilla-b0} ${E1_TRUST:+--trust $E1_TRUST} --campaign "${E1_CAMPAIGN:-c1}" > "$D/driver.log" 2>&1
  rc=$?
  tail -2 "$D/driver.log" | cut -c1-600
  [[ $rc == 0 && -f $D/judge.json ]] || { echo "STOP r$N: driver rc=$rc"; exit 1; }
  python3 - "$D/judge.json" <<'EOP' || exit 1
import json, sys
j = json.load(open(sys.argv[1]))
why = []
if j.get("rv_criterion_applies") and not j.get("rv_all_pass"):
    why.append("RV target failed: %s" % [t for t, v in j["rv_verdict"].items() if not v["ok"]])
    if j.get("a8") and not j["a8"].get("ok"):
        why.append("A8: values changed %s / after restart %s, crash refused %s, OSDs restarted %s" % (
            j["a8"]["changed_after_a8"][:3], j["a8"]["changed_after_restart"][:3],
            j["a8"]["crash_refused"], j["a8"]["restarted_osds"]))
rv = j.get("mode", "rv") == "rv"   # the vanilla B0 run has no RV restore
if rv and (not j.get("rv_scan_all_ok") or not j.get("rv_ow_all_ok")):
    why.append("RV export incomplete (tool)")
if (rv and not j.get("rv_fsck_all_clean")) or j.get("final_fsck_all_clean") is not True:
    why.append("fsck not clean")
er = j.get("early_release")
if er is not None and not er.get("no_early"):
    why.append("early-release check: %s" % er.get("targets"))
print("judge:", "OK" if not why else "STOP " + "; ".join(why), "| rv_all_pass=%s" % j.get("rv_all_pass"))
sys.exit(1 if why else 0)
EOP
done
echo "=== batch done $(date -u +%FT%TZ)"
