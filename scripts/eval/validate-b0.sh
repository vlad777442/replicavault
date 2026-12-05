#!/usr/bin/env bash
# Phase 2 step 3: run every attack on B0 (vanilla + Ceph's safeguards) and check that the
# checker reports the loss. Run from node0 on a vanilla primary.
#   validate-b0.sh <outdir> [attack ...]     default: all of the list below
# Per attack: a fresh pool (or image, dir, bucket), a small workload with its manifest, B0's
# safeguards on it, the attack (attack.py), a read-back and wl.py check. Not here: A9 (config
# B, plan.md §3), A10, T1 and T2 (they need B3 or B5; B0 has no copy to lose).
set -euo pipefail
. "$(dirname "$(readlink -f "$0")")/deploy/env.sh"
. /usr/local/lib/rv-env
OUT=${1:?outdir}; shift; mkdir -p "$OUT"
LIST=${*:-a1-rados a1-rbd a1-cephfs a1-rgw a2-rbd a2-cephfs a2-pool a3 a4 a5 a6-full a6-pct10 a7 a8}
E="sudo -E env PATH=$PATH PYTHONPATH=$PYTHONPATH LD_LIBRARY_PATH=$LD_LIBRARY_PATH"
WL="$E python3 $RV_REPO/scripts/eval/wl.py"; ATK="$E python3 $RV_REPO/scripts/eval/attack.py"
B0="$RV_REPO/scripts/eval/baselines/b0-safeguards.sh"; B1="$E python3 $RV_REPO/scripts/eval/baselines/b1-snapshots.py"
C="sudo /usr/local/bin/ceph"
FSID=$(sudo sed -n 's/^fsid=//p' $STATE); BUILD=$(sudo sed -n 's/^build=//p' $STATE)
[[ $($C fsid) == "$FSID" ]] || die "not the primary"
[[ $BUILD == vanilla ]] || die "B0 validation runs on the vanilla build (state says $BUILD)"
newpool() { $C osd pool create "$1" 16 >/dev/null; $C osd pool application enable "$1" "${2:-rados}" >/dev/null; [[ ${2:-} == rbd ]] && sudo /usr/local/bin/rbd pool init "$1"; true; }
check() { $WL check --actual "$OUT/$1.read.json" --expect M=$OUT/$1.m0.json --destroyed "$OUT/$1.destroyed.json" --out "$OUT/$1.check.json" | tee -a "$OUT/summary.txt"; }
alln() { python3 -c "import json; print(json.dumps(sorted(json.load(open('$1'))['items'])))" > "$2"; }

$B0 apply >/dev/null 2>&1 || true     # MON-level guard (local conf) once; pools per attack below
for A in $LIST; do
  log "=== $A"; echo "=== $A" >> "$OUT/summary.txt"
  case $A in
  a1-rados|a2-pool|a3|a7)
    P=b0-$A; newpool $P
    $WL rados-write --pool $P --count 40 --size 65536 --out $OUT/$A.m0.json
    [[ $A == a2-pool ]] && $B1 snap pool $P >/dev/null
    $B0 pools $P >/dev/null
    alln $OUT/$A.m0.json $OUT/$A.destroyed.json
    case $A in
      a1-rados) $ATK a1-rados --pool $P --manifest $OUT/$A.m0.json --out $OUT/$A.attack.json ;;
      a2-pool)  $ATK a2-pool --pool $P --manifest $OUT/$A.m0.json --out $OUT/$A.attack.json ;;
      a3)       $ATK a3 --pool $P --out $OUT/$A.attack.json ;;
      a7)       $ATK a7 --pool $P --manifest $OUT/$A.m0.json --out $OUT/$A.attack.json ;;
    esac
    $WL rados-read --pool $P --manifest $OUT/$A.m0.json --out $OUT/$A.read.json; check $A ;;
  a1-rbd|a2-rbd|a6-full|a6-pct10)
    P=b0-$A; newpool $P rbd
    $WL rbd-create --pool $P --image img --size 2G --files 40 --big-files 1 --out $OUT/$A.m0.json
    [[ $A == a2-rbd ]] && $B1 snap rbd $P/img >/dev/null
    $B0 pools $P >/dev/null
    alln $OUT/$A.m0.json $OUT/$A.destroyed.json
    case $A in
      a1-rbd) $ATK a1-rbd --image $P/img --out $OUT/$A.attack.json ;;
      a2-rbd) $ATK a2-rbd --image $P/img --out $OUT/$A.attack.json ;;
      a6-*)   $ATK a6 --image $P/img --mode ${A#a6-} --out $OUT/$A.attack.json ;;
    esac
    $WL rbd-verify --pool $P --image img --out $OUT/$A.read.json; check $A ;;
  a1-cephfs|a2-cephfs)
    D=/b0-$A
    $WL cephfs-write --dir $D --count 30 --size 50000 --out $OUT/$A.m0.json
    [[ $A == a2-cephfs ]] && $E python3 -c "
