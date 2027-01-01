# The dynamic-windows node

Recorded 2026-12-18. **This is not an evaluation node.** The six evaluation nodes (`*.vlad777-330408.*`) are never used in this phase.

## Node

| | |
|---|---|
| Emulab nickname | `node0.dyn.scidm-PG0` (experiment `dyn`), host `c220g2-011017` |
| OS, kernel | Ubuntu 24.04.5 LTS, 6.8.0-149-generic |
| CPU | 2 × Xeon E5-2660 v3, 20 cores, 40 threads |
| RAM | 157 GiB usable |
| Toolchain | g++ 13.3.0, cmake 3.28.3, ninja 1.11.1, Python 3.12.3 |
| Boot disk | `sda` |

## Disks

`lsblk -o NAME,SIZE,ROTA,MODEL,MOUNTPOINT`, after partitioning, with each partition's use:

```
NAME      SIZE ROTA MODEL            MOUNTPOINT
sda       1.1T    1 HUC101212CSS600             boot disk
├─sda1    256M    1                  /boot/efi
├─sda2      1M    1
├─sda3     64G    1                  /
├─sda4    250G    1                             dyn-osd3  block of osd.3
├─sda5    250G    1                             dyn-osd4  block of osd.4
├─sda6    250G    1                             dyn-osd5  block of osd.5
└─sda99     8G    1                  [SWAP]
sdb       1.1T    1 HUC101212CSS600
├─sdb1    250G    1                             dyn-osd0  block of osd.0
├─sdb2    250G    1                             dyn-osd1  block of osd.1
└─sdb3    250G    1                             dyn-osd2  block of osd.2
sdc     447.1G    0 INTEL SSDSC2BB48
├─sdc1    200G    0                  /data      dyn-data  source, build, cluster directory
└─sdc2–7   30G    0                             dyn-db0–5 DB of osd.0–5
```

- **Three OSDs share each HDD,** and all six DBs share one SSD. Timings here are for development only, never for the paper.
- `sda4–6` are in free space on the boot disk. The earlier partition table is saved in `/root/sda-gpt-before-dyn.bin`.
- SMART was healthy on all three disks. The SSD has a wear indicator of 90; its start values are in `results/dyn/smart-start-*.txt`.
- `/data` is in `/etc/fstab` with `nofail`.
- `/etc/udev/rules.d/90-rv-dyn.rules` gives the user the OSD and DB partitions after a reboot.

## Build

- **Source:** `/data/ceph`, v19.2.3 (`c92aebb`), plus `ceph-patch/rc/` (21) and `ceph-patch/eval/` (3) with `git am`. The result is exactly commit **`8fa1b4498c1d37530408bbc7c6e2891db2189c9b`**. The rc step alone gives `e94457e`, as recorded by the earlier phase.
- **Branch:** `replicavault-dyn`, at `8fa1b44`.
- **Options:** Debug, assertions on, `-DWITH_TESTS=ON -DWITH_RADOSGW=ON -DWITH_PYTHON3=3.12`, Ninja, ccache in `/data/ccache`. Full command and output: `/data/logs/build-8fa1b44.log`. It took 1,068 s.
- **Policy path compiled in:** the default, `/etc/ceph/replicavault-policy.conf`.
- `python3-prettytable` must be installed separately, or the `ceph` command fails.

## Cluster

