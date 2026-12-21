# Eval environment (Phase 0)

Surveyed 2026-12-04 from node0. CloudLab Wisconsin experiment **`vlad777-330408`** (`*.vlad777-330408.scidm-pg0.wisc.cloudlab.us`), six bare-metal **c220g2** nodes. They replace the d430 nodes of 2026-11-29 (`environment-d430-2026-11-29.md`); nothing was carried over from those except the scripts in this repository.

**These six nodes are the only ones this phase may use (ground rule 1).** "node5" in earlier phases' notes is a different machine (the old vstart host). This experiment's node5 is a fresh node.

**Experiment expiration: 2026-12-25 11:00** (Vlad, 2026-12-18; time zone as CloudLab shows it). Extended from 2026-12-11 and ~2026-12-18. Warn on 2026-12-23 (rule 12). The node manifest still shows the original expiry, but **`geni-get status` on node0 shows the live one** (`geni_expires`): 2026-12-25 10:09:36 for all six nodes, read 2026-12-21, so not extended as of then (the field gives no time zone; 11:00 CST is the same hour if it is Mountain time). Update this line when it changes.

## Roles

| CLAUDE.md | Node | 10 GbE | Role |
|---|---|---|---|
| n1 | node1 | 10.10.1.2 | OSD host; MON; MGR (active) |
| n2 | node2 | 10.10.1.3 | OSD host; MON; MGR (standby) |
| n3 | node3 | 10.10.1.4 | OSD host; MON |
| n4 | node4 | 10.10.1.5 | OSD host |
| n5 | **node0** | 10.10.1.1 | client, load generator, attack driver; build host; holds the primary's admin keyring |
| n6 | **node5** | 10.10.1.6 | the second cluster (B3 target); its admin keyring stays on node5 |

Access: `ssh root@node1`–`node5` from node0 (not as vlad777); sudo on node0.

## Hardware (checked on all six)

| Item | Value |
|---|---|
| CPU | 2 × Xeon E5-2660 v3 @ 2.60 GHz, 40 threads |
| RAM | 157 GiB usable (160 GB) |
| OS | Ubuntu 24.04, kernel 6.8.0-149-generic |
| `sda` | HGST HUC101212CSS600, 1.2 TB 10K SAS HDD. **The OS boots from it**: sda1 EFI, sda2 BIOS boot, sda3 `/` 64 GiB, sda99 swap 8 GiB; 1045 GiB was unpartitioned |
| `sdb` | the same HDD model, was empty |
| `sdc` | Intel SSDSC2BB480G4 (DC S3500 480 GB), 447 GiB, was empty |
| 10 GbE | X520 dual-port, **one port linked per node**: enp6s0f0 on node0/1, enp6s0f1 on node2–5 |

SSD wear at the start of the phase, before any write: `results/eval/phase0/smart-start-*.txt` (Media_Wearout_Indicator 91, 92, 97, 99, 91, 97 on node0–node5; no reallocated sectors).

## Disk layout (`scripts/eval/deploy/prep-disks.sh`, done 2026-12-04)

Fixed for the whole phase: both configs use the same partitions, so switching configs does not undo the SSD's preconditioning. Deployment never discards (TRIMs) a device, for the same reason.

| | sda free space | sdb | sdc (SSD) |
|---|---|---|---|
| node1–4 | `rv-hdd1` 1000 GiB | `rv-hdd0` 1000 GiB | `rv-mon` 20, `rv-db0` 60, `rv-db1` 60, `rv-flash` 300 GiB |
| node5 | `rv-bk2`, `rv-bk3` 500 GiB each | `rv-bk0`, `rv-bk1` 500 GiB each | `rv-mon` 20, `rv-bkdb0`–`3` 60 GiB each |
| node0 | unused | XFS `/build` (sources, ccache, logs) | unused |

- **Config A:** `rv-hdd0` + `rv-db0` and `rv-hdd1` + `rv-db1` per host: 8 OSDs. **Config B:** `rv-flash` per host: 4 OSDs.
- **One HDD OSD per host shares its spindle with the OS.** The MON store is on the SSD (`rv-mon`, ext4 at `/var/lib/ceph/mon`), so monitor syncs do not compete with that OSD. Daemon logs and the OS itself still do. This is the same for every system compared.
- The SSDs are **not preconditioned yet**. That is needed before any config B measurement (rule 13).
- The GPT of sda before the change is saved on each host as `/root/sda-gpt-before-rv.bin`.

## Network

**Ceph's public and cluster networks share one 10 GbE link.** CLAUDE.md asks for one port each, but only one port per node is linked in this experiment. Vlad chose to start on the single link (2026-12-04). It is a limitation to state in the paper.

iperf3 (4 streams) and ping (50 × 0.05 s), 2026-12-04: node1→2, 2→3, 3→4, 4→1, 1→5, and node0 to and from each of node1–5: 9.41–9.42 Gb/s; average RTT 0.144–0.185 ms.

## Clocks

chrony active on all six. node4's clock was still slewing after boot (0.25 s off); stepped with `chronyc makestep` 2026-12-04, then within 1 µs. The others were within 0.1 ms.

## Builds

On node0 in `/build/src/ceph-<name>` with `scripts/eval/build/build.sh` (RelWithDebInfo, RADOSGW and tests on), installed to `/opt/ceph-<name>`.

| Build | Source | Commit / tree |
|---|---|---|
| vanilla | clean clone of v19.2.3 | `c92aebb279828e9c3c1f5d24613efca272649e62` |
| rc | the same tree + `ceph-patch/rc/*.patch` | `e94457eae8cb995b98c94030932bf6cdcf91b2c1`, tree `8b8107afb7165005fac3ef8de197dcdeb3c6b27e`: reproduces `e94457e` |
| rc-eval | rc + approved ablation options | after Phase 1 approval |

