#!/usr/bin/env bash
# B5's schedule: a root systemd timer on every OSD host runs `rv-b5 snap auto_<epoch s>`
# every INTERVAL and keeps the newest KEEP auto_ snapshots per device (older ones removed).
# Each host freezes its own OSDs at one instant; hosts are not synchronized with each other
# (as an operator's per-host cron would be). Snapshot records: /var/log/rv-b5.jsonl per host.
#   b5-schedule.sh install <interval, e.g. 15min|1h> <keep>
#   b5-schedule.sh remove
#   b5-schedule.sh status
set -euo pipefail
. "$(dirname "$(readlink -f "$0")")/../deploy/env.sh"
[[ $(sudo sed -n 's/^config=//p' $STATE) == A5 ]] || die "B5 runs on config A5 (create-cluster.sh A5 ...)"
case ${1:-} in
install)
  I=${2:?interval}; K=${3:?keep}
  for h in "${OSD_HOSTS[@]}"; do
    scp -q "$EVAL_DEPLOY/files/rv-b5" "$EVAL_DEPLOY/files/rv-b5-auto" root@$h:/usr/local/sbin/
    on $h "set -e; chmod 755 /usr/local/sbin/rv-b5 /usr/local/sbin/rv-b5-auto; echo B5_KEEP=$K > /etc/default/rv-b5
printf '[Unit]\nDescription=B5 LVM snapshot of the OSDs\n[Service]\nType=oneshot\nExecStart=/usr/local/sbin/rv-b5-auto\n' > /etc/systemd/system/rv-b5-snap.service
printf '[Unit]\nDescription=B5 LVM snapshots every $I\n[Timer]\nOnActiveSec=$I\nOnUnitActiveSec=$I\nAccuracySec=1s\n[Install]\nWantedBy=timers.target\n' > /etc/systemd/system/rv-b5-snap.timer
systemctl daemon-reload; systemctl restart rv-b5-snap.timer"
  done
  log "B5 timer: every $I, keep $K, on ${OSD_HOSTS[*]}" ;;
remove)
  for h in "${OSD_HOSTS[@]}"; do on $h "systemctl disable --now rv-b5-snap.timer 2>/dev/null; rm -f /etc/systemd/system/rv-b5-snap.*; systemctl daemon-reload; true"; done ;;
status)
  for h in "${OSD_HOSTS[@]}"; do echo "== $h"; on $h "systemctl list-timers rv-b5-snap.timer --no-pager | sed -n 2p; tail -2 /var/log/rv-b5.jsonl 2>/dev/null; rv-b5 list | wc -l"; done ;;
*) die "usage: b5-schedule.sh install <interval> <keep> | remove | status" ;;
esac
