#!/usr/bin/env bash
# Phase 0 smoke test of the primary cluster (CLAUDE.md Phase 0 step 5), one config x build:
#   HEALTH_OK; bluefs_db_rotational as expected; one rados bench; one RBD fio (krbd);
#   one object delete vaulted on primary and retainer (offline disk scan, checksum);
#   one pool deletion retired on every holder (offline disk scan).
# On vanilla the two vault checks are negative controls: no entry, no retired collection.
#   smoke.sh --fsid <fsid>
# Writes results/eval/phase0/smoke-<config>-<build>-<ts>.json
set -euo pipefail
. "$(dirname "$(readlink -f "$0")")/env.sh"
. "$EVAL_DEPLOY/lib-osd.sh"
[[ ${1:-} == --fsid ]] || die "--fsid required"; FSID=$2
check_fsid "$FSID"
CONFIG=$(state_get config); BUILD=$(state_get build); PROFILE=$(state_get profile)
TS=$(date -u +%Y%m%dT%H%M%SZ); T0=$(date -u +%FT%TZ)
OUTD=$RV_REPO/results/eval/phase0; mkdir -p "$OUTD"
OUT=$OUTD/smoke-$CONFIG-$BUILD-$TS.json
W=$(mktemp -d); trap 'rm -rf "$W"' EXIT
RV=0; [[ $BUILD == rc* ]] && RV=1
declare -A R   # result fields (JSON fragments)

for h in "${OSD_HOSTS[@]}"; do
  scp -q "$RV_REPO/scripts/vault-scan.py" "$RV_REPO/scripts/rvdigest.py" root@"$h":/usr/local/rv/
done

# --- 1. health, metadata --------------------------------------------------------------------
wait_health_ok 600 && R[health]='"HEALTH_OK"' || R[health]="\"$(ceph health | head -1)\""
ceph osd metadata -f json > "$W/meta.json"
R[osd_metadata]=$(python3 - "$W/meta.json" "$CONFIG" <<'EOF'
import json,sys
m=json.load(open(sys.argv[1])); c=sys.argv[2]
# B: no separate DB device, so Ceph reports no bluefs_db_rotational
want={"A":("1","0","1"),"B":("0",None,"0")}[c]   # bdev_rotational, db_rotational, dedicated_db
out=[]; ok=True
for o in m:
    got=(o.get("bluestore_bdev_rotational"),o.get("bluefs_db_rotational"),o.get("bluefs_dedicated_db"))
    good=got==want; ok&=good
    out.append({"osd":o["id"],"host":o["hostname"],"bdev_rotational":got[0],"db_rotational":got[1],
                "dedicated_db":got[2],"ceph_version":o.get("ceph_version"),"ok":good})
print(json.dumps({"ok":ok,"expected":dict(zip(["bdev_rotational","db_rotational","dedicated_db"],want)),"osds":out}))
EOF
)
R[osd_tree]=$(ceph osd tree -f json)
R[rv_options]=$(on node1 ". /usr/local/lib/rv-env; id=\$(ls /var/lib/ceph/osd | sed -n 's/ceph-//p' | head -1); \
  for o in rv_overwrite_retention rv_epoch_seconds rv_ow_inplace debug_asok_assert_abort; do \
  printf '\"%s\":\"%s\",' \$o \"\$(ceph daemon osd.\$id config get \$o 2>/dev/null | python3 -c 'import json,sys;d=json.load(sys.stdin);print(list(d.values())[0])' 2>/dev/null || echo unknown)\"; done" | sed 's/,$//; s/^/{/; s/$/}/')

# --- 2. rados bench --------------------------------------------------------------------------
ceph osd pool create smoke 32 32 replicated --autoscale-mode=off >/dev/null
ceph osd pool application enable smoke rados >/dev/null
wait_clean 300
sudo rados -p smoke bench 30 write -b 4M -t 16 --no-cleanup -f json > "$W/bw.json" 2>/dev/null
sudo rados -p smoke bench 30 seq -t 16 -f json > "$W/bs.json" 2>/dev/null
R[rados_bench]=$(python3 -c "import json;L=lambda f:(lambda t:json.loads(t[t.index('{'):]))(open(f).read());w=L('$W/bw.json');s=L('$W/bs.json');print(json.dumps({'write_MBps':float(w['bandwidth']),'write_avg_lat_s':float(w['average_latency']),'seq_MBps':float(s['bandwidth'])}))")
sudo rados -p smoke cleanup >/dev/null

