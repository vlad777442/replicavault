# Environment inventory (Phase 0)

Host: `node5-link-1` (CloudLab; 10.10.1.6, public 155.98.36.138). Surveyed 2026-09-25.

## Host

| Item | Value |
|---|---|
| OS | Ubuntu 24.04, kernel 6.8.0-138-generic |
| Cores / RAM | 32 cores, 62 GiB RAM, 8 GiB swap |
| Disk | `/` (sda3) 63 GiB (54 GiB free). `/dev/sdb` 932 GiB XFS, label `rvdata`, mounted at `/data` (fstab, `nofail`). Formatted for the pilot on 2026-09-25 with Vlad's OK. `/dev/sdc` untouched. |
| Toolchain | g++ 13.3.0, cmake 3.28.3, ninja, Python 3.12.3 |

## Ceph source and build

| Item | Value |
|---|---|
| Source | `/data/ceph`, cloned `--depth 1` at tag `v19.2.3` |
| Commit | `c92aebb279828e9c3c1f5d24613efca272649e62` (same as installed `ceph-common` 19.2.3) |
| Branch | `replicavault-pilot` |
| Build dir | `/data/ceph/build` (Ninja) |
| Build type | `Debug` |
| cmake flags | `./do_cmake.sh -DCMAKE_BUILD_TYPE=Debug -DWITH_PYTHON3=3.12 -DWITH_RADOSGW=OFF -DWITH_MGR_DASHBOARD_FRONTEND=OFF -DWITH_TESTS=OFF -DWITH_MANPAGE=OFF -DWITH_SPDK=OFF -G Ninja`. `-DWITH_PYTHON3=3.12` is needed because `do_cmake.sh` picks 3.10 on this OS. |
| Build command | `ninja -j 28 vstart-base ceph-objectstore-tool` (log: `/data/build.log`) |
| Dependencies | `sudo ./install-deps.sh` (log: `/data/install-deps.log`), exit 0 |
| Full build time | 10 min 9 s wall (`ninja -j 28 vstart-base ceph-objectstore-tool`), plus `ceph-bluestore-tool` built separately |
| Incremental `ceph-osd` rebuild | 59 s after touching `src/osd/ReplicatedBackend.cc` (`ninja -j 28 ceph-osd`) |
| Untracked build artifact | `src/qatzip` (created by the `qatlib_ext` build step). Harmless; don't commit it. |

## Other cluster on the network (do not touch)

`/etc/ceph/ceph.conf` on this host points to a separate cephadm cluster: fsid `e9577c99-b822-11f1-8fa0-141877582589`, mon on `node0` (10.10.1.1). This is **not** the pilot cluster. Never run commands against it: no `sudo ceph`, no `ssh root@node0`, no `ceph orch`. Pilot scripts must always pass `-c /data/ceph/build/ceph.conf` explicitly, or run from `/data/ceph/build`.

## vstart cluster (the pilot cluster)

| Item | Value |
|---|---|
| **fsid** | **`224f2f2c-33fd-48ea-9d19-61f5c2df962f`**. Check this before every destructive command. |
| Started with | `cd /data/ceph/build && MON=1 MGR=1 OSD=5 MDS=0 RGW=0 NFS=0 ../src/vstart.sh --new -x --localhost --bluestore --without-dashboard` (log: `/data/vstart.log`) |
| Daemons | 1 MON (`a`), 1 MGR (`x`), 5 OSDs (`osd.0`–`osd.4`), all on host `node5`. No MDS or RGW. |
| Object store | BlueStore. `osd metadata 0`: `osd_objectstore=bluestore`. File-backed: `dev/osdN/block`, 100 GiB sparse, plus 1 GiB DB and 1 GiB WAL files. |
| CRUSH | `replicated_rule` = `take default; choose_firstn 0 type osd; emit`, so replicas go to distinct OSDs on the single host (`osd_crush_chooseleaf_type = 0`). |
| Config / keyring | `/data/ceph/build/ceph.conf`, `/data/ceph/build/keyring`. Always set `CEPH_CONF=/data/ceph/build/ceph.conf`. **Do not delete `/etc/ceph/ceph.conf`**, even though vstart warns about it: it belongs to the node0 cluster client. |
| Logs / pids | `out/osd.N.log`, `out/osd.N.pid` (under `/data/ceph/build`) |
| Test pool | `rvtest`, pool id 1: replicated, size 3, min_size 2, pg_num/pgp_num 32, `autoscale_mode off`, application `rados` |

