# ReplicaVault Ceph patches

These patches reproduce the ReplicaVault prototype from this repository alone. Each series applies to a clean Ceph **v19.2.3** checkout (`c92aebb279828e9c3c1f5d24613efca272649e62`).

| Series | Commits | Result | What it is |
|---|---|---|---|
| `pilot/` | 2 | `17451c9003d3e9b5e72d1d1a09b2397cf33eab1f` | Pilot prototype, evaluated in `results/GATE_REPORT.md` |
| `p2/` | 5 | `05289b51c83c54c095a92b4c249373c8fb22e47f` | Phase 2: the pilot's two commits, then the primary-first retainer and primary fallback (`ef0be10`, `notes/b1-design.md` design (i)), the `vaulted` log line at commit (`25b9d8d`), and the primary also vaulting every delete (`05289b5`, F1, `b1-design.md` §6) |
| `zc/` | 7 | `33b89ae8660c5816e494890c1be5d1f987232599` | Zero-copy pilot: the five `p2` commits, then the BlueStore metadata-only move of an unshared object into the meta collection (`5b0dac5`, `notes/zc/phase2.md`) and the ReplicaVault rename integration with copy as the fallback (`33b89ae`, `notes/zc/phase3.md`) |
| `pgd/` | 10 | `01d1398f30b9ffab1540651fd2ec323f17258171` | PG-level destruction: the seven `zc` commits, then retired PG collections for pool deletion (`7cc2f22`), the sole-owner unshare (`83219fc`), and stray retention plus recovery deletes on every holder (`01d1398`); evaluated in `results/pgd/PGD_REPORT.md` |
| `ow/` | 13 | `7eb31e335c4db6a3ab2ed943b64d02977d1a66e8` | Overwrite-retention spike: the ten `pgd` commits, then overwrite retention behind `rv_overwrite_retention` (`3d2f1cc`), the record omap value fix (`157d7f7`) and the extending-truncate fix (`7eb31e3`); evaluated in `results/ow/OW_REPORT.md` |
| `rc/` | 21 | `e94457eae8cb995b98c94030932bf6cdcf91b2c1` | Reclaimer, fixed windows: the thirteen `ow` commits, then the vault clock, policy file, release, freeze and fail-closed, clone zero-copy and deletion counters, and four fixes from the r-scenarios; evaluated in `results/rc/RC_REPORT.md` |

`p2/0001` and `p2/0002` have the same content as `pilot/0001` and `pilot/0002`; only the `[PATCH n/5]` numbering in the subject differs. Apply either series to a clean v19.2.3, not one on top of the other. `p2/0003` (`ef0be10`) replaces the acting-rank rule with `retainer_osd` and adds the primary's vault hook in `ReplicatedBackend::submit_transaction`, logged `path=fallback`. `p2/0004` (`25b9d8d`) emits the `vaulted` log line from the vault transaction's commit callback. `p2/0005` (`05289b5`, F1) makes the primary vault every delete (`path=primary`), as well as on the recovery path. Build the phase 2 binary from branch `replicavault-p2` and save it as `bin/ceph-osd.p2`, which `scripts/use-build.sh p2` expects.

`zc/0001`–`zc/0005` are the `p2` series renumbered. `zc/0006` (`5b0dac5`) touches only BlueStore and the `ObjectStore` interface (`can_move_to_collection`), plus the `RVMoveTest` unit tests in `src/test/objectstore/store_test.cc`; there is no on-disk format change. `zc/0007` (`33b89ae`) adds the cmake option `RV_VAULT_MODE` (`rename`, the default, or `copy`; `-DRV_VAULT_MODE=copy` recompiles only `src/osd/ReplicaVault.cc`). Build both and save them as `bin/ceph-osd.zc` and `bin/ceph-osd.zccopy`, which `scripts/use-build.sh zc|zccopy` expects. Run the unit tests with `ceph_test_objectstore --gtest_filter='ObjectStore/RVMoveTest.*' --plugin-dir <build>/lib` (configure with `-DWITH_TESTS=ON`).

`pgd/0001`–`pgd/0007` are the `zc` series renumbered. `pgd/0008` (`7cc2f22`) retires a deleted pool's PG collections instead of removing them: Loop A (`PG::do_delete_work`) and Loop B (`OSD::recursive_remove_collection`) write the pgmeta omap key `_rv_retired`, and `OSD::init`, `clear_temp_objects` and `load_pgs` skip retired collections (`notes/pgd/design.md`, addendum). `pgd/0009` (`83219fc`) lets `can_move_to_collection` accept an onode that is the sole owner of all its shared blobs, and `_move_to_collection` un-share it in the same transaction; it adds three `RVMoveTest` cases (10 in all). `pgd/0010` (`01d1398`) vaults every object of a PG that Loop A removes while its pool still exists (`path=pgremove`, `rv.reason=stray`), and makes `remove_missing_object` vault on every OSD that applies a recovery delete (`notes/pgd/stray-retention.md`). No on-disk format change. Build it from branch `replicavault-pgd` and save it as `bin/ceph-osd.pgd`, which `scripts/use-build.sh pgd` expects. A vanilla OSD booting on retired collections deletes them (`PGD_REPORT.md` §3.2).