# --- 3. RBD fio (krbd) -----------------------------------------------------------------------
ceph osd pool create smokerbd 32 32 replicated --autoscale-mode=off >/dev/null
sudo rbd pool init smokerbd
sudo rbd create smokerbd/img --size 10G --image-feature layering,exclusive-lock
dev=$(sudo rbd map smokerbd/img)
sudo fio --name=smoke --filename="$dev" --direct=1 --ioengine=libaio --rw=randwrite --bs=4k \
  --iodepth=32 --runtime=30 --time_based --output-format=json > "$W/fio.json"
sudo rbd unmap "$dev"
R[rbd_fio]=$(python3 -c "import json;j=json.load(open('$W/fio.json'))['jobs'][0]['write'];print(json.dumps({'randwrite_4k_iops':j['iops'],'p50_us':j['clat_ns']['percentile']['50.000000']/1000,'p99_us':j['clat_ns']['percentile']['99.000000']/1000}))")

# offline scan of one OSD: scan_osd ID ARGS... -> JSON lines on stdout
scan_osd() {
  local id=$1; shift; local h
  h=$(ceph osd find "$id" -f json | python3 -c 'import json,sys;d=json.load(sys.stdin);print(d.get("crush_location",{}).get("host") or d["host"])')
  on "$h" "systemctl stop rv-ceph@osd.$id; . /usr/local/lib/rv-env; m=\$(mktemp -d);
    python3 /usr/local/rv/vault-scan.py \$RV_CEPH_ROOT/bin/ceph-objectstore-tool /var/lib/ceph/osd/ceph-$id $id \$m $* 2>/dev/null;
    rmdir \$m 2>/dev/null; systemctl start rv-ceph@osd.$id"
  for i in $(seq 1 60); do
    [[ $(ceph osd dump -f json | python3 -c "import json,sys;print([o['up'] for o in json.load(sys.stdin)['osds'] if o['osd']==$id][0])") == 1 ]] && break; sleep 2
  done
}

# --- 4. one object delete, vaulted on primary and retainer ------------------------------------
head -c 1048576 /dev/urandom > "$W/obj"; sha=$(sha256sum "$W/obj" | cut -d' ' -f1)
sudo rados -p smoke put smoke-del "$W/obj"
ceph osd map smoke smoke-del -f json > "$W/map.json"
read -r P RT < <(python3 -c "import json;a=json.load(open('$W/map.json'))['acting'];print(a[0],a[1])")
ceph osd set noout >/dev/null
sudo rados -p smoke rm smoke-del
sleep 5
hexname=$(printf smoke-del | xxd -p)
for o in "$P" "$RT"; do scan_osd "$o" --list-only > "$W/scanl.$o" || true; done
for o in "$P" "$RT"; do scan_osd "$o" > "$W/scan.$o" || true; done
ceph osd unset noout >/dev/null
R[delete_vault]=$(python3 - "$W" "$P" "$RT" "$hexname" "$sha" "$RV" <<'EOF'
import json,sys
w,p,r,hexn,sha,rv=sys.argv[1:]; res={"primary":int(p),"retainer":int(r),"client_sha256":sha}
ok=True
for role,o in (("primary",p),("retainer",r)):
    hits=[]
    for l in open(f"{w}/scan.{o}"):
        try: e=json.loads(l)
        except: continue
        if "vname" in e and e["vname"].endswith("_"+hexn):
            hits.append({"vname":e["vname"],"path":e["rv"].get("rv.path"),"role":e["rv"].get("rv.role"),
                         "data_sha256":e.get("data_sha256"),"intact":e.get("intact")})
    good=[h for h in hits if h["data_sha256"]==sha]
    res[role]={"entries":hits,"matching_client_sha":len(good)}
    ok &= (len(good)>=1) if rv=="1" else (len(hits)==0)
res["ok"]=ok; res["expect"]="entry on both" if rv=="1" else "no entry (vanilla negative control)"
print(json.dumps(res))
EOF
)