### Bring-up problem (worked around)

`vstart.sh` failed `--mkfs` for osd.2 and osd.3: `handle_auth_bad_method ... failed to fetch mon config`, run right after `osd new`. That looks like a timing race; osd.4 hit the same message and succeeded. Their IDs and keys were already registered with the monitor. Fix: rerun the logged mkfs command with the same `--key`/`--osd-uuid`, write `dev/osdN/keyring` (`[osd.N]\n key = <secret>`), then start the OSD. After that all 5 OSDs were up and 32/32 PGs `active+clean`. If `vstart.sh --new` is ever rerun, check `ceph osd tree` for down OSDs.

### Kill / restart a single OSD (verified 2026-09-25)

```sh
cd /data/ceph/build; export CEPH_CONF=$PWD/ceph.conf
kill -9 $(cat out/osd.N.pid)          # crash-style kill; MON marks it down in ~2 s
bin/ceph-osd -i N -c ceph.conf        # restart; daemonizes, rewrites out/osd.N.pid
```

Test run: wrote 4 MiB object `probe` (acting `[1,3,0]`, PG 1.15), killed osd.1 (the primary) with SIGKILL, and restarted it. It was marked down after 2 s and all 32 PGs were `active+clean` 17 s after the kill. Read-back was byte-identical.

Stop the whole cluster: `../src/stop.sh`. Restart it without wiping: `../src/vstart.sh` without `--new`. Not yet exercised.

## Zero-copy pilot cluster, recreated 2026-10-03 with DB and WAL on SSD — the default for all scripts

Vlad chose option A (`notes/zc/step1.md`, "Decision for Vlad"). The first zc cluster (fsid `b0729c2b-…`) was stopped and its directory wiped. It held only a smoke run.

| Item | Value |
|---|---|
| **fsid** | **`4c038ade-03a5-4bcd-8d8e-37b8e7c13ab3`** (default `RV_EXPECTED_FSID` in `scripts/lib.sh`) |
| Directory | `/data/zc`, as below; same start command (log `/data/vstart-zc2.log`). No mkfs race this time. |
| **DB / WAL** | `/ssd-zc/osdN/block.db.file` (1 GiB) and `block.wal.file` (1000 MiB), on the root SSD `sda` (Intel SSDSC2BX20). `/data/zc/dev/osdN/block.db` and `block.wal` are symlinks to them. Block data stays on HDD `sdb` (`/data/zc/dev/osdN/block`). |
| How | vstart creates the files under `dev/`. Then, per OSD: stop it, move the two files to `/ssd-zc/osdN/`, re-point the symlinks, restart it. BlueStore detects the non-rotational DB at mount and switches to allocation-from-file (`commit_to_null_manager`, `BlueStore.cc:7799–7803`). |
| Verified | `ceph osd metadata`, all 5 OSDs: `bluefs_db_rotational 0`, `bluefs_wal_rotational 0`, `bluestore_bdev_rotational 1`, `bluestore_allocation_from_file 1`. A SIGKILL and restart of osd.0 logged `_init_alloc::NCB::restore_allocator() failed! Run Full Recovery from ONodes` and `read_allocation_from_drive_on_startup … Allocation Recovery was completed in 0.009158 seconds, extent_count=83`. The onode-walk rebuild runs after every unclean shutdown. |
| Pool | `rvtest`: size 3, min_size 2, 32 PGs, autoscale off |
| OSD build | p2 F1 (`05289b5`); smoke passes (`results/zc/smoke-20261003T211114.json`) |

