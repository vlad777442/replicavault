# Shared settings and helpers for the eval deployment (sourced, not run).
# CLAUDE.md roles mapped to this Emulab experiment (vlad777-321020), Vlad 2026-11-29:
#   n1-n4 -> node1-node4 (OSD hosts; MONs node1-3; MGR node1, standby node2)
#   n5    -> node0 (client, load generator, attack driver, build host; scripts run here)
#   n6    -> node5 (second cluster, own admin keyring; the old vstart on /data stays untouched)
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

# Devices (identical on every d430; checked in notes/eval/environment.md)
SSD=/dev/sda              # boots the OS (sda1-3, sda99 swap); free space is used by partlabel
HDD0=/dev/sdb
HDD1=/dev/sdc
PL_DB0=rv-db0             # config A: DB/WAL of the sdb OSD
PL_DB1=rv-db1             # config A: DB/WAL of the sdc OSD
PL_FLASH=rv-flash         # config B: the flash OSD (block, DB colocated)
DB_SIZE=50G
FLASH_SIZE=100G

log() { echo "[$(date -u +%FT%TZ)] $*" >&2; }
die() { log "FATAL: $*"; exit 1; }

# on HOST CMD... : run as root on HOST (node0 locally through sudo)
on() {
  local h=$1; shift
  if [[ $h == "$(hostname -s)" ]]; then sudo bash -c "$*"; else ssh -o BatchMode=yes root@"$h" "$*"; fi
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
wait_clean() {   # all PGs active+clean
  local t=${1:-1200} i s
  for ((i=0; i<t; i+=5)); do
    s=$(ceph pg stat 2>/dev/null || true)
    if [[ $s =~ ([0-9]+)\ pgs:\ ([0-9]+)\ active\+clean ]] && [[ ${BASH_REMATCH[1]} == "${BASH_REMATCH[2]}" ]]; then return 0; fi
    sleep 5
  done
  echo "$s" >&2; return 1
}
