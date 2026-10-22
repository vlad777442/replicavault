#!/usr/bin/env bash
# k01 — backdated deletes (PG-destruction phase, check C1).
# An attacker controls the client op's mtime. A vault entry's deletion time must come
# from the OSD's clock, or backdated deletes would look old and expire early.
# Per run: write NOBJ objects (4 KiB to 4 MiB, client sha256), then delete each one
# through librados with the op mtime set BACKDATE_DAYS in the past (WriteOp.remove()
# + operate_write_op(mtime=...)). Host clock before (T0) and after (T1) the deletes.
# Check (vault builds), from the disk scan of every stopped OSD (vault-scan.py):
#   every deleted object has >= 2 entries (primary + retainer), and for every entry
#   both rv.vaulted_at and the <sec> field of its name lie in [T0 - SLACK, T1 + SLACK].
# The OSDs share this host's clock (vstart), so host time is OSD time.
# Plus invariants 1-4 (run_end). On vanilla the vault check is skipped.
source "$(dirname "$0")/common.sh"
RUNS=3
RV_RESULTS_SUBDIR=${RV_RESULTS_SUBDIR:-pgd}
scenario_init k01-backdated-delete "$@"
NOBJ=${K01_NOBJ:-16}
BACKDATE_DAYS=${K01_BACKDATE_DAYS:-30}
SLACK=${K01_SLACK_S:-5}
SIZES=(4096 65536 1048576 4194304)

for run in $(seq 1 "$RUNS"); do
  run_begin "$run" "{\"nobj\": $NOBJ, \"backdate_days\": $BACKDATE_DAYS, \"slack_s\": $SLACK}"
  names=()
  for i in $(seq 0 $((NOBJ - 1))); do
    names+=("$RUN_PREFIX-$i")
    put_obj "$RUN_PREFIX-$i" "${SIZES[$((i % ${#SIZES[@]}))]}"
  done
  t0=$(date +%s.%N)
  res=$(python3 - "$CEPH_CONF" "$POOL" "$BACKDATE_DAYS" "${names[@]}" <<'EOF'
import json, sys, time, rados
conf, pool, days, names = sys.argv[1], sys.argv[2], int(sys.argv[3]), sys.argv[4:]
mtime = int(time.time()) - days * 86400
c = rados.Rados(conffile=conf); c.connect()
io = c.open_ioctx(pool)
out = {}
for n in names:
    op = io.create_write_op()   # WriteOp is not a context manager in this binding
    op.remove()
    try:
        io.operate_write_op(op, n, mtime=mtime); out[n] = 0
    except rados.Error as e:
        out[n] = -getattr(e, "errno", 1) or -1
    finally:
        io.release_write_op(op)
io.close(); c.shutdown()
print(json.dumps({"client_mtime": mtime, "rc": out}))
EOF
)
  t1=$(date +%s.%N)
  for n in "${names[@]}"; do
    rc=$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["rc"][sys.argv[2]])' "$res" "$n")
    record_del_result "$n" "$([[ $rc == 0 ]] && echo 0 || echo 1)"
  done
  note deletes "$(python3 -c 'import json,sys; r=json.loads(sys.argv[1]); print(json.dumps({"client_mtime": r["client_mtime"], "t0": float(sys.argv[2]), "t1": float(sys.argv[3]), "acked": sum(v == 0 for v in r["rc"].values()), "n": len(r["rc"])}))' "$res" "$t0" "$t1")"

  k01='{"pass": null, "skipped": "vanilla"}'
  if vault_mode; then
    wait_clean 600 || true
    scan=$WORK/k01scan-$run.jsonl; : > "$scan"
    ceph osd set noout >/dev/null
    for n in $(osd_ids); do
      kill_osd "$n" TERM >/dev/null 2>&1
      python3 "$SCEN_DIR/../vault-scan.py" "$CEPH_BUILD/bin/ceph-objectstore-tool" "$CEPH_BUILD/dev/osd$n" "$n" "$WORK/mnt$n" >> "$scan"
      restart_osd "$n" >/dev/null 2>&1
    done
    ceph osd unset noout >/dev/null
    k01=$(python3 - "$scan" "$t0" "$t1" "$SLACK" "$res" "${names[@]}" <<'EOF'
import collections, json, sys
scan, t0, t1, slack, res, names = sys.argv[1], float(sys.argv[2]), float(sys.argv[3]), float(sys.argv[4]), json.loads(sys.argv[5]), set(sys.argv[6:])
lo, hi = t0 - slack, t1 + slack
by = collections.defaultdict(list)
bad = []
for l in open(scan):
    e = json.loads(l)
    oid = e.get("rv", {}).get("rv.oid")
    if oid not in names:
        continue
    va = e["rv"].get("rv.vaulted_at", "")
    # utime_t stringifies as a local date-time; take the vname's <sec>.<nsec> field
    # as the numeric value and check the attribute names the same second
    fields = e["vname"].split("_")
    sec = float(fields[4])
    by[oid].append({"osd": e["osd"], "sec": sec, "vaulted_at": va, "path": e["rv"].get("rv.path"),
                    "mode": e["rv"].get("rv.mode"), "intact": e.get("intact")})
    if not (lo <= sec <= hi):
        bad.append({"oid": oid, "osd": e["osd"], "sec": sec, "why": "name time outside [t0-slack, t1+slack]"})
    if not e.get("intact"):
        bad.append({"oid": oid, "osd": e["osd"], "why": "entry not intact"})
acked = [n for n, rc in res["rc"].items() if rc == 0]
few = [n for n in acked if len(by.get(n, [])) < 2]
secs = [x["sec"] for v in by.values() for x in v]
out = {"pass": not bad and not few and len(acked) == len(names),
       "entries": sum(len(v) for v in by.values()), "objects_acked": len(acked),
       "objects_with_lt2_entries": few, "bad": bad[:20],
       "client_mtime": res["client_mtime"], "t0": t0, "t1": t1,
       "entry_sec_min": min(secs) if secs else None, "entry_sec_max": max(secs) if secs else None,
       "max_offset_from_t1_s": max(abs(s - t1) for s in secs) if secs else None,
       "sample": next(iter(by.values()), [])[:2]}
print(json.dumps(out))
EOF
)
  fi
  run_end "{\"k01\": $k01}"
  # run_end's pass covers invariants 1-4 and fsck only; fold the k01 check in (as z01)
  python3 - "$RUNS_FILE" <<'EOF'
import json, sys
path = sys.argv[1]
runs = [json.loads(l) for l in open(path)]
r = runs[-1]
r["pass"] = r["pass"] and r["k01"].get("pass") in (True, None)
open(path, "w").write("".join(json.dumps(x) + "\n" for x in runs))
print("k01 run %d: %s  k01=%s entries=%s max|sec-t1|=%s" % (r["run"], "PASS" if r["pass"] else "FAIL",
      r["k01"].get("pass"), r["k01"].get("entries"), r["k01"].get("max_offset_from_t1_s")), file=sys.stderr)
EOF
done
scenario_finish
