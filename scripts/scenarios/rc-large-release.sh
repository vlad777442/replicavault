#!/usr/bin/env bash
# The first large release (notes/rc/design.md decision 11): the vault that the ow phase
# and the r-scenario ow baselines left on this cluster, released by the rc build with a
# short default T1. Report only (RC_CRITERIA.md: release throughput, client latency
# during release, vault size over time, deep-fsck time before and after); the run fails
# on an early release, an fsck error, or an OSD that does not come back.
#
# Started on an unclean cluster on purpose: after the ow baselines filled it, osd.2 is
# down at its failsafe ratio and osd.0 at 98 %, with noout, norecover, nobackfill and
# norebalance set (notes/log.md, 2026-11-16 night). It cannot be clean until release
# frees space, so the binary is installed as use-build.sh does, without its clean check.
#
# Phases (RLR_FROM=<phase> resumes there; RLR_DIR=<dir> reuses an earlier run's directory):
#  before   every OSD stopped; per OSD in turn: free-dump, deep fsck, census. Tools: the ow
#           ceph-bluestore-tool (its fsck is the rc one, unchanged; fsck does not go through
#           BlueStore::_mount, so no rc vault clock starts) and the ow objectstore tool,
#           mounted read-only (the rc tool would start the store's vault clock)
#  boot     policy: default windows T1 T1 0, no pool sections; ceph-osd.rc installed; every OSD
#           started; each OSD's start time and rv clock dump. T1 = RLR_PROMISE (2400 s) plus
#           the largest H - legacy_vt over the OSDs (+60 s): r08's g06 (i) step scanned the
#           ow stores with the rc objectstore tool on 2026-11-16, which started their vault
#           clocks then, so legacy_vt predates the first rc boot by up to ~21 min and ow
#           entries made after those scans carry it too. With that T1 every legacy entry is
#           held at least RLR_PROMISE of vault time after its OSD's first rc boot; the early
#           check is that no release line comes before an OSD's start + RLR_PROMISE
#  lat-a    latency pool on osd.3-5 only (device class rvlat and its own rule; rule 0
#           takes "default" without a class, so no existing PG mapping changes, which is
#           checked): an RBD image of RLR_IMG_GIB GiB, filled; r10's fio job (4 KiB zipf
#           writes, iodepth 16) RLR_RUNTIME s, twice, before any legacy entry is due
#  release  from the first OSD's due time: the same fio job back to back while release
#           lines appear (at most RLR_B_RUNS), then until no release line for RLR_QUIET s
#           (at most RLR_DRAIN s). rlrstats.py samples every 60 s
#  lat-c    fio twice after release
#  after    every OSD stopped: free-dump, deep fsck, census, as before; all restarted
#  recover  full ratios 0.95/0.90/0.85, data-movement flags cleared, clean, noout cleared;
#           latency pool, rule and device class removed
#  report   results/rc/large-release-<ts>.json
set -uo pipefail
source "$(dirname "$0")/../lib.sh"
SD=$RV_ROOT/scripts/scenarios
PROMISE=${RLR_PROMISE:-2400}
IMG_GIB=${RLR_IMG_GIB:-1}
RUNTIME=${RLR_RUNTIME:-300}
B_RUNS=${RLR_B_RUNS:-4}
QUIET=${RLR_QUIET:-600}
DRAIN=${RLR_DRAIN:-21600}
LAT_OSDS=${RLR_LAT_OSDS:-3 4 5}
FROM=${RLR_FROM:-before}
TS=$(date +%Y%m%dT%H%M%S)
DIR=${RLR_DIR:-/data/rc-large/$TS}
TS=$(basename "$DIR")
LAT=rlr-lat-$TS
BST=$CEPH_BUILD/bin/ceph-bluestore-tool.ow
COT=$CEPH_BUILD/bin/ceph-objectstore-tool.ow
POLICY=/etc/replicavault/policy.conf
mkdir -p "$DIR/mnt"
exec > >(tee -a "$DIR/run.log") 2>&1