- **fsid `9c9a0641-7fe2-4e72-ba18-2630f94e99ed` since 2026-12-31 18:34** (Vlad's OK the same day), for the reclaimer's scenarios: `6ab339f`, `rv_reclaim_names_first = true`, 60 s epochs, so not usable for the regression. The previous cluster's pools are gone; its directory, pool list and last policy file are in `/data/dyn-p5rp/`.
- **Before that, fsid `99106ec8-9ab7-446b-8a6d-bd7db877ba5d` from 2026-12-26** (fresh again, for the regression on `3b5dd4b`; Vlad's OK the same day). The previous cluster's pools are gone; its directory, logs, binaries, pool list and last policy file are in `/data/dyn-p4/`.
- **Before that, fsid `d0bead6a-990b-4f7c-ba84-b337b032a0d4` from 2026-12-21** (fresh cluster for the regression, same partitions and `make-cluster.sh`), also in `scripts/dyn/fsid`. Phases 0 to 3 ran on fsid `b3e26448-b9f4-4430-8fc2-f32dce2da1c9`; its directory, logs and binaries are kept in `/data/dyn-p3/`, with the policy file as it stood at the end of Phase 3 (`policy-end-phase3.conf`). The rc-eval binary in `/data/dyn/bin` was copied back from there, because `make-cluster.sh` copies whatever the build tree holds, and that tree now holds the dyn build. Every script sources `scripts/dyn/env.sh`, which refuses to run on another node and sets this fsid for `rv_require_cluster`.
- `scripts/dyn/make-cluster.sh` creates it in `/data/dyn`: 1 MON, 1 MGR, 6 OSDs, base port 45000, balancer off, pool `rvtest` (32 PGs, size 3, min_size 2).
- **Every OSD reports** `bluefs_db_rotational=0`, `bluestore_bdev_rotational=1`, `bluestore_allocation_from_file=1`.
- **Configuration:** the evaluation's profile `rv-full-wallep.conf`, so `rv_epoch_clock = wall`, `rv_epoch_seconds = 600`, a reclaim pass every 60 s.
- **Policy:** root:root 0644, `scripts/dyn/policy-base.conf` (fixed windows, `2h 2h 0`).

## Added for Phase 3 (2026-12-19)

- `/etc/ceph/rv-eval.state`: this cluster's fsid. The evaluation's `attack.py` refuses to run without it.
- The kernel modules `rbd` and `loop` are in use, and scripts write a block trace under `/sys/kernel/tracing/instances/rvdyn` while an attack runs.
- `/data/traces` (d03's trace files), `/data/dyn/owtools/owsparse`, `/data/dyn/master-4g.img` and `/data/dyn/raw-256m.img` (image contents).
- `scripts/dyn/set-epoch.sh 60` sets the scenarios' epoch length in `/data/dyn/ceph.conf`. It was 600 s until the first baseline.

- **State on 2026-12-26:** the cluster runs `3b5dd4b` (sha256 starts with b7109cfd718484a9) with `rv_epoch_seconds = 600`.
- **A cluster that has run with 60 s epochs can't run the regression again.** An earlier version of this file said to set the length back to 600 first; that was wrong. Epoch numbers never go back, so after 60 s epochs they continue from wall time / 60 (`epoch_min`, `BlueStore.cc:19515-19521` at `3b5dd4b`, **verified** on all six OSDs), and the regression's scripts compute with wall time / 600. It needs a fresh cluster. `regress.sh` now refuses to start otherwise.
- **Vlad said on 2026-12-24 that "it" is extended to 2026-12-31,** taken to be this node's experiment.

## Phase 5 cluster (2026-12-27 to 2026-12-29)

- Experiment `vlad777-332410`, six c220g2, node0 `c220g2-011302`, expires 2027-01-03 22:11. Details: `notes/dyn/phase5-protocol.md`. Not the evaluation cluster.
- Written to: node0 `sdb` (`/build`), `sdc` of node1 to node4. Installed on node0 to node4: `/opt/ceph-rc-eval`, `/opt/ceph-dyn`, the `ceph` user, runtime packages. node5 untouched.
- Last cluster on it: fsid `b43a3604-5b79-44b2-bfe8-c27c1dbaa62d` (`3b5dd4b`, no periodic passes). Raw results on node0 in `/build/p5`; d01's disk scans (about 340 MB, trial 2.4 GB) are only there and not in the repository.
- **2026-12-29, for the pass-cost measurements:** cluster `b43a3604-…` torn down (its results are in the repository). A smoke cluster, `8b781a9b-4e4b-4fd9-9797-7fe9a415e357`, was made and torn down too. Now: fsid `0dac68ee-a1df-4998-8b61-4db96d635084` (`3b5dd4b`, unmodified; 24 h windows, 120 s epochs, no periodic passes), pools `ret100k` and `ret1m` made for the measurement and deleted. `bpftrace` 0.20.2 installed on node1 to node4; `/root/rvscan` there is the offline reader.