Earlier version of this section (superseded):

## Zero-copy pilot cluster (from 2026-10-03), first version

| Item | Value |
|---|---|
| **fsid** | **`b0729c2b-8a21-481d-bec4-7655b87b5a9d`** (default `RV_EXPECTED_FSID` in `scripts/lib.sh`) |
| Directory | `/data/zc` (default `CEPH_BUILD` in `scripts/lib.sh`): `ceph.conf`, `keyring`, `dev/`, `out/`, `asok/` |
| Binaries | `/data/zc/bin`: symlinks to `/data/ceph/build/bin/*`, except `ceph-osd`, which is a real copy installed by `scripts/use-build.sh` from `ceph-osd.{vanilla,rv,p2,…}` in the same directory. Rebuilding never changes a running OSD's binary. `/data/zc/lib` → `/data/ceph/build/lib`. |
| Started with | `cd /data/ceph/build && VSTART_DEST=/data/zc CEPH_BIN=/data/zc/bin CEPH_LIB=/data/zc/lib CEPH_PORT=44000 MON=1 MGR=1 OSD=5 MDS=0 RGW=0 NFS=0 ../src/vstart.sh --new -x --localhost --bluestore --without-dashboard` (log `/data/vstart-zc.log`) |
| mkfs race | Hit osd.2 and osd.3 again; fixed by hand as before (mkfs with the logged key and uuid, write `dev/osdN/keyring`, start). |
| Daemons | 1 MON, 1 MGR, 5 BlueStore OSDs (file-backed), CRUSH failure domain osd |
| Pool | `rvtest`: size 3, min_size 2, 32 PGs, autoscale off |
| First OSD build | p2 F1 (`05289b5`); smoke passes (`results/zc/smoke-20261003T194747.json`) |

**The pilot / phase 2 Debug cluster** (`/data/ceph/build`, fsid `224f2f2c-…`) and the **release cluster** (`/data/ceph/build-rel`, fsid `e6e34e84-…`) are left as they are, for reference. Nothing is run on the Debug one.

**Debug build** (`/data/ceph/build`) reconfigured with `-DWITH_TESTS=ON` on 2026-10-03. `ninja ceph_test_objectstore` took 260 s (418 test cases across the memstore, bluestore and kstore instances). `bin/ceph-osd` is unchanged by the reconfigure (same sha256).

## PG-destruction phase node0 (surveyed 2026-10-22) — NOT usable as set up; superseded by node5 below

Host: `node0-link-1` (CloudLab; 10.10.1.1, public 155.98.36.83). Repository cloned at `/users/vlad777/research/replicavault`.

| Item | Value |
|---|---|
| OS | Ubuntu 24.04.4 LTS, kernel 6.8.0-138-generic |
| Cores / RAM | 32 cores, 62 GiB RAM, 7 GiB swap |
| Toolchain | g++ 13.3.0, Python 3.12.3. **No `cmake`, no `ninja`** (install-deps not run). |
| Ceph on host | Package `cephadm 19.2.3-0ubuntu0.24.04.3` only; no `ceph-common`, no `ceph` CLI on the host. No Ceph source tree, no `/data`, no `/ssd-zc`. |

Disks (`lsblk -o NAME,SIZE,ROTA,MOUNTPOINT,MODEL`):

| Disk | Size | ROTA | Model | Use |
|---|---|---|---|---|
| `sda` | 186.3 GiB | 0 | Intel SSDSC2BX20 | `sda1` 256 MiB `/boot/efi`; `sda3` 64 GiB `/` (51 GiB free); `sda99` 8 GiB swap; ~114 GiB unpartitioned |
| `sdb` | 931.5 GiB | 1 | Seagate ST1000NM0033 | whole disk is an LVM `osd-block` volume of the cephadm cluster |
| `sdc` | 931.5 GiB | 1 | Seagate ST1000NM0033 | whole disk is an LVM `osd-block` volume of the cephadm cluster |