phases=(before boot lat-a release lat-c after recover report)
run_phase() {  # run_phase NAME: true if NAME is at or after RLR_FROM
  local p seen=0
  for p in "${phases[@]}"; do [[ $p == "$FROM" ]] && seen=1; [[ $p == "$1" ]] && return $((1 - seen)); done
  die "unknown phase $1"
}

# stop_all: SIGTERM every running OSD, wait for the processes to exit. Not kill_osd: the
# MON does not mark the last OSD down (no peer left to report it), so afterwards
# every OSD still shown up is marked down (a map change only).
stop_all() {
  local n pid i
  for n in $(osd_ids); do
    pid=$(osd_pid "$n") || continue
    kill -TERM "$pid"
    for i in $(seq 1 120); do kill -0 "$pid" 2>/dev/null || break; sleep 1; done
    kill -0 "$pid" 2>/dev/null && die "osd.$n (pid $pid) has not exited after 120 s"
    log "osd.$n (pid $pid) exited"
  done
  for n in $(osd_ids); do
    [[ $(_osd_up "$n") == 1 ]] && { ceph osd down "osd.$n" >/dev/null; log "osd.$n marked down"; }
  done
  return 0
}

# offline LABEL: free-dump, deep fsck and census of every (stopped) OSD -> $DIR/LABEL-*.json
offline() {
  local label=$1 n t0 out
  for n in $(osd_ids); do
    rv_require_cluster
    osd_pid "$n" >/dev/null && die "osd.$n running"
    "$BST" --path "$CEPH_BUILD/dev/osd$n" --command free-dump > "$DIR/$label-free-osd$n.txt" 2>"$DIR/$label-free-osd$n.err" \
      || die "free-dump osd.$n"
    t0=$SECONDS
    out=$("$BST" --path "$CEPH_BUILD/dev/osd$n" --command fsck --deep 1 2>&1 | grep -E 'fsck (success|status)|error|ERROR' | tail -3)
    python3 -c 'import json,sys
sys.path.insert(0, sys.argv[4]); import z01check
free, cap, au = z01check.parse_free_dump(sys.argv[3])
fb = sum(l for _, l in free)
print(json.dumps({"osd": int(sys.argv[5]), "fsck_pass": "fsck success" in sys.argv[1], "fsck_output": sys.argv[1][-400:],
  "fsck_seconds": int(sys.argv[2]), "capacity": cap, "free_bytes": fb, "allocated": cap - fb, "free_extents": len(free)}))' \
      "$out" "$((SECONDS - t0))" "$DIR/$label-free-osd$n.txt" "$SD" "$n" >> "$DIR/$label-fsck.jsonl"
    gzip -f "$DIR/$label-free-osd$n.txt"
    log "$label osd.$n: deep fsck $((SECONDS - t0)) s: $out"
    sudo -n python3 -I "$RV_ROOT/scripts/rc-census.py" "$COT" "$CEPH_BUILD/dev/osd$n" "$n" "$DIR/mnt/osd$n" \
      >> "$DIR/$label-census.jsonl" 2>>"$DIR/$label-census.err" || die "census osd.$n (see $DIR/$label-census.err)"
    grep -q " $DIR/mnt/osd$n " /proc/mounts && die "osd.$n census mount still there"
    log "$label osd.$n: census done"
  done
}

