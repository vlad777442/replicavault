# Shared settings and helpers for the eval deployment (sourced, not run).
# CLAUDE.md roles mapped to the CloudLab c220g2 experiment vlad777-330408 (2026-12-04):
#   n1-n4 -> node1-node4 (OSD hosts; MONs node1-3; MGR node1, standby node2)
#   n5    -> node0 (client, load generator, attack driver, build host; scripts run here)
#   n6    -> node5 (second cluster, own admin keyring)
# Access: `ssh root@nodeN` for node1-node5; local sudo on node0.
set -euo pipefail

RV_REPO=${RV_REPO:-/users/vlad777/research/replicavault}
EVAL_DEPLOY=$RV_REPO/scripts/eval/deploy
OSD_HOSTS=(node1 node2 node3 node4)
MON_HOSTS=(node1 node2 node3)
MGR_HOSTS=(node1 node2)
CLIENT_HOST=node0
SECONDARY_HOST=node5
ALL_PRIMARY=(node0 node1 node2 node3 node4)
declare -A IP=([node0]=10.10.1.1 [node1]=10.10.1.2 [node2]=10.10.1.3 [node3]=10.10.1.4
               [node4]=10.10.1.5 [node5]=10.10.1.6)
NET=10.10.1.0/24          # the only 10 GbE link per node: public and cluster share it
STATE=/etc/ceph/rv-eval.state   # on node0: fsid, config, build of the primary cluster

# Devices (identical on every c220g2; checked by prep-disks.sh). The layout is fixed: both
# configs use the same partitions, so switching configs keeps the SSD's preconditioned state.
OSDISK=/dev/sda           # HDD, boots the OS (sda1-3, sda99 swap); its free space holds one OSD
HDD=/dev/sdb              # HDD, empty
SSD=/dev/sdc              # SSD, empty
PL_MON=rv-mon             # SSD: MON store, ext4 on /var/lib/ceph/mon (not on the busy OS HDD)
PL_HDD0=rv-hdd0           # config A: OSD on sdb
PL_HDD1=rv-hdd1           # config A: OSD on sda's free space
PL_DB0=rv-db0             # config A: DB/WAL of the rv-hdd0 OSD
PL_DB1=rv-db1             # config A: DB/WAL of the rv-hdd1 OSD
PL_FLASH=rv-flash         # config B: the flash OSD (block, DB colocated)

log() { echo "[$(date -u +%FT%TZ)] $*" >&2; }
die() { log "FATAL: $*"; exit 1; }

# on HOST CMD... : run as root on HOST (node0 locally through sudo)
on() {
  local h=$1; shift
  if [[ $h == "$(hostname -s)" ]]; then sudo bash -c "$*"; else ssh -n -o BatchMode=yes root@"$h" "$*"; fi
}
# pon CMD : run on every OSD host in parallel, fail if any fails
pon() {
  local pids=() h rc=0
  for h in "${OSD_HOSTS[@]}"; do on "$h" "$@" > >(sed "s/^/[$h] /") 2>&1 & pids+=($!); done
  for p in "${pids[@]}"; do wait "$p" || rc=1; done
  return $rc
}

# The primary cluster's CLI, from node0 (client.admin lives in node0:/etc/ceph)
ceph() { sudo /usr/local/bin/ceph "$@"; }   # admin keyring is root:root 0600

expected_fsid() { sudo awk -F= '$1=="fsid"{print $2}' "$STATE" 2>/dev/null; }
state_get() { sudo awk -F= -v k="$1" '$1==k{print $2}' "$STATE" 2>/dev/null; }

# check_fsid FSID : the running primary cluster and every host's ceph.conf must have FSID.
# Called before every destructive command (ground rule 1).
check_fsid() {
  local want=$1 got h
  [[ $want =~ ^[0-9a-f-]{36}$ ]] || die "bad fsid '$want'"
  [[ $(expected_fsid) == "$want" ]] || die "fsid $want is not the one in $STATE ($(expected_fsid))"
  got=$(timeout 30 ceph fsid 2>/dev/null || true)
  [[ -z $got || $got == "$want" ]] || die "running cluster fsid $got != $want"
  for h in "${ALL_PRIMARY[@]}"; do
    got=$(on "$h" "awk '\$1==\"fsid\"{print \$3}' /etc/ceph/ceph.conf 2>/dev/null" || true)
    [[ -z $got || $got == "$want" ]] || die "$h ceph.conf fsid $got != $want"
  done
  [[ $(hostname -s) != "$SECONDARY_HOST" ]] || die "primary scripts must not run on $SECONDARY_HOST"
}

wait_health_ok() {   # wait_health_ok TIMEOUT_S
  local t=${1:-600} i
  for ((i=0; i<t; i+=5)); do
    [[ $(ceph health 2>/dev/null) == HEALTH_OK* ]] && return 0; sleep 5
  done
  ceph -s >&2; return 1
}
wait_osds_up() {   # wait_osds_up COUNT : HEALTH_OK alone does not imply that new OSDs have booted
  local i up
  for ((i=0; i<120; i++)); do
    up=$(ceph osd stat -f json 2>/dev/null | python3 -c 'import json,sys;print(json.load(sys.stdin)["num_up_osds"])' || echo 0)
    [[ $up == "$1" ]] && return 0; sleep 5
  done
  log "$up of $1 OSDs up"; return 1
}
wait_clean() {   # all PGs active+clean
  local t=${1:-1200} i s
  for ((i=0; i<t; i+=5)); do
    s=$(ceph pg stat 2>/dev/null || true)
    if [[ $s =~ ([0-9]+)\ pgs:\ ([0-9]+)\ active\+clean ]] && [[ ${BASH_REMATCH[1]} == "${BASH_REMATCH[2]}" ]]; then return 0; fi
    sleep 5
  done
  echo "$s" >&2; return 1
}
