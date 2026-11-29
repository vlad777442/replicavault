# Eval deployment (no cephadm, no orchestrator; RC_REPORT §8 rule 2)

Run everything from **node0** as vlad777 (passwordless sudo; `ssh root@node1..5`). Node roles: `notes/eval/environment.md`.

| Step | Command |
|---|---|
| build (node0) | `scripts/eval/build/build.sh vanilla` · `… rc` · `… rc-eval` → `/opt/ceph-<build>` with `BUILDINFO` |
| runtime package list | `gen-runtime-deps.sh <build>` → `runtime-deps.txt` |
| prepare hosts (once, idempotent) | `prep-hosts.sh` (packages, user `ceph` 64045, wrappers, `rv-ceph@.service`) |
| copy a build | `push-build.sh <build>` (rsync + sha256 check against node0) |
| **create the primary** | `create-cluster.sh <A\|B> <build> [profile]` → prints the fsid; state in `node0:/etc/ceph/rv-eval.state` |
| fresh OSDs, same MONs | `redeploy-osds.sh --fsid <fsid> [--profile <p>]` |
| switch build (rolling) | `switch-build.sh --fsid <fsid> <build>` (refuses rc → vanilla) |
| change OSD options | `set-profile.sh --fsid <fsid> <profile>` (rolling restart) |
| smoke test | `smoke.sh --fsid <fsid>` → `results/eval/phase0/smoke-*.json` |
| tear down | `teardown.sh --fsid <fsid> [--partitions]` |
| second cluster (node5) | `secondary/create.sh [build]`, `secondary/teardown.sh --fsid <fsid>` |

- Every destructive script takes `--fsid` and checks it against the state file, the running cluster and every host's `ceph.conf` (`env.sh: check_fsid`).
- `/opt/ceph` on each node → the build in use. CLI tools are `/usr/local/bin/<tool>` → `rv-wrap` (on node5: `/usr/local/rv/bin`, off PATH, so node5's own `/usr/bin/ceph` and vstart are unchanged).
- Daemons: `systemctl {start,stop} rv-ceph@{mon,mgr,osd,mds,rgw,rbd-mirror,cephfs-mirror}.<id>`; `Restart=no`, so a killed daemon stays down until the harness starts it.
- Profiles (`profiles/*.conf`) are the `[osd]` lines of every host's local `ceph.conf`, with every `rv_*` option and `debug_asok_assert_abort = false` (RC_REPORT §8 rule 1). The policy file is `/etc/ceph/replicavault-policy.conf`, root:root 0644, parents checked (rule 5).
- Devices: config A = `sdb`, `sdc` + SSD partlabels `rv-db0/1` (50 GiB); config B = SSD partlabel `rv-flash` (100 GiB). Only `rv-*` partitions are ever created or deleted; sda1–3/sda99 are checked before and after.