**What is set up here is a cephadm cluster, not a vstart source build.** fsid `6836bfb8-cda7-11f1-8bd6-1418772668ab`, image `quay.io/ceph/ceph:v19`; 5 MONs (node0–node4), MGR active on node0, 10 HDD OSDs (2 per host on node0–node4), `/etc/ceph/ceph.conf` + admin keyring on node0; Vlad says node5 is its client. This is a different cluster from the earlier "other cluster" (fsid `e9577c99-…`). Ground rule 1 applies: never run commands against it. Phase 0 stopped at step 2; see `notes/log.md` 2026-10-22.

## PG-destruction phase dev node: node5 (from 2026-10-22) — the default for all scripts

Vlad: "node5 is client" of the node0–node4 cephadm cluster; root ssh to every node. The vstart dev
cluster, the Ceph source and builds are on node5. **The canonical git working copy is node0's**
`/users/vlad777/research/replicavault` (from 2026-10-27; edits and commits happen there). node5's
`/users/vlad777/research/replicavault` (owner vlad777) is the run copy: `scripts/` and `notes/` are
rsynced node0 → node5 before a run, and new `results/` files are rsynced node5 → node0 to commit.
Do not commit on node5.

| Item | Value |
|---|---|
| OS | Ubuntu 24.04.4 LTS, kernel 6.8.0-138-generic |
| Cores / RAM | 32 cores, 62 GiB RAM, 8 GiB swap |
| Toolchain | gcc/g++ 13.3.0, cmake 3.28.3, ninja 1.11.1, Python 3.12.3 (install-deps.sh run 2026-10-22) |
| Ceph packages | `ceph-common` 19.2.3; `/etc/ceph/ceph.conf` points at the node0 cephadm cluster (fsid `6836bfb8-…`). **Never use it; never delete it.** Every script passes `-c /data/zc/ceph.conf`. |

Disks (`lsblk -o NAME,SIZE,ROTA,MODEL,MOUNTPOINT`):

| Disk | Size | ROTA | Model | Use |
|---|---|---|---|---|
| `sda` | 186.3 GiB | 0 | Intel SSDSC2BX20 | `/boot/efi`; `sda3` 64 GiB `/` (55 GiB free); 8 GiB swap. `/ssd-zc/osdN` (DB + WAL files) lives on `/` |
| `sdb` | 931.5 GiB | 1 | Seagate ST1000NM0033 | XFS label `rvdata`, `/data` (fstab `LABEL=rvdata /data xfs defaults,nofail 0 0`); formatted 2026-10-22 with Vlad's approval |
| `sdc` | 931.5 GiB | 1 | Seagate ST1000NM0033 | unused, untouched |

### Source and builds

- `/data/ceph`: `git clone --depth 1 -b v19.2.3` (`c92aebb`); branch `replicavault-zc` = v19.2.3 +
  `git am --committer-date-is-author-date ceph-patch/zc/*.patch` → HEAD `33b89ae8660c…`, tree
  `c48c40ce…` — identical to the earlier node's `33b89ae`.
- Configure (19 s): `./do_cmake.sh -DCMAKE_BUILD_TYPE=Debug -DWITH_PYTHON3=3.12 -DENABLE_GIT_VERSION=OFF
  -DWITH_RADOSGW=ON -DWITH_MGR_DASHBOARD_FRONTEND=OFF -DWITH_TESTS=ON -DWITH_MANPAGE=OFF -DWITH_SPDK=OFF -G Ninja`.
- Build times: `vstart-base ceph-objectstore-tool ceph-bluestore-tool ceph-kvstore-tool rbd cython_rbd
  ceph_test_objectstore` 921 s; RGW (`radosgw radosgw-admin`) +503 s (kept); `ceph-osd` rebuild for
  zccopy 268 s, vanilla 143 s, back to zc 139 s. Build dir 22 GiB.
