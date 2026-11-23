#!/usr/bin/env bash
# Read-only stall watcher for the rc regression (runs as vlad777 on node5).
# Every 300 s: the 4 oldest deep-scrub stamps of every pool -> $D/samples.log.
# Every 60 s: a pool whose newest deep stamp is < 1500 s old while some PG's is
# > 300 s older than it is "stalled"; one full capture per distinct stuck set.
# Ends at REGRESSION_EXIT in the chain log.
set -u
C="ceph -c /data/zc/ceph.conf"
D=/data/zc/stallcap
CHAIN=/data/zc/fulltry-chain2.log
mkdir -p "$D"
[[ $($C fsid 2>/dev/null) == 0fabc9ec-5fd4-4483-a1f3-6adeeba9278e ]] || { echo "fsid mismatch"; exit 1; }
declare -A seen
last_sample=0
stamps() {  # prints: pool pgid stamp_epoch state acting primary (all PGs), plus STALL lines
  $C pg dump pgs -f json 2>/dev/null | python3 -c '
import json,sys,datetime,time
d=json.load(sys.stdin); d=d.get("pg_stats",d) if isinstance(d,dict) else d
def ep(s): return datetime.datetime.strptime(s[:26],"%Y-%m-%dT%H:%M:%S.%f").timestamp()
by={}
for p in d: by.setdefault(p["pgid"].split(".")[0],[]).append(p)
now=time.time(); mode=sys.argv[1]
for pool,ps in sorted(by.items()):
  ps.sort(key=lambda p:p["last_deep_scrub_stamp"])
  if mode=="sample":
    for p in ps[:4]: print(pool,p["pgid"],p["last_deep_scrub_stamp"],p["state"],p["acting"],p["last_fresh"])
    for p in ps:
      if ep(p["last_deep_scrub_stamp"]) > now+60: print(pool,p["pgid"],"FUTURE",p["last_deep_scrub_stamp"],p["acting"])
  else:
    # a harness deep_scrub_all in progress: most of the pool deep-scrubbed in the last
    # 1500 s; stuck = a PG > 300 s behind the newest, or stamped in the future (r03)
    st=[ep(p["last_deep_scrub_stamp"]) for p in ps]
    recent=[t for t in st if 0 <= now-t < 1500]
    if len(recent)*2 < len(ps): continue
    newest=max(recent)
    stuck=[p for p,t in zip(ps,st) if t > now+60 or newest-t > 300]
    if stuck and now-newest > 300:
      print(pool, ",".join(p["pgid"] for p in stuck), ",".join(str(p["acting_primary"]) for p in stuck))
' "$1"
}
while ! grep -q REGRESSION_EXIT "$CHAIN"; do
  now=$(date +%s)
  if (( now - last_sample >= 300 )); then
    { echo "== $(date +%T)"; stamps sample; } >> "$D/samples.log"; last_sample=$now
  fi
  while read -r pool pgs prims; do
    [[ -n $pool && -z ${seen[$pgs]+x} ]] || continue
    seen[$pgs]=1
    f="$D/stall-$(date +%m%dT%H%M%S)-pool$pool.txt"
    {
      echo "### $(date -Is) pool $pool stuck: $pgs (primaries: $prims)"
      echo "### chain log tail"; tail -5 "$CHAIN"
      for pg in ${pgs//,/ }; do echo "### pg $pg query"; $C pg "$pg" query 2>&1; done
      echo "### pg dump pgs_brief (pool $pool)"; $C pg dump pgs_brief 2>/dev/null | awk -v p="$pool." 'NR==1||index($1,p)==1'
      echo "### health detail"; $C health detail 2>&1
      echo "### osd dump flags"; $C osd dump 2>/dev/null | grep flags
      echo "### pool ls detail"; $C osd pool ls detail 2>&1
      echo "### config show osd.2 (scrub|recovery)"; $C config show osd.2 2>&1 | grep -E 'scrub|recovery'
      echo "### osd df"; $C osd df 2>&1
      for o in $(echo 2 ${prims//,/ } | tr " " "\n" | sort -u); do
        echo "### osd.$o log, scrub|reserv, last 300 matches"
        grep -aE 'scrub|reserv' /data/zc/out/osd.$o.log | tail -300
      done
    } > "$f" 2>&1
    echo "captured $f"
  done < <(stamps stall)
  sleep 60
done
echo "watcher done"
