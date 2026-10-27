#!/usr/bin/env bash
# g01 — pool deletion (PGD_CRITERIA.md: pool deletion, retired collections stay put,
# restore). Vanilla first (checks: nothing of the pool is left), then pgd.
#
# Per run:
#  1. create pool g01-<ts>-r<run> (32 PGs, size 3); write G01_COUNT objects with
#     gpool.py (4 KiB-16 MiB, xattrs, omap, headers, a namespace, locator keys),
#     recording client-side digests of data, xattrs and omap;
#  2. record the holders (acting set of every PG, pool clean), then delete the pool
#     and time it until every OSD has dropped the pool's PGs;
#  3. restart every OSD once; then: the mgr lists no PG of the pool, every OSD's
#     num_pgs is what it was without the pool, and health has no check beyond the
#     ones present at scenario start;
#  4. stop each OSD in turn and scan its collections of the pool (vault-scan.py
#     --retired-only): pgd — every object on every holder of its PG, digests equal
#     to the client's, in a retired collection whose marker names the pool;
#     vanilla — no collection of the pool on any OSD;
#  5. pgd: restore at least G01_RESTORE objects from one holder's retired
#     collections into a new pool (vault-inspect.sh restore-retired) and compare
#     each with the client-side digests;
#  6. run_end (clean, deep scrub of rvtest, fsck of every OSD).
source "$(dirname "$0")/common.sh"
source "$(dirname "$0")/gcommon.sh"
RUNS=3
RV_RESULTS_SUBDIR=${RV_RESULTS_SUBDIR:-pgd}
scenario_init g01-pool-delete "$@"
CHECK=$(g_check_mode)
COUNT=${G01_COUNT:-3000}
RESTORE_MIN=${G01_RESTORE:-200}
BASE_HEALTH=$(g_health_codes)
log "baseline health checks: $BASE_HEALTH"