- `ceph-osd` builds (`/data/ceph/build/bin`, copied to `/data/zc/bin`): `ceph-osd.zc` sha256
  `450d18a4bcc4c9d8`, `ceph-osd.zccopy` `4349c6bd2a1dbc0c`, `ceph-osd.vanilla` `ed7f38952385b609`.
  Debug builds are not byte-reproducible: a rebuild of zc gave a different sha; the saved one is installed.
- `ceph_test_objectstore --gtest_filter='ObjectStore/RVMoveTest.*'`: 7/7 passed, 64 s
  (`/data/pgd-ostest/rvmove-zc.out`).

### vstart cluster, recreated 2026-10-29 (g06) — the current one

- **fsid `649c7dbd-9a72-4230-b833-a0afdc807b65`** (`RV_EXPECTED_FSID` default in `scripts/lib.sh`).
- Why: osd.1 of the 2026-10-22 cluster no longer booted after a scenario trap `rm -rf`ed a live
  FuseStore mount (`notes/log.md` 2026-10-29). Vlad chose to recreate.
- Old cluster kept, not deleted: `/data/zc.old-0834e292` and `/ssd-zc.old-0834e292` (its
  `dev/osdN/block.{db,wal}` symlinks still name `/ssd-zc/...`, so it does not start as is). osd.1's
  damaged store is in there; evidence in `/data/pgd-logs/g06/osd1-evidence/`.
- Same layout as below (`scripts/make-zc-cluster.sh`: 1 MON, 1 MGR, 6 OSDs, file-backed block on
  `/data`, DB and WAL on the SSD in `/ssd-zc/osdN`, port 44000, pool `rvtest`), except:
  - **DB 6 GiB per OSD** (was 1 GiB): grown on the SSD with `ceph-bluestore-tool bluefs-bdev-expand`
    (vstart hard-codes 1 GiB, `src/vstart.sh:876`). `bluefs_db_size=6442450944` on all 6. WAL 1000 MiB.
    Sparse files; worst case 6 × 7 GiB = 42 GiB on `/` (52 GiB free). 8 GiB would leave ~6 GiB on `/`;
    sda also has ~114 GiB unpartitioned, which I did not touch.
  - **mgr modules load**: the build tree now has `libcephfs` and the `cephfs` Python binding
    (`ninja cephfs cython_cephfs`, 20 steps, OSD inputs unchanged). Before, `mgr_module.py`'s
    `import cephfs` found the distro binding and `/lib/x86_64-linux-gnu/libcephfs.so.2`, which lacks
    `CommonSafeTimer<std::mutex>::cancel_event`, so 12 modules (crash among them) failed. Now: 0
    ImportErrors, `crash` on, **HEALTH_OK** (no BLUEFS_SPILLOVER, no MGR_MODULE_DEPENDENCY).
  - **Side effect, found 2026-10-30:** the mgr **balancer** now loads too and was active (upmap),
    which it never was on the old cluster (it failed to load there). It executed 18 plans from
    2026-10-29 15:43 to 2026-10-30 16:10. **Turned off 2026-10-30 16:14** (`ceph balancer off`, its
    `pg_upmap_items` for 2.5 and 2.11 removed), so placement is plain CRUSH, as in every earlier
    phase. Keep it off for scenario runs (`notes/pgd/stray-retention.md`, balancer note).
- vstart's mkfs race again hit osd.3 and osd.4; fixed as below (rerun the logged mkfs, start, then
  `make-zc-cluster.sh --after-vstart`). The script's `source lib.sh` failed after its `cd $SRC` when
  run with a relative `$0`; fixed.
- `/data/zc/bin/ceph-osd.{vanilla,pgd,zc,zccopy}` are byte-identical to the old cluster's
  (`cmp`); `ceph-osd.pgd.commit` = 83219fc copied over.
- 2026-10-30: `ceph-osd.pgd` is now `01d1398` (stray retention; sha256 `22d2268d11de8897`); the
  `83219fc` binary is kept as `ceph-osd.pgd-83219fc` (`use-build.sh pgd-83219fc`).

