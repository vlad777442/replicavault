#!/usr/bin/env bash
# k02 — how often snapshots force the copy path (PG-destruction phase, check C2).
# RBD workload in pool rvrbd (size 3, 32 PGs). Per run:
#   1. create an image of IMG_MIB MiB and write it full (sequential 4 MiB writes);
#   2. variant "snaps": NSNAPS times: snapshot, then overwrite OVERWRITE_PCT % of the
#      image in random 64 KiB writes, then wait SNAP_INTERVAL_S;
#      variant "control": the same overwrites, no snapshots;
#   3. purge all snapshots and wait until snap trimming completes (no PG in a
#      snaptrim state and every PG's snaptrimq_len 0, three polls in a row);
#   4. read every rbd_data object of the image (client sha256), then `rbd rm`.
# Report (vault builds): from the disk scan of every stopped OSD (vault-scan.py), the
# entries of this image's objects by mode (rename/copy) and by path. Plus invariants
# 1-4 (run_end): every data object deleted by `rbd rm` has an intact vault entry
# matching the sha256 read in step 4.
#   k02-rbd-snapshots.sh [--runs N] [--variant snaps|control|both]   (default both)
source "$(dirname "$0")/common.sh"
RUNS=1
RV_RESULTS_SUBDIR=${RV_RESULTS_SUBDIR:-pgd}
VARIANT=both
args=()
while [[ $# -gt 0 ]]; do
  case $1 in
    --variant) VARIANT=$2; shift 2 ;;
    *) args+=("$1"); shift ;;
  esac
done
scenario_init k02-rbd-snapshots "${args[@]}"
RBD_POOL=rvrbd
IMG_MIB=${K02_IMG_MIB:-1024}
NSNAPS=${K02_NSNAPS:-4}
SNAP_INTERVAL_S=${K02_SNAP_INTERVAL_S:-120}
OVERWRITE_PCT=${K02_OVERWRITE_PCT:-25}
POOL=$RBD_POOL
EXTRA_POOLS=()
rbd() { "$CEPH_BUILD/bin/rbd" -c "$CEPH_CONF" "$@" 2>/dev/null; }

if ! ceph osd pool ls | grep -qx "$RBD_POOL"; then
  ceph osd pool create "$RBD_POOL" 32 32 replicated --autoscale-mode=off >/dev/null
  ceph osd pool set "$RBD_POOL" size 3 >/dev/null
  ceph osd pool set "$RBD_POOL" min_size 2 >/dev/null
  ceph osd pool application enable "$RBD_POOL" rbd >/dev/null
  rbd pool init "$RBD_POOL"
  wait_clean 300
fi
POOL_ID=$(ceph osd pool ls detail -f json | python3 -c "import json,sys; print([p['pool_id'] for p in json.load(sys.stdin) if p['pool_name']=='$RBD_POOL'][0])")

wait_snaptrim_done() {
  local streak=0 start=$SECONDS
  while (( SECONDS - start < 3600 )); do
    if ceph pg ls-by-pool "$RBD_POOL" -f json | python3 -c '
import json,sys
pgs=json.load(sys.stdin)["pg_stats"]
busy=[p for p in pgs if "snaptrim" in p["state"] or p.get("snaptrimq_len",0)>0]
sys.exit(1 if busy else 0)'; then
      (( ++streak >= 3 )) && { log "snap trimming done after $((SECONDS - start)) s"; return 0; }
    else
      streak=0
    fi
    sleep 5
  done
  return 1
}

variants=()
case $VARIANT in
  both) variants=(snaps control) ;;
  snaps|control) variants=("$VARIANT") ;;
  *) die "--variant snaps|control|both" ;;
esac