`ow/0001`–`ow/0010` are the `pgd` series renumbered. `ow/0011` (`3d2f1cc`) adds overwrite retention in BlueStore (`notes/ow/phase2.md`):
- the retention record: a vault onode per object, nid and epoch in the meta collection;
- the pre-pass in `_do_write`, `_do_zero` and `_do_truncate`, and the zero-copy diversion in `_wctx_finish`;
- redirect-on-first-touch at the two in-place paths;
- `ObjectStore::set_rv_retain`, called from `ReplicatedBackend`;
- three startup-only options: `rv_overwrite_retention` (default off), `rv_epoch_seconds` (600) and `rv_ow_inplace` (`redirect` or `copy`);
- the `RVOverwriteTest` unit tests.

`ow/0012` (`157d7f7`) stops record omap values carrying stack bytes after the NUL. `ow/0013` (`7eb31e3`) records the epoch-start size before a truncate extends the object, and adds `RVOverwriteTest.TruncateExtend` (17 cases, plus the 10 `RVMoveTest`).

There is no on-disk format change. Build it from branch `replicavault-ow` and save it as `bin/ceph-osd.ow`, which `scripts/use-build.sh ow` expects. Then set `rv_overwrite_retention = true` (and `rv_epoch_seconds`) in each OSD host's local `ceph.conf` (`scripts/ow-switch.sh on`). Do not set them through the MON (`OW_REPORT.md` §1.4).

Applied to a clean v19.2.3 with the patch author's identity and `--committer-date-is-author-date`, the series reproduces `7eb31e3` and its tree `c744464560bfb30cb618a0609618e3c365a85dba` exactly (verified 2026-11-12).

`rc/0001`–`rc/0013` are the `ow` series, identical in content. The reclaimer (`notes/rc/design.md`) follows:
- `rc/0014` (`72b3b13`, rc step 1): the per-OSD vault clock and the entry xattrs (kind, role, vault time, pool ID and name, stray lost);
- `rc/0015` (`e199c10`, steps 2–4): the root-owned policy file (parse, validate, reload, fail closed), the locked `rv_*` options and command guard, release of every entry kind (retired collections resumable), freeze, the vault warning and the fail-closed behaviour;
- `rc/0016` (`50de50a`, step 5): zero-copy for snapshot clones with reference ranges, and the `RVReclaimTest` unit tests;
- `rc/0017` (`b58dd6c`, step 6): the per-pool deletion counters and `rv clock dump`;
- `rc/0018` (`c4c5720`, r04): the last valid policy is stored, for the change log;
- `rc/0019` (`07649e6`, r11): `tell assert` / `abort` are refused in an OSD;
- `rc/0020` (`54e25ff`): the reclaimer starts after the cluster log is set up;
- `rc/0021` (`e94457e`, r07): FULL_TRY writes into existing bytes are refused while retention is on.

There is no on-disk format change. Build it from branch `replicavault-rc` and save it as `bin/ceph-osd.rc` (with its commit in `bin/ceph-osd.rc.commit`), which `scripts/use-build.sh rc` expects. The OSD reads its windows from the root-owned policy file (compiled-in path `/etc/ceph/replicavault-policy.conf`, root-owned, 0644, re-read every 30 s; `RC_REPORT.md` §3 and §8), and the retention options stay startup-only in the local `ceph.conf`, as for `ow`.

Applied to a clean v19.2.3 with the patch author's identity and `--committer-date-is-author-date`, the series reproduces `e94457e` and its tree `8b8107afb7165005fac3ef8de197dcdeb3c6b27e` exactly. Rebuilt from that tree on node5 on 2026-11-24 (`/data/verify-ceph`, branch `verify-rc`, fresh `build-rc` with the options of the working build plus `-DENABLE_GIT_VERSION=OFF -DWITH_TESTS=ON`): cmake 34 s, `ninja ceph-osd ceph_test_objectstore` 516 s, rc 0. `RVReclaimTest`, `RVOverwriteTest` and `RVMoveTest` pass 42/42 with `--plugin_dir <build>/lib` (`results/rc/unit/RVReclaimTest-RVOverwriteTest-RVMoveTest-verify-rc-e94457e-20261124.gtest.txt`). Without `--plugin_dir`, the two compression cases fail because no compressor plugin loads (`…-noplugindir-20261124.gtest.txt`, kept for the record).