### Previous vstart cluster (created 2026-10-22 by `scripts/make-zc-cluster.sh`)

- fsid `0834e292-d097-4128-8719-ef9d6a5031f1` (retired 2026-10-29; see above).
- `/data/zc` (conf `/data/zc/ceph.conf`), port 44000; 1 MON, 1 MGR, **6 OSDs**, ~100 GiB file-backed
  block each on `/data` (HDD); DB and WAL files in `/ssd-zc/osdN` on the SSD, symlinked from
  `/data/zc/dev/osdN/block.{db,wal}`. CRUSH failure domain osd (single host).
- Every OSD: `bluefs_db_rotational=0`, `bluefs_wal_rotational=0`, `bluestore_bdev_rotational=1`,
  `bluestore_allocation_from_file=1`. Checked after a SIGKILL of osd.0: "Run Full Recovery from
  ONodes" and "Allocation Recovery was completed in 0.0135 seconds".
- Pools: `rvtest` (32 PGs, size 3, min_size 2); `rvrbd` (32 PGs, size 3, rbd) made by k02.
- Run scripts as vlad777 (`runuser -l vlad777 -c …` from root).

### Differences from the earlier node

1. vstart's `--mkfs` hit the auth race on 3 of 6 OSDs (osd.2, 4, 5: "handle_auth_bad_method … failed
   to fetch mon config"). Fixed by rerunning their logged mkfs commands and starting them; then
   `make-zc-cluster.sh --after-vstart`.
2. 6 OSDs instead of 5; RGW and tests built; Debug `ceph-osd` hashes differ from the earlier node's.
3. Delete timing is like the earlier node's: c01's 16 deletes complete in ~15 ms (earlier node 17–26 ms,
   `results/zc/c01s-crash-under-deletes-20261005T212403.json`). With `--max-delay 0.04` none of the
   5 baseline kills landed mid-batch (earlier node: 2 of 10 did). See `notes/log.md` 2026-10-22.

## Overwrite-retention spike, Phase 0 (checked 2026-11-08)

No change to the cluster or the builds. Same node5 cluster, **fsid `649c7dbd-9a72-4230-b833-a0afdc807b65`**.
- **Cluster.** 1 MON, 1 MGR, 6 OSDs up and in; 465/465 PGs active+clean. HEALTH_WARN only for the 12 size-1 fill pools (g07, z01) left by the PGD regression.
- **OSD metadata (all 6):** `bluefs_db_rotational 0`, `bluefs_wal_rotational 0`, `bluestore_bdev_rotational 1`, `bluestore_allocation_from_file 1`.
- **Binary.** Running `bin/ceph-osd` = `bin/ceph-osd.pgd`, sha256 `22d2268d11de8897`, commit `01d1398f30b9…` (`ceph-osd.pgd.commit`). This matches PGD_REPORT; all 6 OSD processes run `/data/zc/bin/ceph-osd`.
- **Source.** `/data/ceph` is on `replicavault-pgd` at `01d1398`, with tag `v19.2.3` present. Only `src/qatzip` is untracked.
- **Space** (matters: retained extents accumulate in this spike):
  - `ceph osd df`: 395 GiB used of 636 GiB (62 %); osd.3 and osd.4 at 78 %, osd.5 at 70 %, osd.0–2 at 45–54 %;
  - `/data` (sdb): 140 GiB free of 932 GiB (85 % used);
  - `/` (sda3): 46 GiB free; `/ssd-zc` uses 5.6 GiB (42 GiB apparent, sparse).
- **SSD-class path: option (b) chosen** (`bluestore_prefer_deferred_size_hdd=0` on the HDD OSDs). Every latency number taken this way is labelled "path share only".
  - Option (a) is possible: sda has **114 GiB unpartitioned** (64.3–178 GiB).
  - But it needs a new partition on the root SSD and one or two new OSDs in a separate CRUSH root. That is a host change I have not been authorised to make; Vlad's call.