fio_job() {  # fio_job NAME OUTJSON fio-args... (r10's)
  local name=$1 out=$2; shift 2
  env -u LD_LIBRARY_PATH CEPH_CONF="$CEPH_CONF" fio --name="$name" --ioengine=rbd --clientname=admin \
    --pool="$LAT" --rbdname=img --direct=1 --output-format=json --output="$out" "$@" >/dev/null 2>"$out.err" \
    || die "fio $name failed: $(tail -3 "$out.err")"
}
zipf() {  # zipf TAG: one timed latency run
  local t0; t0=$(date +%s)
  fio_job "$1" "$DIR/fio-$1.json" --rw=randwrite --bs=4k --iodepth=16 --random_distribution=zipf:1.2 \
    --time_based --runtime="$RUNTIME"
  echo "{\"tag\": \"$1\", \"start\": $t0, \"end\": $(date +%s)}" >> "$DIR/fio-runs.jsonl"
  log "fio $1 done"
}
release_lines() { python3 "$SD/rlrstats.py" stats "$CEPH_BUILD/out" "$DIR/log-offsets.json" "$DIR/boot.json" "$PROMISE" \
  | python3 -c 'import json,sys; print(json.load(sys.stdin)["lines"])'; }
pg_up_sets() { ceph pg ls -f json | python3 -c 'import json,sys
d = json.load(sys.stdin); d = d.get("pg_stats", d) if isinstance(d, dict) else d
print(json.dumps(sorted([p["pgid"], p["up"]] for p in d)))'; }
# stable_up_sets OUT: the mgr's PG stats lag the osdmap (an OSD that came up seconds ago is
# missing from up sets), so take snapshots 20 s apart until two agree
stable_up_sets() {
  local i prev cur
  prev=$(pg_up_sets)
  for i in $(seq 1 30); do
    sleep 20; cur=$(pg_up_sets)
    [[ $cur == "$prev" ]] && { echo "$cur" > "$1"; return 0; }
    prev=$cur
  done
  die "PG up sets not stable after 10 min"
}

rv_require_cluster
[[ -s $DIR/t1 ]] && T1=$(cat "$DIR/t1")
log "large release: dir $DIR, from $FROM, promise $PROMISE s, T1 ${T1:-(set at boot)}"

if run_phase before; then
  ceph osd dump | grep -E '^flags' | grep -q norecover || die "norecover is not set"
  ceph osd df -f json > "$DIR/osd-df-before.json"
  ceph df detail -f json > "$DIR/df-before.json"
  [[ $(rv_build) == ow ]] || die "installed build is $(rv_build), not ow"
  stop_all
  offline before
fi

if run_phase boot; then
  rv_require_cluster
  # every OSD is stopped: each store's persisted clock, read with the ow tool (no vault clock)
  lag=0; rm -f "$DIR/clock-offline.jsonl"
  for n in $(osd_ids); do
    o=$("$COT" --no-mon-config --data-path "$CEPH_BUILD/dev/osd$n" --op meta-list 2>/dev/null | grep '"rvctl_clock"')
    [[ -z $o ]] && { echo "{\"osd\": $n, \"clock\": null}" >> "$DIR/clock-offline.jsonl"; continue; }
    h=$("$COT" --no-mon-config --data-path "$CEPH_BUILD/dev/osd$n" --pgid meta "$o" get-omap h 2>/dev/null)
    l=$("$COT" --no-mon-config --data-path "$CEPH_BUILD/dev/osd$n" --pgid meta "$o" get-omap legacy_vt 2>/dev/null)
    [[ $h =~ ^[0-9]+$ && $l =~ ^[0-9]+$ ]] || die "osd.$n: unreadable rvctl_clock (h=$h legacy_vt=$l)"
    echo "{\"osd\": $n, \"h_ns\": $h, \"legacy_vt_ns\": $l, \"lag_s\": $(( (h - l) / 1000000000 ))}" >> "$DIR/clock-offline.jsonl"
    (( (h - l) / 1000000000 + 1 > lag )) && lag=$(( (h - l) / 1000000000 + 1 ))
  done
  T1=$(( PROMISE + lag + 60 )); echo "$T1" > "$DIR/t1"
  log "largest H - legacy_vt: ${lag}s; T1 = $T1 s"
  printf '[global]\nversion = 1\n[default]\nwindows = %ss %ss 0\n' "$T1" "$T1" > "$DIR/policy.conf"
  sudo -n install -d -o root -g root -m 0755 "$(dirname "$POLICY")"
  sudo -n install -o root -g root -m 0644 "$DIR/policy.conf" "$POLICY.new" && sudo -n mv -f "$POLICY.new" "$POLICY" || die "policy install"
  log "policy: $(tr '\n' ' ' < "$POLICY")"
  src=$CEPH_BUILD/bin/ceph-osd.rc
  cp "$src" "$CEPH_BUILD/bin/ceph-osd.new" && mv "$CEPH_BUILD/bin/ceph-osd.new" "$CEPH_BUILD/bin/ceph-osd" || die "install rc"
  printf '%s %s %s\n' rc "$(cat "$src.commit")" "$(sha256sum "$src" | cut -c1-16)" > "$CEPH_BUILD/bin/ceph-osd.build"
  log "installed rc ($(cat "$src.commit"))"
  offs="{"; boot="{"
  for n in $(osd_ids); do
    offs+="\"$n\": $(stat -c %s "$CEPH_BUILD/out/osd.$n.log"),"
  done
  echo "${offs%,}}" > "$DIR/log-offsets.json"
  for n in $(osd_ids); do
    w0=$(date +%s.%N)
    restart_osd "$n"
    c=$(ceph tell "osd.$n" rv clock dump -f json) || die "osd.$n: no rv clock dump"
    boot+="\"$n\": {\"start_wall\": $w0, \"wall\": $(date +%s.%N), \"clock\": $c},"
  done
  echo "${boot%,}}" > "$DIR/boot.json"
  rv_check_osd_binaries || die "some OSD runs a stale binary"
  log "all OSDs on rc; clocks: $(cat "$DIR/boot.json")"
fi

if run_phase lat-a; then
  rv_require_cluster
  stable_up_sets "$DIR/up-before-class.json"
  for n in $LAT_OSDS; do
    ceph osd crush rm-device-class "osd.$n" >/dev/null && ceph osd crush set-device-class rvlat "osd.$n" >/dev/null || die "class osd.$n"
  done
  ceph osd crush rule ls | grep -qx rvlat || ceph osd crush rule create-replicated rvlat default osd rvlat >/dev/null || die "rule rvlat"
  stable_up_sets "$DIR/up-after-class.json"
  cmp -s "$DIR/up-before-class.json" "$DIR/up-after-class.json" || die "the device class change moved PGs (see $DIR/up-*.json)"
  ceph osd pool create "$LAT" 32 32 replicated rvlat >/dev/null || die "create $LAT"
  ceph osd pool set "$LAT" pg_autoscale_mode off >/dev/null
  ceph osd pool application enable "$LAT" rbd >/dev/null
  for i in $(seq 1 120); do
    ceph pg ls-by-pool "$LAT" -f json | python3 -c 'import json,sys
d = json.load(sys.stdin); d = d.get("pg_stats", d) if isinstance(d, dict) else d
sys.exit(0 if d and all(p["state"].startswith("active+clean") for p in d) else 1)' && break
    sleep 5
  done
  "$CEPH_BUILD/bin/rbd" -c "$CEPH_CONF" create --size "${IMG_GIB}G" --image-feature layering "$LAT/img" 2>/dev/null || die "rbd create"
  fio_job fill "$DIR/fio-fill.json" --rw=write --bs=4M --iodepth=8
  zipf a1; zipf a2
  due=$(python3 -c 'import json,sys
b = json.load(open(sys.argv[1]))
print(min(v["start_wall"] for v in b.values()) + float(sys.argv[2]))' "$DIR/boot.json" "$PROMISE")
  (( $(date +%s) < ${due%.*} )) || log "WARNING: phase A ended after the first OSD's due time"
fi

if run_phase release; then
  rv_require_cluster
  rm -f "$DIR/sampler.stop"
  python3 "$SD/rlrstats.py" sample "$DIR/samples.jsonl" "$CEPH_BUILD/out" "$DIR/log-offsets.json" "$DIR/sampler.stop" \
    "$CEPH_BUILD/bin/ceph" "$CEPH_CONF" 2>"$DIR/sampler.err" &
  sampler=$!
  due=$(python3 -c 'import json,sys
b = json.load(open(sys.argv[1]))
print(int(min(v["start_wall"] for v in b.values()) + float(sys.argv[2])))' "$DIR/boot.json" "$PROMISE")
  w=$(( due - $(date +%s) )); (( w > 0 )) && { log "first legacy due in ${w}s"; sleep "$w"; }
  for i in $(seq 1 120); do (( $(release_lines) > 0 )) && break; sleep 10; done
  log "release started: $(release_lines) lines"
  for i in $(seq 1 "$B_RUNS"); do
    before=$(release_lines); zipf "b$i"
    (( $(release_lines) > before )) || break
  done
  t0=$SECONDS; quiet=0; last=-1
  while (( SECONDS - t0 < DRAIN )); do
    n=$(release_lines)
    if [[ $n == "$last" ]]; then quiet=$((quiet + 60)); else quiet=0; last=$n; fi
    (( quiet >= QUIET )) && break
    sleep 60
  done
  log "release quiet for ${quiet}s after $((SECONDS - t0))s of drain: $(release_lines) lines"
  touch "$DIR/sampler.stop"; wait "$sampler"
fi

if run_phase lat-c; then
  zipf c1; zipf c2
fi

if run_phase after; then
  ceph osd df -f json > "$DIR/osd-df-after.json"
  ceph df detail -f json > "$DIR/df-after.json"
  for n in $(osd_ids); do ceph tell "osd.$n" rv counters dump -f json > "$DIR/counters-osd$n.json" 2>/dev/null; done
  ceph log last 10000 debug cluster > "$DIR/clog.txt" 2>&1
  stop_all
  offline after
  for n in $(osd_ids); do restart_osd "$n"; done
fi

if run_phase recover; then
  rv_require_cluster
  ceph osd set-nearfull-ratio 0.85 >/dev/null; ceph osd set-backfillfull-ratio 0.90 >/dev/null; ceph osd set-full-ratio 0.95 >/dev/null
  for f in norecover nobackfill norebalance; do ceph osd unset "$f" >/dev/null; done
  t0=$SECONDS
  wait_clean 14400 || die "not clean 4 h after the flags were cleared"
  ceph osd unset noout >/dev/null
  echo "{\"recovery_s\": $((SECONDS - t0))}" > "$DIR/recover.json"
  ceph osd df -f json > "$DIR/osd-df-recovered.json"
  ceph osd pool rm "$LAT" "$LAT" --yes-i-really-really-mean-it >/dev/null || log "could not remove $LAT"
  ceph osd crush rule rm rvlat >/dev/null || log "could not remove rule rvlat"
  for n in $LAT_OSDS; do ceph osd crush rm-device-class "osd.$n" >/dev/null; ceph osd crush set-device-class hdd "osd.$n" >/dev/null; done
  log "recovered in $((SECONDS - t0)) s; ratios 0.95/0.90/0.85; latency pool removed"
fi

if run_phase report; then
  python3 "$SD/rlrstats.py" stats "$CEPH_BUILD/out" "$DIR/log-offsets.json" "$DIR/boot.json" "$PROMISE" > "$DIR/release-stats.json"
  out=$RV_ROOT/results/rc/large-release-$TS.json
  python3 - "$DIR" "$out" "$PROMISE" "$(cat "$CEPH_BUILD/bin/ceph-osd.build")" <<'EOF'
import glob, json, os, sys
d, out, t1, marker = sys.argv[1], sys.argv[2], int(sys.argv[3]), sys.argv[4]
def jl(p):
    return [json.loads(l) for l in open(p)] if os.path.exists(p) else []
def fio(tag):
    p = "%s/fio-%s.json" % (d, tag)
    if not os.path.exists(p):
        return None
    w = json.load(open(p))["jobs"][0]["write"]; pc = w["clat_ns"].get("percentile", {})
    return {"iops": round(w["iops"], 1), "clat_p50_ms": round(pc.get("50.000000", 0) / 1e6, 3),
            "clat_p99_ms": round(pc.get("99.000000", 0) / 1e6, 3), "clat_mean_ms": round(w["clat_ns"]["mean"] / 1e6, 3)}
def census_sum(rows):
    keep = ("meta_objects", "kinds", "logical_bytes", "record_retained_bytes_4k", "record_epochs")
    return {str(r["osd"]): {k: r.get(k) for k in keep} for r in rows}
rel = json.load(open(d + "/release-stats.json"))
fb = {str(r["osd"]): r for r in jl(d + "/before-fsck.jsonl")}
fa = {str(r["osd"]): r for r in jl(d + "/after-fsck.jsonl")}
osds = sorted(set(fb) | set(fa), key=int)
per = {n: {"allocated_before": fb.get(n, {}).get("allocated"), "allocated_after": fa.get(n, {}).get("allocated"),
           "freed": (fb[n]["allocated"] - fa[n]["allocated"]) if n in fb and n in fa else None,
           "deep_fsck_s_before": fb.get(n, {}).get("fsck_seconds"), "deep_fsck_s_after": fa.get(n, {}).get("fsck_seconds"),
           "released_bytes_logged": rel["per_osd"].get(n, {}).get("bytes")} for n in osds}
runs = {r["tag"]: r for r in jl(d + "/fio-runs.jsonl")}
lat = {t: dict(fio(t) or {}, **{k: runs[t][k] for k in ("start", "end")}) for t in runs}
for t, v in lat.items():
    if rel.get("first") is not None:
        v["release_overlap"] = round(max(0, min(v["end"], rel["last"]) - max(v["start"], rel["first"])) / max(1, v["end"] - v["start"]), 3)
fsck_ok = all(r["fsck_pass"] for r in fb.values()) and all(r["fsck_pass"] for r in fa.values()) and len(fb) == len(fa) == len(osds)
res = {"scenario": "large-release", "timestamp": os.path.basename(d), "osd_build_marker": marker, "promise_s": t1,
       "t1_s": int(open(d + "/t1").read()), "clock_offline": jl(d + "/clock-offline.jsonl"),
       "dir": d, "per_osd": per, "freed_total": sum(v["freed"] or 0 for v in per.values()),
       "release": rel, "latency": lat, "census_before": census_sum(jl(d + "/before-census.jsonl")),
       "census_after": census_sum(jl(d + "/after-census.jsonl")), "deep_fsck_pass": fsck_ok,
       "recover": json.load(open(d + "/recover.json")) if os.path.exists(d + "/recover.json") else None}
res["pass"] = bool(fsck_ok and rel["early"] == 0 and rel["objects"] > 0 and rel["r_nonzero"] == 0
                   and rel["expiry_after_now"] == 0)
json.dump(res, open(out, "w"), indent=1)
print("large release: pass=%s freed=%.1f GiB released(logged)=%.1f GiB early=%d -> %s" % (
    res["pass"], res["freed_total"] / 2**30, rel["bytes"] / 2**30, rel["early"], out))
EOF
  keep=$RV_ROOT/results/rc/logs/large-release-$TS
  mkdir -p "$keep"
  cp "$DIR"/*.json "$DIR"/*.jsonl "$DIR"/run.log "$DIR"/policy.conf "$keep/" 2>/dev/null
  gzip -c "$DIR/clog.txt" > "$keep/clog.txt.gz" 2>/dev/null
fi
log "done"