`dyn/0001`–`dyn/0007` go on top of `rc/` and `eval/` (`8fa1b44`), in this order: `rc/*`, `eval/*`, `dyn/*`. They add dynamic windows as an opt-in mode per pool (`notes/dyn/design.md`, `DYN_CRITERIA.md`):
- `dyn/0001` (`1c1cd5c`, step 1): groups (`rbd`, `rgw`, `pool`) and per-group destruction counters, `os/RVGroups.{h,cc}`;
- `dyn/0002` (`e6e30f5`, step 2): the dynamic policy keys, validated, failing closed;
- `dyn/0003` (`f46c268`, step 3): rule (b), the live census and durable triggers, `os/RVTriggers.{h,cc}`;
- `dyn/0004` (`85e7116`, step 4): eligibility after one full L, the extension and the cap;
- `dyn/0005` (`3992907`, step 5): root clears triggers (`trigger_reset`); cluster-log warnings;
- `dyn/0006` (`1c85a27`): the cap counts only what the vault still holds (`held=` in the trigger record). `3992907` cannot read a record with `held=` and would hold that pool.
- `dyn/0007` (`3b5dd4b`): unreadable trigger records also warn in the cluster log, at every OSD start until repaired. What is released does not change.

No on-disk format change: new control objects `rvctl_groups` and `rvctl_triggers` in the vault namespace. No new Ceph command and no new option. With every pool in fixed mode the build passes the 45 unit tests of `8fa1b44` unmodified, and the rc regression (`results/dyn/DYN_REPORT.md`). Built on the dyn node as for `rc`, with `-DWITH_TESTS=ON`; the 23 `RVDyn*` cases run with `ceph_test_objectstore --gtest_filter='*RV*' --plugin_dir <build>/lib`, without `CEPH_CONF` set.

`pilot/0001` (`ca2a5b2`) adds `src/osd/ReplicaVault.{h,cc}` and the two hooks, in `ReplicatedBackend::do_repop` and `PrimaryLogPG::remove_missing_object`. `pilot/0002` (`17451c9`) queues the vault copy as its own transaction on the PG's sequencer.

## Apply

```sh
git clone --branch v19.2.3 --depth 1 --recurse-submodules --shallow-submodules \
    https://github.com/ceph/ceph.git ceph
cd ceph
git checkout -b replicavault-pilot
git am --committer-date-is-author-date /path/to/ceph-patch/pilot/*.patch
git rev-parse HEAD          # 17451c9003d3e9b5e72d1d1a09b2397cf33eab1f
```

`--committer-date-is-author-date` makes the commit hashes match the originals exactly, provided git's `user.name` and `user.email` are the patch author's. With any other identity, only the tree matches: `git rev-parse HEAD^{tree}` gives `601bacda641bb0446a6c31a8b7ed00c07f4e040e`.

## Build

The pilot ran on Ubuntu 24.04, g++ 13.3, and cmake 3.28.

```sh
sudo ./install-deps.sh
./do_cmake.sh -DCMAKE_BUILD_TYPE=Debug -DWITH_PYTHON3=3.12 -DENABLE_GIT_VERSION=OFF \
    -DWITH_RADOSGW=OFF -DWITH_MGR_DASHBOARD_FRONTEND=OFF -DWITH_TESTS=OFF \
    -DWITH_MANPAGE=OFF -DWITH_SPDK=OFF -G Ninja
cd build
ninja vstart-base ceph-objectstore-tool ceph-bluestore-tool
```

Two of these flags are required:

- **`-DWITH_PYTHON3=3.12`.** On Ubuntu 24.04, `do_cmake.sh` otherwise asks for Python 3.10 and configuration fails.
- **`-DENABLE_GIT_VERSION=OFF`.** Every binary and plugin then reports the fixed version `Development`. Without it, the version comes from `git describe` at configure time. The vanilla and prototype OSD binaries then disagree with the shared plugins in `build/lib`, and one of them refuses to start: `load plugin … version 19.2.3-2-g17451c9 != expected 19.2.3`.

## Both OSD binaries from one build directory

The scenarios run on vanilla first and then on the prototype, switching with `scripts/use-build.sh`. That script expects `bin/ceph-osd.vanilla` and `bin/ceph-osd.rv` to exist:

```sh
cd build
git checkout c92aebb279828e9c3c1f5d24613efca272649e62 && ninja ceph-osd && cp bin/ceph-osd bin/ceph-osd.vanilla
git checkout replicavault-pilot                        && ninja ceph-osd && cp bin/ceph-osd bin/ceph-osd.rv
```

Checking out the other commit changes `src/osd/CMakeLists.txt`, so cmake reconfigures on each switch. With `ENABLE_GIT_VERSION=OFF` that is harmless.

## Cluster

See `notes/environment.md`: a vstart cluster with 1 MON, 1 MGR and 5 BlueStore OSDs, a known `--mkfs` race on some OSDs, and the verified kill and restart commands. Then run `scripts/use-build.sh vanilla|rv` and `scripts/scenarios/run-all.sh`.

## Verification

For the result of rebuilding from these patches on a fresh clone, see `notes/log.md` (2026-09-28).