# --- 5. one pool deletion, retired on every holder -------------------------------------------
ceph osd pool create smokepd 8 8 replicated --autoscale-mode=off >/dev/null
ceph osd pool application enable smokepd rados >/dev/null
PID=$(ceph osd pool ls detail -f json | python3 -c 'import json,sys;print([p["pool_id"] for p in json.load(sys.stdin) if p["pool_name"]=="smokepd"][0])')
wait_clean 300
for i in $(seq 1 16); do head -c 65536 /dev/urandom | sudo rados -p smokepd put "pd-$i" -; done
ceph pg ls-by-pool smokepd -f json > "$W/pgs.json"
ceph osd pool set smokepd nodelete false >/dev/null 2>&1 || true
ceph config set mon mon_allow_pool_delete true
ceph osd pool rm smokepd smokepd --yes-i-really-really-mean-it
ceph config rm mon mon_allow_pool_delete
sleep 30
holders=$(python3 -c "import json;d=json.load(open('$W/pgs.json'));d=d.get('pg_stats',d);print(' '.join(sorted({str(o) for p in d for o in p['acting']},key=int)))")
ceph osd set noout >/dev/null
for o in $holders; do scan_osd "$o" --retired-only --pools "$PID" > "$W/ret.$o" || true; done
ceph osd unset noout >/dev/null
R[pool_delete_retire]=$(python3 - "$W" "$RV" "$holders" <<'EOF'
import json,sys
w,rv,holders=sys.argv[1],sys.argv[2],sys.argv[3].split()
d=json.load(open(f"{w}/pgs.json")); d=d.get("pg_stats",d)
want={(p["pgid"],o) for p in d for o in p["acting"]}
got=set(); objs=0
for o in holders:
    for l in open(f"{w}/ret.{o}"):
        try: e=json.loads(l)
        except: continue
        if e.get("kind")=="retired_collection":
            got.add((e["pgid"],int(o))); objs+=e.get("objects",0)
ok = want<=got if rv=="1" else len(got)==0
print(json.dumps({"pg_holders_expected":len(want),"retired_found":len(got),"retired_objects":objs,
                  "missing":sorted(f"{p}@osd.{o}" for p,o in want-got),"ok":ok,
                  "expect":"every (pg, holder) retired" if rv=="1" else "none retired (vanilla)"}))
EOF
)

# --- cleanup and result ----------------------------------------------------------------------
ceph config set mon mon_allow_pool_delete true
for p in smoke smokerbd; do ceph osd pool rm $p $p --yes-i-really-really-mean-it >/dev/null; done
ceph config rm mon mon_allow_pool_delete
wait_health_ok 600 || true
{
  echo "{"
  echo "\"test\":\"phase0-smoke\",\"fsid\":\"$FSID\",\"config\":\"$CONFIG\",\"build\":\"$BUILD\",\"profile\":\"$PROFILE\","
  echo "\"build_commit\":\"$(awk -F= '$1=="commit"{print $2}' /opt/ceph-$BUILD/BUILDINFO)\","
  echo "\"ceph_osd_sha256\":\"$(sha256sum /opt/ceph-$BUILD/bin/ceph-osd | cut -d' ' -f1)\","
  echo "\"policy_sha256\":\"$(on node1 'sha256sum /etc/ceph/replicavault-policy.conf' | cut -d' ' -f1)\","
  echo "\"nodes\":{\"osd\":\"${OSD_HOSTS[*]}\",\"mon\":\"${MON_HOSTS[*]}\",\"client\":\"$CLIENT_HOST\"},"
  echo "\"start\":\"$T0\",\"end\":\"$(date -u +%FT%TZ)\","
  for k in health osd_metadata rv_options rados_bench rbd_fio delete_vault pool_delete_retire; do echo "\"$k\":${R[$k]},"; done
  echo "\"osd_tree\":${R[osd_tree]}"
  echo "}"
} | python3 -m json.tool > "$OUT"
python3 -c "import json;d=json.load(open('$OUT'));print('health',d['health'],'meta',d['osd_metadata']['ok'],'delete',d['delete_vault']['ok'],'retire',d['pool_delete_retire']['ok'],d['rados_bench'],d['rbd_fio'])"
echo "$OUT"
python3 -c "import json,sys;d=json.load(open('$OUT'));sys.exit(not(d['health']=='HEALTH_OK' and all(d[k]['ok'] for k in ('osd_metadata','delete_vault','pool_delete_retire'))))" || die "a check failed: $OUT"
