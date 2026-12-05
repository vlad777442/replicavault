# Eval environment (Phase 0)

> **Superseded 2026-12-04**: these d430 nodes are gone. The current nodes are in `environment.md`. Kept for the record.

Surveyed 2026-11-29 from node0. Emulab experiment **`vlad777-321020`** (`*.vlad777-321020.scidm.emulab.net`), six raw PCs, node type **d430** (Dell PowerEdge R430), image `emulab-ops//UBUNTU24-64-STD`.

**These six nodes are the only ones this phase may use (ground rule 1).** Earlier phases called node5 the vstart host; the old cephadm cluster (fsid `6836bfb8-cda7-11f1-8bd6-1418772668ab`, 5 MONs and 10 OSDs on node0–node4, only `.mgr` pool, 801 MiB used) was removed with `cephadm rm-cluster --zap-osds` on Vlad's instruction (2026-11-29).

**Experiment expiration: not known from the node.** The manifest still says `expires="2026-10-22T10:16:15Z"`, which has passed (so it was extended, and the manifest isn't updated). Vlad to confirm the current expiration (rule 12).

## Roles (CLAUDE.md names → this experiment; Vlad, 2026-11-29)

| CLAUDE.md | Node | 10 GbE | Role |
|---|---|---|---|
| n1 | node1 | 10.10.1.2 | OSD host; MON; MGR (active) |
| n2 | node2 | 10.10.1.3 | OSD host; MON; MGR (standby) |
| n3 | node3 | 10.10.1.4 | OSD host; MON |
| n4 | node4 | 10.10.1.5 | OSD host |
| n5 | **node0** | 10.10.1.1 | client, load generator, attack driver; **build host**; holds the primary's admin keyring |
| n6 | **node5** | 10.10.1.6 | the **second cluster** (B3 target): its own MON, MGR, 3 OSDs, RGW; its admin keyring stays on node5 |

**node5 is shared with the old vstart cluster** (`/data/zc`, 1 MON, 1 MGR, 6 OSDs, bound to 127.0.0.1; `/data` = sdb, 651 GB used). Vlad chose to **leave it running and untouched**. The second cluster uses only node5's **sdc** and free SSD space, binds on 10.10.1.6 with ports 7400–7900, and its CLI wrappers are kept off PATH (`/usr/local/rv/bin`) so node5's distro `/usr/bin/ceph` and the vstart scripts behave as before. **Consequence for B3:** node5's CPU, RAM and SSD are shared with six idle-but-running vstart OSDs. This affects B3's sync and restore timings only; it is stated in every B3 result.

Access: `ssh root@node1`–`node5` from node0 (keys work); `ssh vlad777@nodeN` and `ssh root@node0` do not. Scripts run on node0, as vlad777 with passwordless sudo.

## Hardware (identical on all six; checked on each)

| Item | Value |
|---|---|
| CPU | 2 × Intel Xeon E5-2630 v3 @ 2.40 GHz, 32 threads |
| RAM | 62 GiB (64 GB), 8 GiB swap on sda99 |
| OS | Ubuntu 24.04.4 LTS, kernel 6.8.0-138-generic |
| SSD | `sda`, INTEL SSDSC2BX200G4 (S3610), 186.3 GiB. **The OS boots from it**: sda1 EFI 256 MiB, sda2 BIOS boot, sda3 `/` 64 GiB (ext3), sda99 swap 8 GiB. **114.06 GiB unpartitioned** between sda3 and sda99 |
| HDD | `sdb`, `sdc`: Seagate ST1000NM0033 (Constellation ES.3), 931.5 GiB, 7200 rpm |
| NICs | Broadcom tg3 1 GbE `eno1` (control network, 155.98.36.x); Intel i350 (igb) ×4, not cabled; Intel X710 (i40e) ×4, **one port cabled at 10 Gb/s full duplex** (`enp6s0f1np1` on node0/1/3/5, `enp4s0f1np1` on node2/4) |
| Other | docker installed and running (left over from cephadm, idle) |

Disk serials (lsblk), for the record:

| Node | sda | sdb | sdc |
|---|---|---|---|
| node1 | BTHC523201R8200TGN | Z1W43M37 | Z1W440EE |
| node5 | BTHC523205CN200TGN | Z1W43MZS | Z1W449MB |
(others: `lsblk -d -o NAME,SERIAL` on each; recorded in each smoke result file)

### The two device configurations fit

- **Config A** (capacity tier): per OSD host, `sdb` and `sdc` as block devices, each with DB/WAL on its own 50 GiB SSD partition (`rv-db0`, `rv-db1`). 8 OSDs, 7.3 TiB raw.
- **Config B** (flash): per OSD host, one OSD on a 100 GiB SSD partition (`rv-flash`), DB colocated. 4 OSDs, 400 GiB raw. **Small:** with size 3, about 120 GiB usable at the 0.95 full ratio less the vault. Datasets on config B are sized to it.
- node0 (client): `sdb` is XFS `/build` (builds, ccache, logs); `sdc` and the SSD free space are unused.
- node5 (second cluster): `sdc` in three partitions (310, 310, ~311 GiB), one OSD each, DB/WAL on three 30 GiB SSD partitions (`rv-bkdb0..2`).

Partitions are found by GPT partlabel (`/dev/disk/by-partlabel/rv-*`), HDDs by `/dev/disk/by-id/ata-*`. Scripts delete only `rv-*` partitions and check that sda1–3 and sda99 are still there.

## Network

One 10 GbE link per node, all on 10.10.1.0/24. **Ceph's public and cluster networks therefore share one link** (CLAUDE.md asks for both on the X710 links; only one port is cabled). This differs from node5's single-host setup, where there was no network at all.

iperf3 (4 streams, 10 s) and ping (20 × 0.2 s), 2026-11-29:

| Pair | Bandwidth | RTT avg (min/max) |
|---|---|---|
| node1 → node2 | 9.41 Gb/s | 0.179 ms (0.170/0.203) |
| node2 → node3 | 9.41 Gb/s | 0.168 ms (0.139/0.205) |
| node3 → node4 | 9.41 Gb/s | 0.190 ms (0.143/0.408) |
| node4 → node1 | 9.41 Gb/s | 0.177 ms (0.173/0.191) |
| node1 → node5 | 9.41 Gb/s | 0.167 ms (0.134/0.217) |
| node0 ↔ node2, node3, node4, node5 (both directions, `-R`; 2026-11-30, 50 × 0.05 s ping) | 9.41 Gb/s each way | 0.162 / 0.128 / 0.189 / 0.141 ms |
| node0 ↔ node1 | not measured (node1 held for imaging); node1's links above are at line rate | |

## Clocks

chrony active on all six, synchronized by Emulab's NTP; offsets 0.04–0.12 ms, leap status normal (2026-11-29). No libfaketime in this phase.

## Builds

Built on node0 in `/build/src/ceph-<name>/build` (RelWithDebInfo, `WITH_RADOSGW=ON`, `WITH_TESTS=ON`, `WITH_PYTHON3=3.12`, dashboard frontend off, SPDK off, ccache), installed to `/opt/ceph-<name>` and rsynced to the other nodes. `/opt/ceph` on each node is a symlink to the build in use. `scripts/eval/build/build.sh`. Each install has a `BUILDINFO` with commit, tree and the sha256 of every binary.

| Build | Source | Commit / tree |
|---|---|---|
| vanilla | clean `git clone --depth 1 --branch v19.2.3 --recurse-submodules` | `c92aebb279828e9c3c1f5d24613efca272649e62` |
| rc | the same tree + `ceph-patch/rc/*.patch` (`git am --committer-date-is-author-date`, author identity) | **`e94457eae8cb995b98c94030932bf6cdcf91b2c1`, tree `8b8107afb7165005fac3ef8de197dcdeb3c6b27e`**: reproduces `e94457e` exactly |
| rc-eval | rc + approved ablation options | after Phase 1 approval |

- Installed by a staged `DESTDIR` install (sysconfdir stays `/etc`, so binaries read `/etc/ceph/ceph.conf`); 186 binaries in each `BUILDINFO`. `radosgw`, `rbd-mirror`, `cephfs-mirror` and `ceph_test_objectstore` present in both. Compressor and other plugins are in `/opt/ceph-<build>/lib/ceph` (the compiled-in plugin dir).
- Pushed to node1–node5 2026-11-30 (`push-build.sh`, sha256 checked against node0). Runtime packages: `scripts/eval/deploy/runtime-deps.txt` (111, from the build's `ldd`), installed by `prep-hosts.sh` on all six.
- **Unit tests on release rc: 42/42 pass** (`ceph_test_objectstore --gtest_filter='ObjectStore/RV*' --plugin-dir /opt/ceph-rc/lib/ceph`, 420 s, `results/eval/phase0/unittest-rc-RV-20261130T214302Z.gtest.txt.xz`). A first run with `--plugin-dir /opt/ceph-rc/lib` failed 2 compression tests on missing compressor plugins; kept as `.wrong-plugin-dir`.

## Differences from node5 (earlier phases)

- Release build (RelWithDebInfo), not Debug.
- Real devices: HDD block devices with DB/WAL on SSD partitions (config A), or an SSD partition (config B); node5 used file-backed block devices on XFS.
- Six hosts, CRUSH failure domain host, on 10 GbE; node5 was one host, failure domain osd.
- Daemons are systemd units (`rv-ceph@<type>.<id>`), running as user `ceph` (64045), not vstart processes.
- The policy file is at its compiled-in path `/etc/ceph/replicavault-policy.conf` (node5 used `/etc/replicavault/policy.conf`, since cephadm owned `/etc/ceph` there).
