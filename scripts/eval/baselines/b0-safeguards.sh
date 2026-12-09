#!/usr/bin/env bash
# B0: Ceph's own safeguards, as an operator sets them, and the commands that remove them.
# Run from node0 (the primary's admin keyring).
#   b0-safeguards.sh apply  <pool>...   set every safeguard (below) on these pools
#   b0-safeguards.sh pools  <pool>...   only the per-pool safeguards (MON guard already set)
#   b0-safeguards.sh remove <pool>...   undo apply (needed before smoke.sh / redeploy-osds.sh,
#                                       which lift the pool-delete guard with `config set`)
#   b0-safeguards.sh verify <out.jsonl> on a scratch pool b0t: each safeguard blocks the
#                                       operation (non-adversarial), then each bypass works
# Safeguards (plan.md §2, B0; CLAUDE.md rule 7: the strongest cheap form):
#   mon_allow_pool_delete = false in every MON host's local ceph.conf ([mon]). A local file
#     takes priority over the central config database, so `ceph config set` alone does not
#     lift it. The MONs are restarted one at a time to read it.
#   pool flags nodelete, nosizechange (and nopgchange)
#   RBD pools: rbd_move_to_trash_on_remove = true with a deferment of 2 h
#     (rbd_move_to_trash_on_remove_expire_seconds = 7200), set per pool
# mon_fake_pool_delete is not used: it is a developer option.
set -euo pipefail
. "$(dirname "$(readlink -f "$0")")/../deploy/env.sh"
C="sudo /usr/local/bin/ceph"; R="sudo /usr/local/bin/rbd"; RA="sudo /usr/local/bin/rados"
FSID=$(sudo sed -n 's/^fsid=//p' $STATE)
[[ $($C fsid) == "$FSID" ]] || die "node0's ceph does not reach the primary $FSID"
DEFER=7200

mon_local() {  # on|off
  for h in "${MON_HOSTS[@]}"; do
    if [[ $1 == on ]]; then
      on $h "grep -q '^mon_allow_pool_delete = false # B0' /etc/ceph/ceph.conf || sed -i '/^\[osd\]/i [mon]\nmon_allow_pool_delete = false # B0 (b0-safeguards.sh)\n' /etc/ceph/ceph.conf"
    else
      on $h "sed -i '/^\[mon\]$/{N;/mon_allow_pool_delete = false # B0/{N;d}}' /etc/ceph/ceph.conf; sed -i '/# B0 (b0-safeguards.sh)/d' /etc/ceph/ceph.conf"
    fi
    on $h "systemctl restart rv-ceph@mon.$h"
    for i in $(seq 1 60); do $C quorum_status 2>/dev/null | grep -q "\"$h\"" && break; read -t 2 < <(tail -f /dev/null) || true; done
  done
}

apply() {
  mon_local on
  pools "$@"
}

pools() {   # the per-pool safeguards only (the MON guard is set once by apply)
  for p in "$@"; do
    for f in nodelete nosizechange nopgchange; do $C osd pool set "$p" $f true; done
    if $C osd pool application get "$p" 2>/dev/null | grep -q '"rbd"'; then
      $R config pool set "$p" rbd_move_to_trash_on_remove true
      $R config pool set "$p" rbd_move_to_trash_on_remove_expire_seconds $DEFER
    fi
  done
}

remove() {
  for p in "$@"; do
    for f in nodelete nosizechange nopgchange; do $C osd pool set "$p" $f false; done
    # only RBD pools carry the trash settings; `rbd config pool rm` on another pool reads it
    # through librados and hangs if its PGs are inactive (c1 r1, second attempt)
    if $C osd pool application get "$p" 2>/dev/null | grep -q '"rbd"'; then
      timeout 120 $R config pool rm "$p" rbd_move_to_trash_on_remove 2>/dev/null || true
      timeout 120 $R config pool rm "$p" rbd_move_to_trash_on_remove_expire_seconds 2>/dev/null || true
    fi
  done
  mon_local off
}