- Install: `/opt/ceph-<build>` on every node (0.9 GB each; debug info stripped from the installed copies, symbols kept; unstripped binaries in `/build/src/ceph-<build>/build`). Hashes checked on every node (`push-build.sh`).
- `ceph_test_objectstore` RV tests on the release rc build: **42/42 pass** (`results/eval/phase0/unittest-rc-RV-20261204T223731Z.gtest.txt.xz`).
- Object classes: the build's default `osd_class_dir` is relative, so every `ceph.conf` sets `osd_class_dir = /opt/ceph/lib/rados-classes`.

## Phase 0 smoke tests (2026-12-04), all pass

**The five JSON result files were lost** when the working copy at `/users/vlad777/research/replicavault` disappeared (2026-12-04 18:04, before they were pushed). What survives in `results/eval/phase0/`: the summary lines of every run (`chain-1-*.log`, `chain-2-*.log`, `smoke-A-rc-*.summary.txt`) and the full trace of the first run. The scripts and notes were rebuilt from the session transcript.

Each run checked: HEALTH_OK, one delete vaulted on primary and retainer (on vanilla: not vaulted), one pool deletion retired on every holder (on vanilla: none), and device types as expected.

| Config | Build | rados write / seq read, MB/s | RBD 4 KiB randwrite, IOPS |
|---|---|---|---|
| A | rc | 269 / 753 | 1506 |
| A | vanilla | 257 / 681 | 1509 |
| A | rc, after switch from vanilla and OSD redeploy | 285 / 534 | 1371 |
| B | rc | 444 / 1094 | 9245 |
| B | vanilla | 426 / 1105 | 9457 |

Single 30 s runs on un-preconditioned SSDs: **they show that the setup works and are not results.** In the two B runs `osd_metadata.ok` (`meta` in the logs) is false only because the script expected a `bluefs_db_rotational` value; Ceph does not report one when the DB shares the OSD's device. The script is fixed.

Also exercised: `teardown.sh`, `switch-build.sh` (vanilla → rc rolling), `set-profile.sh`, `redeploy-osds.sh`, `secondary/create.sh`. Not exercised: `secondary/teardown.sh`.

Current clusters: the primary in config A on rc, profile rv-full; the second cluster on node5, vanilla, 4 OSDs. Fsids: `/etc/ceph/rv-eval.state` on node0 and `/etc/ceph/rv-eval-secondary.state` on node5. Daemon units are not enabled at boot: after a reboot, start them by hand (`systemctl start rv-ceph@...`).

## OSD device paths: stable by-id links, not by-partlabel (2026-12-05)

On node1, `/dev/disk/by-partlabel/rv-hdd1` disappeared while osd.7 was running on it; on node3, `rv-hdd0` did too. The GPT names were intact (`sgdisk -i`), but udev had dropped the links. **Cause:** the partitions' contents matched two signatures. `wipefs -n /dev/sda4` showed `ceph_bluestore` at 0 and `xfs_external_log` at 0x2b000: guest XFS log bytes, from the first `wl.py` version's XFS images, stored by BlueStore at that offset. udev's blkid probe is then ambiguous and imports nothing, partition name included. On the next re-probe (a change event after the OSD closes the device) the by-partlabel and by-partuuid links vanish. Any client data can do this, so an OSD restart could have failed to find its device.

Fix (deployment scripts only): `scripts/eval/deploy/files/rv-part`, installed in `/usr/local/sbin` on node0–node5. It reads GPT names with `sfdisk` and returns the partition's `/dev/disk/by-id/wwn-…-partN` link, which udev builds from the disk serial and partition number, not from blkid. `lib-osd.sh`, `teardown.sh` (now wipes every OSD partition by GPT name), `secondary/create.sh` and `secondary/teardown.sh` use it. node5's running OSDs were relinked to the by-id paths (each checked to resolve to the same device first). The primary was redeployed with them.

## The primary, redeployed 2026-12-05 05:13 UTC

fsid `722360c5-9355-4f0c-9ed7-1da254bf80a0`, config A, **build vanilla** (profile vanilla), for B0 and the attack driver's validation. The previous primary (`183e4885…`, rc-eval) was torn down with every test pool, RGW and CephFS. node5's mirrored test pools `v1test` and `b3s` were deleted, and its `/etc/ceph/primary` keys removed, since they belonged to the old cluster.

## Disk image (node1)

**Not taken yet.** Prepared 2026-12-21 20:45Z: primary cluster torn down, so node1 has no Ceph daemon, keyring, `ceph.conf` or device mapping. The image (root partition, 8.4 GB used) holds the packages, `/opt/ceph-{vanilla,rc,rc-eval}` (each BUILDINFO equal to node0's), the `rv-*` tools and `rv-ceph@.service`. It does not hold the source and build trees (`/build` on node0) or this repository. `/etc/fstab` mounts `rv-mon` with `nofail`, so a node without that partition still boots; run `prep-disks.sh` there first.

Imaging reboots node1 and runs CloudLab's `prepare`, which deletes `/root/.ssh` and top-level files in `/var/log`. node1's Ceph logs (2.1 GB, checksums verified), `fstab` and `authorized_keys` are copied to `node0:/build/vlad777/node-logs/node1-20261221/`. After the reboot, check root ssh from node0, `/etc/fstab`'s `rv-mon` line and mount, and the partition names. Image name: record here.
