# Overwrite-retention spike — Phase 2: the build and unit tests

Ceph branch `replicavault-ow`, commit **`3d2f1cc`** on `01d1398` (pgd). 6 files, +1435/−4 (code +746, tests +693). Written 2026-11-10. Gate: `OW_CRITERIA.md` (`b4edcb7`).

Installed as `/data/zc/bin/ceph-osd.ow` (sha256 `87dc281e5d8a35ab`, `ceph-osd.ow.commit` = `3d2f1cc`; `scripts/use-build.sh ow`). The cluster still runs pgd: Phase 3 runs every scenario on pgd first.

All line numbers below are in the `3d2f1cc` tree, **verified** (read) unless marked otherwise.

## What was built (the approved design, notes/ow/design.md)

| Where | Change |
|---|---|
| `global.yaml.in:5006–5041` | `rv_overwrite_retention` (bool, default false), `rv_epoch_seconds` (600), `rv_ow_inplace` (redirect\|copy). All three `flags: startup`. |
| `BlueStore.cc:9363` (`_mount`) | The three options are read once at mount and nowhere else. |
| `ObjectStore.h:466–473` | New virtual `set_rv_retain(ch, bool)`, default no-op (precedent: zc's `can_move_to_collection`). |
| `BlueStore.h:1667` | `Collection::rv_retain`, atomic, default **true** (fail-safe). Not encoded anywhere. |
| `ReplicatedBackend.cc:584`, `:1233` | Primary: `set_rv_retain(ch, true)` before `queue_transactions`. Repop: `set_rv_retain(ch, retainer_osd(...) == whoami)`, F1's predicate. Recovery deletes are not changed (see "Not done"). |
| `BlueStore.cc:18588–19056` | The retention code: `_rv_eligible`, `_rv_record_oid`, `_rv_record` / `_rv_load_record`, `_rv_note_create`, `_rv_prepass`, `_rv_take_released`, `_rv_postop`, `_rv_vault_write`, `set_rv_retain`. |
| `_do_write` `:17578`/`:17628`, `_do_zero` `:17695`/`:17699`, `_do_truncate` `:17730`/`:17735` | Pre-pass before the extent map changes; post-op after `_wctx_finish` (and GC). |
| `_assign_nid` `:14178` | A newly created user object gets a record with `existed0=0` (create in epoch). |
| `_wctx_finish` `:17334` | Released pextents of plain blobs pass through `_rv_take_released`. Planned AUs go to the record; the rest goes to `txc->released` as before. |
| `_do_write_small` `:16411`, `_do_write_big` `:16795` | The in-place guards: `wctx->rv_noinplace` (redirect mode). |
| `queue_transactions` `:15645` | One `replicavault: retained ...` log line per record and txc, from the commit callback. Perf counters `rv_release_bytes`, `rv_inplace_bytes`, `rv_copy_bytes`, `rv_hole_bytes`, `rv_planerr`, `rv_records`. |

### The record

A vault onode in the meta collection: `hobject_t::POOL_META`, namespace `replicavault` (the zc entries' namespace), hash = the object's hash.
- **Name:** `rvow1_<epoch>_<pool>_<hash %08x>_<nid hex>_<snap|head>_<hex nspace>_<hex key>_<hex name>`. Deterministic, so a lookup needs no index. Hex fields only, so it can never contain `osdmap.` (the zc naming rule).
- **xattrs** (on the record, never on the user object): `rv.ow.size0`, `existed0`, `epoch`, `epoch_seconds`, `pool`, `cid`, `oid`, `nspace`, `key`, `snap`, `hash`, `nid`, `created_at`.
- **omap:** one key per range covered by a first change, `r<offset %016x>` → `"<len hex> d|h"`: `d` = data retained, `h` = a hole at the epoch start.
- **data:** the onode's size is `size0`. Retained bytes sit at the object's own offsets: zero-copy extents as lextents onto new unshared blobs; copies as ordinary writes.

**Restore** (the unit tests' `ow_restore`, `store_test.cc`, and the model for the Phase 3 script):
- start from the current object, or its vault entry if deleted, or nothing;
- apply the records newest first. A record with `existed0=0` → absent. Otherwise resize to `size0`, then take each `d` range from the record and each `h` range as zeros.

### Zero-copy decision (`_rv_prepass`, `BlueStore.cc:18748`)

For each piece of `U = D ∩ [0,size0) − covered`:
- **Copy** (read with `_do_read` now, write into the record) if any of these hold:
  - the blob is compressed or shared;
  - its csum chunk is larger than `min_alloc_size`;
  - its use-tracker unit is not `min_alloc_size`;
  - the AU is only partly inside the piece.
- **Zero-copy plan** otherwise, for each whole AU where this op is **certain** to drop the AU's use-tracker count to zero. The test: the count equals the bytes of that AU referenced from inside D, or for a single-unit blob, the whole blob is referenced only from D. The plan records the physical AU, logical offset and checksum slice.
- `_wctx_finish` diverts the planned AUs it releases. `_rv_take_released` builds one vault blob per run of AUs contiguous both physically and logically.
- A planned AU that is not released:
  - copy mode: written in place, so the bytes read up front are copied (`path=inplace`);
  - otherwise a **planning error** (`rv_planerr`, derr). It was 0 in every unit test.

Statfs: the X pool loses `allocated` as before, and the meta pool gains `allocated` and `stored` through the zc `extra_statfs_delta`. Copies go through `_rv_vault_write`, which swaps `statfs_delta` so the meta pool is charged.

## Unit tests: `ObjectStore/RVOverwriteTest.*`, 16/16 pass; RVMoveTest 10/10

Run: `ceph_test_objectstore --gtest_filter='ObjectStore/RVOverwriteTest.*:ObjectStore/RVMoveTest.*' --plugin-dir /data/ceph/build/lib`, 26 tests, 250 s. Output: `results/ow/unit/RVOverwriteTest-RVMoveTest-3d2f1cc-20261110.gtest.txt`.

Every RVOverwriteTest case:
- records each touched object's epoch-start content;
- checks the expected retention through the perf counters (exact byte counts);
- then umounts, runs a **deep fsck** (0 errors), mounts, restores every object from the records and compares;
- then remounts and compares again.

| Test | Covers, and what it asserts |
|---|---|
| BigOverwriteZeroCopy | 256 KiB overwrite of a 1 MiB object: release = 256 KiB, copy 0 |
| SmallDeferredOverwriteCopy | sub-AU writes (1000 B, 2 KiB): copy = 3048 B |
| BigDeferredOverwriteRedirected | `prefer_deferred_size`=64 KiB, 16 KiB overwrite: zero-copy, `write_big_deferred` +0 (redirected); a second write into the now-covered range goes deferred in place (+1) and retains nothing |
| CopyModeInPlace | `rv_ow_inplace=copy`: the same write goes in place, inplace = 16 KiB; a non-deferrable 128 KiB write is still zero-copy |
| TruncateZeroPunchHole | aligned zero, unaligned zero, unaligned truncate: release + copy = exactly the destroyed bytes |
| SecondOverwriteSameEpoch | the second overwrite retains nothing; a half-covered third one retains only the new half |
| OverwriteAfterEpochRoll | 3 s epochs: retained again after the roll; restore(E2) = the state after the first overwrite, restore(E1) = the original |
| RemountMidEpoch | after a remount, the same range retains **nothing** (the record is on disk); a new range is retained |
| RelocationByCompressedBlobGC | snappy, `compression_mode=force`; GC ran (`gc_merged` +36 KiB) and relocated extents; later overwrites of relocated bytes still restore exactly |
| CloneRemovalAtSnapTrim | removing a clone retains all 512 KiB (shared blobs: copy) |
| DeleteAfterOverwrite | (a) F1-style move + remove: vault entry + record restore the original; (b) plain remove: the record alone does |
| SharedBlobCopyFallback | live snapshot: head overwrite copies 128 KiB, release 0 |
| HoleFillThenOverwrite | holes = 96 KiB recorded, nothing retained twice, restore gives zeros |
| AppendThenTruncate | append retains nothing; the truncate retains only the 50 KiB of epoch-start data |
| CreateInEpoch | write-created and touch-created objects: 2 records, restore = absent |
| RestartAfterHoleFill | after a remount, overwriting a filled hole retains nothing; restore gives zeros |

The brief's 11 cases plus your four, and the copy-mode case.

### Three findings while testing

1. **The startup flag blocks runtime changes outright** (`common/options.h:408`, `config.cc:1406–1412`). `ceph config set` / `injectargs` of any `rv_*` option on a running OSD returns "may not be modified at runtime". That is the o05 check's expected result. The test harness registers its own config observer (`OwConfObs`), which the config code accepts, so it can set the options before a remount.
2. **Vault reads while the OSD runs can be stale** (found in RelocationByCompressedBlobGC):
   - A zero-copy AU whose last write is still in BlueStore's deferred queue reads stale from disk while the OSD runs, because the vault blob has no buffer cache for it, and gets EIO on the checksum. `Collection::flush()` does not wait for deferred writes.
   - After umount (deferred drained) or after a crash (deferred replayed at mount), the content is right.
   - Restore reads offline by design, so this is not a correctness issue for the spike, but an online restore tool would need to flush deferred writes first.
   - The tests therefore check after umount and mount.
3. **Two test expectations were wrong, not the code:**
   - a write that covers a whole pextent is not deferred by design (`apply_defer`);
   - the first checks listed the meta collection before the txc committed (`queue_transaction` in store_test does not wait).

## Not done, or different from the design

- **Shared blobs: copy only** (decision 3). The ref-count zero-copy optimisation is not built: first in the cut order after copy mode.
- **Copy mode is built** (`rv_ow_inplace=copy`), so nothing was cut.
- **Recovery deletes** (`PrimaryLogPG::remove_missing_object`) do not call `set_rv_retain`.
  - Their removes run after the vault move (a no-op), or after a copy. After a copy, the remove retains under the collection's last flag value: over-retention only.
  - Pushes write to temp objects, which are never retained.
- **Lock scope:** every record change takes the meta collection's lock for write, including copy reads (`_do_read` under that lock). Retaining ops on different PGs therefore serialize on it. With redirect and zero-copy, the critical section does no I/O; copies do. Report-only latency in o05 will show it. A later version can do the reads outside the lock.
- **A record per created object** (`_assign_nid`): one meta onode per new object per epoch, including RBD headers and fills. This is the "record count / meta object count" report-only number.

## Next

Phase 3: write the restore script (offline, `ceph-objectstore-tool`, as `ow_restore` above). Then each scenario on pgd first, then ow with `rv_overwrite_retention=true` set in the OSDs' config before the switch.