- **Guest filesystem: krbd works.** `rbd device map rvrbd/<img> -o ms_mode=prefer-crc` with `-c /data/zc/ceph.conf` gives `/dev/rbd0`; dmesg shows `client… fsid 649c7dbd…`.
  - Tested: default image features (layering, exclusive-lock, object-map, fast-diff, deep-flatten), `mkfs.ext4`, `mount -o discard`, a 64 MiB write and `fstrim` (973 MiB trimmed); then unmapped and the image removed.
  - krbd reports `discard_max_bytes` 4 MiB and `minimum_io_size` 65536: its default `alloc_size` is 64 KiB, so it rounds discards to 64 KiB (inferred).
  - `rbd-nbd` is not built and is not needed.
  - **fio is not installed** (apt candidate 3.36-1ubuntu0.1). The `rbd` engine needs it; installing it is Vlad's call. `rbd bench` (in `bin/`) works as a stand-in for simple patterns.

### vstart cluster, recreated 2026-11-09 (OW spike) — the current one

- **fsid `0fabc9ec-5fd4-4483-a1f3-6adeeba9278e`** (`RV_EXPECTED_FSID` default in `scripts/lib.sh`, updated).
- Why: to free the space held by the PGD regression's 12 size-1 fill pools, which only the vanilla build could delete (it also deletes retired collections). Vlad's decision, 2026-11-09.
- Made with `scripts/make-zc-cluster.sh`, the same layout as the 2026-10-29 cluster (`404a823`): 1 MON, 1 MGR, 6 OSDs, file-backed 100 GiB block on `/data` (HDD), DB (6 GiB) and WAL (1000 MiB) in `/ssd-zc/osdN` on the SSD, port 44000, pool `rvtest` (32 PGs, size 3, min_size 2). Logs: `/data/vstart-zc.log`, `/data/make-zc-ow{,2}.log`, `/data/mkfs-fix-ow.log`.
- vstart's mkfs race hit osd.3, osd.4 and osd.5 ("handle_auth_bad_method … failed to fetch mon config"). Fixed as before: reran the logged mkfs with the same key and uuid, started them, then `make-zc-cluster.sh --after-vstart` (rc 0).
- **OSD metadata (all 6):** `bluefs_db_rotational 0`, `bluefs_wal_rotational 0`, `bluestore_bdev_rotational 1`, `bluestore_allocation_from_file 1`, `bluefs_db_size 6442450944`.
- **Build:** `use-build.sh pgd`; all 6 OSD processes run sha256 `22d2268d11de8897` = `ceph-osd.pgd`, commit `01d1398` (`bin/ceph-osd.build`). The 01d1398 binary existed only in the old cluster's `bin/` (the build tree's `ceph-osd.pgd` is the older 83219fc), so `ceph-osd.pgd{,.commit}` and `ceph-osd.pgd-83219fc{,.commit}` were copied over from it; the other `ceph-osd.*` hashes are unchanged.
- Balancer off (`ceph balancer off`), as for every earlier phase. **HEALTH_OK.**
- Space: `ceph osd df` 36 GiB raw used of 636 GiB (5.7 %, mostly the 6 GiB DBs); `/data` 498 GiB free (47 % used); `/` 51 GiB free.
- **The old cluster (fsid `649c7dbd…`):** daemons stopped with SIGTERM; moved to `/data/zc.pgd-649c7dbd`. Its `dev/` (OSD data) and `/ssd-zc` (its DB/WAL) were deleted; its `bin/`, `out/` (OSD logs, 20 GiB), `ceph.conf` and `keyring` are kept (23 GiB). `/data/zc.old-0834e292` (366 GiB, the 2026-10-22 cluster with osd.1's damaged store) is untouched.
- No `rvrbd` pool yet; scenarios create their own pools.
- **fio 3.36 installed** (apt, Vlad's OK 2026-11-09), with the `rbd` engine. It links the distro librbd1 19.2.3-0ubuntu0.24.04.3, not the build tree's; pass `clustername`/`CEPH_CONF=/data/zc/ceph.conf`.