for run in $(seq 1 "$RUNS"); do
  run_begin "$run" "{\"objects\": $COUNT, \"pgs\": $G_PGS, \"check\": \"$CHECK\"}"
  P=g01-$TS-r$run
  g_create_pool "$P"
  PID=$(pool_id_of "$P")
  t0=$SECONDS
  python3 "$GPOOL" write --pool "$P" --prefix "$P" --count "$COUNT" --seed "$run" --out "$WORK/client-$run.jsonl" \
    || die "write failed"
  note write "{\"seconds\": $((SECONDS - t0)), \"pool_id\": $PID, \"pool\": \"$P\"}"
  wait_clean 600 || die "not clean after write"
  g_snapshot_holders "$P" "$WORK/holders-$run.json"
  PGIDS=$(python3 -c 'import json,sys; print(",".join(json.load(open(sys.argv[1]))))' "$WORK/holders-$run.json")

  del=$(g_delete_pool "$P" "$WORK/holders-$run.json")
  note delete "$del"
  note retired_lines "$(g_retired_lines "$PID")"

  # 3. every OSD restarts once; nothing of the pool comes back
  g_restart_all
  exp=$(python3 -c 'import json,sys; print(json.dumps(json.loads(sys.argv[1])["expected_num_pgs"]))' "$del")
  g_wait_pgs "$exp" 120 && pgs_ok=true || pgs_ok=false
  listed=$(g_pool_pgs_listed "$PID")
  health=$(g_health_codes)
  stay=$(python3 -c 'import json,sys
base, now = set(json.loads(sys.argv[1])), json.loads(sys.argv[2])
new = sorted(set(now) - base)
print(json.dumps({"pass": sys.argv[3] == "true" and sys.argv[4] == "0" and not new,
                  "num_pgs_as_without_pool": sys.argv[3] == "true", "pool_pgs_listed": int(sys.argv[4]),
                  "health_checks": now, "new_health_checks": new}))' "$BASE_HEALTH" "$health" "$pgs_ok" "$listed")
  note stay_put "$stay"

  # 4. disk scan of every OSD
  g_scan_all "$PGIDS" "$WORK/scan-$run.jsonl"
  chk=$(python3 "$GPOOL" check --client "$WORK/client-$run.jsonl" --scan "$WORK/scan-$run.jsonl" \
          --holders "$WORK/holders-$run.json" --pool-id "$PID" --pool-name "$P" --mode "$CHECK") || true
  [[ -n $chk ]] || chk='{"pass": false, "error": "check produced no output"}'

  # 5. restore a sample from one holder
  rst='{"pass": null, "skipped": "vanilla"}'
  if [[ $CHECK == retire ]]; then
    read -r ro rpgs < <(python3 - "$WORK/holders-$run.json" "$WORK/client-$run.jsonl" "$RESTORE_MIN" <<'EOF'
import collections, json, sys
h = json.load(open(sys.argv[1])); need = int(sys.argv[3])
per_pg = collections.Counter(json.loads(l)["pgid"] for l in open(sys.argv[2]))
osd = collections.Counter(o for a in h.values() for o in a).most_common(1)[0][0]
pgs, n = [], 0
for pg in sorted((p for p, a in h.items() if osd in a), key=lambda p: -per_pg[p]):
    if n >= need:
        break
    pgs.append(pg); n += per_pg[pg]
print(osd, ",".join(pgs))
EOF
)
    R=g01r-$TS-r$run
    g_create_pool "$R" 8
    "$INSPECT" restore-retired "$ro" "$rpgs" "$R" > "$WORK/restore-$run.jsonl" 2>"$WORK/restore-$run.err" || true
    rst=$(python3 - "$WORK/restore-$run.jsonl" "$WORK/client-$run.jsonl" "$RESTORE_MIN" "$ro" "$rpgs" <<'EOF'
import json, sys
rs = [json.loads(l) for l in open(sys.argv[1]) if l.strip()]
cl = {(c["ns"], c["key"], c["name"]): c for c in map(json.loads, open(sys.argv[2])) if c["snap"] == "head"}
bad = []
for r in rs:
    c = cl.get((r["nspace"], r["key"], r["name"]))
    if not (c and r["matches_disk"] and r["data_sha256"] == c["data_sha256"]
            and r["xattrs_sha256"] == c["xattrs_sha256"] and r["omap_sha256"] == c["omap_sha256"]):
        bad.append(r["name"])
print(json.dumps({"pass": len(rs) >= int(sys.argv[3]) and not bad, "from_osd": int(sys.argv[4]),
                  "pgids": sys.argv[5].split(","), "restored": len(rs), "mismatch": bad[:50],
                  "with_xattrs": sum(1 for r in rs if cl.get((r["nspace"], r["key"], r["name"]), {}).get("xattrs_sha256") != "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"),
                  "in_namespace": sum(1 for r in rs if r["nspace"]), "with_locator": sum(1 for r in rs if r["key"])}))
EOF
) || rst='{"pass": false, "error": "restore check failed"}'
    ceph osd pool rm "$R" "$R" --yes-i-really-really-mean-it >/dev/null || true
  fi

  run_end "{\"g01\": {\"check\": $chk, \"stay_put\": $stay, \"restore\": $rst}}"
  python3 - "$RUNS_FILE" <<'EOF'
import json, sys
path = sys.argv[1]
runs = [json.loads(l) for l in open(path)]
r = runs[-1]; g = r["g01"]
r["pass"] = r["pass"] and g["check"]["pass"] and g["stay_put"]["pass"] and g["restore"]["pass"] in (True, None)
open(path, "w").write("".join(json.dumps(x) + "\n" for x in runs))
c = g["check"]
print("g01 run %d: %s  check=%s (versions %s, holder_pgs %s, retired %s, unretired %s, missing %s, mismatch %s) stay_put=%s restore=%s delete=%ss" % (
  r["run"], "PASS" if r["pass"] else "FAIL", c["pass"], c.get("versions"), c.get("holder_pgs"),
  c.get("retired_collections"), c.get("unretired_collections"), c.get("n_missing"), c.get("n_mismatch"),
  g["stay_put"]["pass"], g["restore"].get("pass"), r["notes"]["delete"]["seconds"]), file=sys.stderr)
EOF
  [[ $(tail -1 "$RUNS_FILE" | python3 -c 'import json,sys; print(json.load(sys.stdin)["g01"]["check"]["pass"])') == True ]] \
    || { log "g01: an object lacks an intact entry in run $run: STOP"; break; }
done
scenario_finish