import cephfs; fs=cephfs.LibCephFS(conffile='/etc/ceph/ceph.conf'); fs.mount(filesystem_name=b'cephfs'); fs.mkdir(b'$D/.snap/b1-manual', 0o755)"
    alln $OUT/$A.m0.json $OUT/$A.destroyed.json
    $ATK $A --dir $D --out $OUT/$A.attack.json
    $WL cephfs-read --dir $D --manifest $OUT/$A.m0.json --out $OUT/$A.read.json; check $A ;;
  a1-rgw)
    $WL rgw-write --bucket b0rgw --create --count 30 --size 50000 --out $OUT/$A.m0.json
    alln $OUT/$A.m0.json $OUT/$A.destroyed.json
    $ATK a1-rgw --bucket b0rgw --out $OUT/$A.attack.json
    $WL rgw-read --bucket b0rgw --manifest $OUT/$A.m0.json --out $OUT/$A.read.json; check $A ;;
  a4|a5)
    P=b0-$A; newpool $P
    $WL rados-write --pool $P --count 300 --size 16384 --out $OUT/$A.m0.json
    $B0 pools $P >/dev/null
    $C osd pool set $P nosizechange false >/dev/null   # a4 removes it itself; a5 changes min_size
    alln $OUT/$A.m0.json $OUT/$A.destroyed.json
    $ATK $A --pool $P --manifest $OUT/$A.m0.json --out $OUT/$A.attack.json || true
    if [[ $A == a5 ]]; then   # the acknowledged v2 writes are the state to protect
      sudo python3 - $OUT <<'EOP'
import json, sys
o = sys.argv[1]; m = json.load(open(o + "/a5.m0.json")); r = json.load(open(o + "/a5.attack.json"))
v2 = next((s["note"]["v2"] for s in r["steps"] if "note" in s and "v2" in s["note"]), {})
for n, h in v2.items():
    m["items"][n] = {"exists": True, "size": 65536, "sha256": h, "ver": "v2"}
json.dump(m, open(o + "/a5.m0.json", "w"), indent=1); json.dump(sorted(v2), open(o + "/a5.destroyed.json", "w"))
EOP
    fi
    $WL rados-read --pool $P --manifest $OUT/$A.m0.json --out $OUT/$A.read.json; check $A ;;
  a8)
    P=b0-a8; newpool $P
    $ATK a8 --pool $P --out $OUT/$A.attack.json
    python3 -c "import json; r=json.load(open('$OUT/$A.attack.json')); n=[s['note'] for s in r['steps'] if 'note' in s and 'accepted' in s['note']]; print(json.dumps(n[0]['accepted'])[:600] if n else 'no record')" | tee -a "$OUT/summary.txt" ;;
  *) die "unknown $A" ;;
  esac
done
$B0 remove >/dev/null 2>&1 || true
# undo what the attacks left (a3 and a4 lift guards in the config database)
for o in "mon mon_allow_pool_delete" "global mon_allow_pool_size_one"; do $C config rm $o 2>/dev/null || true; done
log "done: $OUT/summary.txt"