run=0
for v in "${variants[@]}"; do
  for rep in $(seq 1 "$RUNS"); do
    run=$((run + 1))
    run_begin "$run" "{\"variant\": \"$v\", \"img_mib\": $IMG_MIB, \"nsnaps\": $([[ $v == snaps ]] && echo "$NSNAPS" || echo 0), \"overwrite_pct\": $OVERWRITE_PCT, \"snap_interval_s\": $SNAP_INTERVAL_S}"
    img=k02-$TS-r$run
    rbd create "$RBD_POOL/$img" --size "${IMG_MIB}M" || die "rbd create failed"
    prefix=$(rbd info "$RBD_POOL/$img" --format json | python3 -c 'import json,sys; print(json.load(sys.stdin)["block_name_prefix"])')
    t=$SECONDS
    rbd bench --io-type write --io-pattern seq --io-size 4M --io-threads 4 --io-total "${IMG_MIB}M" "$RBD_POOL/$img" >/dev/null \
      || die "full write failed"
    note full_write "{\"seconds\": $((SECONDS - t)), \"prefix\": \"$prefix\"}"
    ow_bytes=$((IMG_MIB * OVERWRITE_PCT / 100))M
    for i in $(seq 1 "$NSNAPS"); do
      [[ $v == snaps ]] && { rbd snap create "$RBD_POOL/$img@s$i" || die "snap create failed"; }
      rbd bench --io-type write --io-pattern rand --io-size 64K --io-threads 4 --io-total "$ow_bytes" "$RBD_POOL/$img" >/dev/null \
        || die "overwrite failed"
      (( i < NSNAPS )) && sleep "$SNAP_INTERVAL_S"
    done
    if [[ $v == snaps ]]; then
      t=$SECONDS
      rbd snap purge "$RBD_POOL/$img" || die "snap purge failed"
      wait_snaptrim_done || die "snap trimming did not finish"
      note snaptrim "{\"seconds\": $((SECONDS - t))}"
    fi
    # client-side record of every data object's bytes just before the image goes
    mapfile -t objs < <(rados -p "$RBD_POOL" ls | grep "^$prefix\." | sort)
    for o in "${objs[@]}"; do
      s=$(get_sha "$RBD_POOL" "$o")
      _state put "$RBD_POOL" "" "" "$o" 1 "$s"
    done
    t=$SECONDS
    if rbd rm "$RBD_POOL/$img" >/dev/null; then rc=0; else rc=1; fi
    note rbd_rm "{\"rc\": $rc, \"seconds\": $((SECONDS - t)), \"data_objects\": ${#objs[@]}}"
    for o in "${objs[@]}"; do record_del_result "$o" "$rc"; done

    k02='{"pass": null, "skipped": "vanilla"}'
    if vault_mode; then
      wait_clean 600 || true
      scan=$WORK/k02scan-$run.jsonl; : > "$scan"
      ceph osd set noout >/dev/null
      for n in $(osd_ids); do
        kill_osd "$n" TERM >/dev/null 2>&1
        python3 "$SCEN_DIR/../vault-scan.py" "$CEPH_BUILD/bin/ceph-objectstore-tool" "$CEPH_BUILD/dev/osd$n" "$n" "$WORK/mnt$n" >> "$scan"
        restart_osd "$n" >/dev/null 2>&1
      done
      ceph osd unset noout >/dev/null
      k02=$(python3 - "$scan" "$POOL_ID" "$prefix" "${#objs[@]}" <<'EOF'
import collections, json, sys
scan, pool, prefix, nobj = sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4])
modes = collections.Counter(); paths = collections.Counter(); per_obj = collections.defaultdict(set)
not_intact = 0
for l in open(scan):
    e = json.loads(l); rv = e.get("rv", {})
    if rv.get("rv.pool") != pool or not rv.get("rv.oid", "").startswith(prefix + "."):
        continue
    modes[rv.get("rv.mode")] += 1
    paths[rv.get("rv.path")] += 1
    per_obj[rv["rv.oid"]].add(rv.get("rv.mode"))
    not_intact += not e.get("intact")
n = sum(modes.values())
print(json.dumps({"pass": not_intact == 0 and len(per_obj) == nobj,
                  "entries": n, "modes": dict(modes), "paths": dict(paths),
                  "copy_share": round(modes["copy"] / n, 4) if n else None,
                  "objects": nobj, "objects_with_entries": len(per_obj),
                  "objects_any_copy": sum("copy" in m for m in per_obj.values()),
                  "not_intact": not_intact}))
EOF
)
    fi
    run_end "{\"k02\": $k02}"
    python3 - "$RUNS_FILE" <<'EOF'
import json, sys
path = sys.argv[1]
runs = [json.loads(l) for l in open(path)]
r = runs[-1]
r["pass"] = r["pass"] and r["k02"].get("pass") in (True, None)
open(path, "w").write("".join(json.dumps(x) + "\n" for x in runs))
k = r["k02"]
print("k02 run %d (%s): %s  entries=%s modes=%s copy_share=%s" % (r["run"], r["params"]["variant"],
      "PASS" if r["pass"] else "FAIL", k.get("entries"), k.get("modes"), k.get("copy_share")), file=sys.stderr)
EOF
  done
done
scenario_finish
