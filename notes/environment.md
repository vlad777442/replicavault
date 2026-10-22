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

## PG-destruction phase node (surveyed 2026-10-22) — NOT usable as set up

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