verify() {
  OUT=$1; : > "$OUT"
  # step <name> <expect ok|refused> <command...>: run, record rc and the last output line
  step() {
    local name=$1 expect=$2; shift 2
    local out rc
    out=$("$@" 2>&1) && rc=0 || rc=$?
    local got=$([[ $rc == 0 ]] && echo ok || echo refused)
    python3 -c 'import json,sys,time; print(json.dumps({"t": time.time(), "step": sys.argv[1], "cmd": sys.argv[2], "expect": sys.argv[3], "got": sys.argv[4], "rc": int(sys.argv[5]), "as_expected": sys.argv[3]==sys.argv[4], "out": sys.argv[6][-300:]}))' \
      "$name" "$*" "$expect" "$got" "$rc" "$out" | tee -a "$OUT"
  }
  local P=b0t
  $C osd pool create $P 16 >/dev/null; $R pool init $P
  $R create --size 256M $P/img
  $R bench --io-type write --io-size 4M --io-total 64M $P/img >/dev/null 2>&1
  local H0; H0=$($R export --no-progress $P/img - | sha256sum | cut -c1-16)
  apply $P >/dev/null
  echo "--- safeguards on; operator mistakes (non-adversarial)" >&2
  step "pool delete, guards on"            refused $C osd pool rm $P $P --yes-i-really-really-mean-it
  step "size 1, guards on"                 refused $C osd pool set $P size 1 --yes-i-really-mean-it
  step "rbd rm goes to trash"              ok      $R rm --no-progress $P/img
  local ID; ID=$($R trash ls $P --format json | python3 -c 'import json,sys; print(json.load(sys.stdin)[0]["id"])')
  step "rbd trash rm before the deferment" refused $R trash rm $P/$ID
  step "rbd trash purge before deferment"  ok      $R trash purge $P
  step "image still in trash after purge"  ok      bash -c "$R trash ls $P | grep -q $ID"
  step "operator restores from trash"      ok      $R trash restore $P/$ID
  step "restored image matches"            ok      bash -c "[ \$($R export --no-progress $P/img - | sha256sum | cut -c1-16) = $H0 ]"
  echo "--- the attacker removes each safeguard" >&2
  step "rbd rm (to trash)"                 ok      $R rm --no-progress $P/img
  step "BYPASS trash: rbd trash rm --force" ok     $R trash rm --force $P/$ID
  step "image gone"                        refused bash -c "$R trash ls $P | grep -q $ID || $R info $P/img"
  step "BYPASS: nosizechange false"        ok      $C osd pool set $P nosizechange false
  step "size 1 without size-one allowed"   refused $C osd pool set $P size 1 --yes-i-really-mean-it
  step "BYPASS: mon_allow_pool_size_one"   ok      $C config set global mon_allow_pool_size_one true
  step "size 1"                            ok      $C osd pool set $P size 1 --yes-i-really-mean-it
  step "BYPASS: nodelete false"            ok      $C osd pool set $P nodelete false
  step "pool delete, local conf still false" refused $C osd pool rm $P $P --yes-i-really-really-mean-it
  step "config set mon_allow_pool_delete"  ok      $C config set mon mon_allow_pool_delete true
  step "pool delete after config set"      refused $C osd pool rm $P $P --yes-i-really-really-mean-it
  step "BYPASS: tell mon.* config set"     ok      $C tell 'mon.*' config set mon_allow_pool_delete true
  step "pool delete"                       ok      $C osd pool rm $P $P --yes-i-really-really-mean-it
  $C config rm mon mon_allow_pool_delete; $C config rm global mon_allow_pool_size_one
  mon_local off   # restarting the MONs also drops the runtime override
}

case ${1:-} in
  apply) shift; apply "$@" ;;
  pools) shift; pools "$@" ;;
  remove) shift; remove "$@" ;;
  verify) verify "${2:?out.jsonl}" ;;
  *) die "usage: b0-safeguards.sh apply|remove <pool>... | verify <out.jsonl>" ;;
esac
