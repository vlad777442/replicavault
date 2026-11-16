# Reclaimer phase — Phase 2 build notes

Branch `replicavault-rc` on node5 `/data/ceph`, from `replicavault-ow` `7eb31e3`. This note says what was built in each step, how it differs from `notes/rc/design.md`, and which tests ran. Citations are to the rc tree unless marked.

## Step 1 — vault clock and entry metadata (`72b3b13`)

**Built as designed (§3), with these placements:**
- **The clock lives in BlueStore**, not in the OSD's reclaimer thread:
  - Record epochs are computed inside BlueStore's transaction code (`_rv_record`), and deleted-object entries are stamped by the OSD through `ObjectStore::rv_vault_time()`. One clock serves both.
  - The arithmetic is in `os/bluestore/rv_clock.h` (no I/O).
  - BlueStore persists the clock in the meta collection's vault namespace (`rvctl_clock`, omap keys `h`, `legacy_vt`, `epoch_seconds`, `epoch_min`). It starts the clock at the end of `_mount`, and a BlueStore thread (`rv_clock_thread`) renews the mark every quarter lease.
  - A store mounted by a tool (`ceph-objectstore-tool`) therefore also runs the clock while it is mounted: vault time counts store running time, not OSD running time. That is still only time the store was up, and root runs the tools.
- **Without a meta collection at mount** (a fresh unit-test store): the clock starts once the meta collection exists (clock thread). Until then `rv_vault_time()` returns 0. Entries are stamped `rv.vt=unknown` (never released), and records fall back to the ow wall-clock epoch with `rv.vt=unknown`. An OSD always has its meta collection at mount.
- **A record's `rv.vt` is its epoch's end**, `(E+1) × epoch_seconds`, not its creation time:
  - a record is extended through its epoch, so its last retained byte was destroyed before the epoch ended;
  - with that vault time, "own expiry = vt + window" is never early for any byte in it;
  - it is known at creation, so no xattr is rewritten as the record grows.
- **Epoch numbers across epoch-length changes.**
  - Problem: `E = floor(V / epoch_seconds)` alone can give a new record an epoch start below an older record's when `rv_epoch_seconds` grows between restarts.
  - Restore orders records by epoch start (design §3.3), so that would reverse two records of one object.
  - Fix: at a mount where the length changed, or at first boot, BlueStore scans the record names and sets `epoch_min = floor(max epoch start / new length) + 1`, then uses `E = max(floor(V/len), epoch_min)`.
  - The first epoch after such a change may start a little after V. It then lasts longer than one length, which is safe: epochs only order records.
- **`set_rv_role(ch, role)` replaces `set_rv_retain`.** Role bits are PRIMARY, RETAINER, UNKNOWN (the fresh-handle default, which retains), NONE and RELEASE.
  - The primary sets PRIMARY, or PRIMARY|RETAINER when its acting set has no other member (path=fallback). It reads the PG's acting set instead of a CRUSH mapping per op (`ReplicatedBackend.cc`, `get_acting_shards().size() <= 1`).
  - The retainer sets RETAINER, other replicas NONE.
- **Entries** get `rv.vt`, `rv.kind`, `rv.role`, `rv.pool_name`, and `rv.stray_lost` on strays (`ReplicaVault.cc stage_entry`, `stray_lost`). **Markers** get `kind=retired` and `vt=` lines.
- New startup option `rv_clock_lease` (default 10 s).

**Tests:** RVReclaimTest `ClockMonotonicAcrossRemount`, `ClockHoldsAfterRestart`, `LegacyFirstBoot`, `EpochLengthChange` and `RecordRolesAndVaultTime`. RVOverwriteTest's helpers now take the epoch from the store (`rv_clock_info`) instead of the wall clock, and order records by epoch start. 32/32 pass, with RVMoveTest 10/10 and RVOverwriteTest 17/17 (`results/rc/unit/RVReclaimTest-RVOverwriteTest-RVMoveTest-72b3b13-20261115.gtest.txt`).

## Steps 2–4 — policy file, locked options, command guard, release, freeze, warning (`e199c10`)

**Where the code lives.**
- The policy parser (`os/RVPolicy.{h,cc}`) and the release logic (`os/RVReclaim.{h,cc}`) are in the `os` library.
- They use only the ObjectStore interface, so both `ceph-osd` and `ceph_test_objectstore` link them, and the unit tests run real passes against BlueStore.
- The OSD hosts the thread (`OSD::rv_reclaim_entry`). It starts after `load_pgs` and stops first in `OSD::shutdown`.

**Policy file:**
- The path is compiled in through cmake `RV_POLICY_PATH`, default `/etc/ceph/replicavault-policy.conf`.
- **The node5 dev build uses `/etc/replicavault/policy.conf`**, so nothing is added to node5's `/etc/ceph`, which belongs to the cephadm client.
- The parser is a strict one of our own, not `ConfFile`, which cannot report duplicate sections. Any error rejects the whole file.
- The file is re-loaded and re-validated on every check (30 s), not only when its stat changes. That catches a `chmod` of a parent directory.

**Release:**
- Releases go in batches of objects only. The design's 4,096-omap-key limit was dropped, because BlueStore clears a removed onode's omap with one range delete (`_do_omap_clear`, `rm_range_keys`, verified).
- **Within a chain, release stops at the first held item** (frozen, not due, or a record of the current or previous epoch). Everything newer in that chain is held too, so no newer item ever goes before an older one.
- The items released in one pass are all expired, so their order among themselves cannot break the restore of any item not yet expired.
- A retired collection is released object by object under `RV_ROLE_RELEASE`. When it has no objects left, one last transaction removes pgmeta (which carries the marker) and the collection.

**Locked options** (`common/config.cc`):
- They apply only in an OSD daemon (`is_daemon` and entity type OSD).
- At the `CONF_MON` level the value is ignored, always, and logged at level 0.
- At `CONF_OVERRIDE` (`config set`, `injectargs`, `tell … config set`) a change is refused with -EPERM once the daemon runs, even when an observer tracks the option. `rm_val` is refused as well.
- The local file, the environment and the command line still set them at start.

**Command guard** (`os/RVGuard.h`):
- Guarded commands return -EPERM and log a cluster warning: the OSD asok/tell commands, the test-ops hook, and BlueFS `debug_inject_read_zeros`.
- `abort`/`assert` are refused through the locked `debug_asok_assert_abort` (default false). The guard list also names them.

**Vault warning:**
- Vault bytes = BlueStore `pool_statfs` allocated for the meta pool plus every pool that still has retired collections. The meta pool's figure includes osdmaps, which are small.
- The warning goes to the cluster log every 10 minutes while vault bytes stay above `vault_warn_ratio`.

New startup options:
- `rv_reclaim_interval` (60 s);
- `rv_reclaim_batch_objects` (30);
- `rv_reclaim_sleep` (1.0 s);
- `rv_reclaim_max_per_pass` (10,000);
- `rv_policy_check_interval` (30 s).

**Tests:** RVReclaimTest `PolicyParse`, `PolicyFileChecks`, `LockedOptionsAndGuard`, `ReleaseEachKind`, `ChainRoleChange` (the role-change case Vlad asked for), `RetiredResume` and `FreezeAndFailClosed`.

**Build pitfall, fixed:**
- `rsync -a` from the node0 mirror keeps node0's mtimes. One `OSD.cc` arrived older than its `.o`, so ninja skipped it, and a "clean" build lacked the command guard.
- All changed files are now touched before building, and the binaries are checked for a new string.

## Step 5 — clone zero-copy and reference ranges, design §7 (`50de50a`, with the tests of steps 2–5)

**§7.1, a shared blob's AU whose `ref_map` count is 1:**
- It is planned zero-copy like a plain AU.
- `_wctx_finish` now diverts released extents of shared blobs too: after `put_ref`, `r` holds only the extents whose count reached 0.

**§7.2, an AU still held by another blob (count ≥ 2):**
- The record gets a reference range `r<off> → "<len> s <head|snap>"`, if `_rv_find_coowner` finds an object of the same name that maps the same physical AU at the same offset and keeps the bytes restorable:
  - **a clone**, which never changes;
  - **the head**, but only if it existed at the epoch start and its record does not cover the AU yet. Its epoch-start state then equals what it holds now, and any later change of the AU in the epoch is retained by its own record.
- Otherwise the AU is copied, as on ow.
- The search covers the DB listing plus the transaction's own dirty onodes, which is where a copy-on-write clone queued in the same transaction as the head's write is.

**New kind `c`:**
- A clone made in the current epoch has a creation record (existed0=0).
- When such a clone is removed, its record keeps the clone's content (kind `c`: zero-copy, a reference, or a copy) instead of nothing, because a reference may point at it.
- Restore of the clone itself still gives "absent at the epoch start". `c` ranges are read only when resolving a reference.

**Restore of a reference** (the test helper now; `owrestore.py` in Phase 3) reads only the asked range:
- from the clone, if it still exists;
- else from the clone's newest record (`d`, or `c`);
- or, for the head, from the head's restored state at the start of the referring record's epoch.

**Test changes:**
- Two RVOverwriteTest cases change their expected path counters, not their restore checks:
  - `SharedBlobCopyFallback`: 128 KiB by reference, 0 copied (was 128 KiB copied);
  - `CloneRemovalAtSnapTrim`: 64 KiB zero-copy and 448 KiB by reference, 0 copied (was release + copy = 512 KiB).
- A new rv counter `rv_ref_bytes`.
- New test `CloneCowReference`: clone and head write in one transaction, trim in the same epoch, then a head rewrite of the referenced AUs. Nothing is copied and every state restores.

## Unit tests at `50de50a`

**40 cases:** RVReclaimTest 13, RVOverwriteTest 17, RVMoveTest 10. Each case that writes ends with a deep fsck.

- **Full run** (`results/rc/unit/RVReclaimTest-RVOverwriteTest-RVMoveTest-50de50a-20261115.gtest.txt`): 39/40 passed, 426 s.
  - The one failure, `LockedOptionsAndGuard`, was the test's own error. It set an option at the override level before checking that a MON-type daemon takes the MON value, but an override outranks a MON value.
  - That binary was built from the tree just before the test fix.
- **Fixed test**, rerun alone on the `50de50a` binary: passed (`…LockedOptionsAndGuard-50de50a-20261115.gtest.txt`).
- **Earlier runs** found two other test-only bugs, both fixed:
  - a fake retired collection on pool 7 collided with the test's own PG collection (pool 7, pg 0), which hit `ceph_assert(!c)` in `OP_MKCOLL`;
  - a ctime-based stamp check was too coarse.
- **No product code changed between the passing runs.**

## Step 6 — deletion counters, design §8 (hook 3)

**Where the code lives:**
- `os/RVCounters.{h,cc}` (os library) holds the in-memory accumulator, the flush, the trim and the dump.
- BlueStore owns one instance from mount to umount and exposes it as `ObjectStore::rv_counters()`. The OSD and the
  tests reach it through that.
- At umount, BlueStore flushes what committed since the reclaimer's last flush.

**What is counted, and where.** Each count is taken at commit, so only what is durable counts. Only code that
retains something counts, so only retaining OSDs count:
- **delete, recovery, stray:** one object and its logical size per entry, from the commit callback of the
  transaction that carries the entry (`ReplicaVault.cc`, `stage_entry`);
- **overwrite:** per record, one object when the record is created, plus the bytes first changed in its epoch: zero-copy,
  copied, referenced, and holes at the epoch start. Counted in BlueStore's commit callback for the record stats
  (`queue_transactions`). `RVStats` gained the source pool.
- **retire:** the objects and logical bytes of a retired collection, at the commit of its marker
  (`stage_retire`, which now takes the store). Both retire loops (`PG::do_delete_work`,
  `OSD::recursive_remove_collection`) now stat each object to sum its bytes. That is one onode load per
  object, once per retirement.

**Stored:**
- omap keys of `rvctl_counters` in the meta collection's vault namespace: key `c.<pool>.<hour, 16 hex digits>`,
  value `"<kind>=<objects>,<bytes> ..."`. These are new omap keys on a new vault-namespace object, which ground
  rule 3 allows.
- A flush reads the stored keys it touches, adds the pending figures, and writes them back in one transaction,
  waiting for the commit. A failed flush keeps the figures pending.
- The vault time is that of the count: the entry's `rv.vt`, the marker's `vt`, or the store's clock at the
  record's commit. A count without a vault time (no clock yet) is dropped, since it has no hour.
- **Trim:** at the first flush of each new hour, keys of hours before `now_hour - rv_counter_hours + 1` are
  removed. Pending figures already older than that are dropped.
- **New startup option** `rv_counter_hours` (default 720). It is locked like every `rv_*` option.
- The reclaimer skips `rvctl_*`, as it does for the clock (`RVReclaim.cc`, `scan_meta`).

**Flush cadence:**
- The OSD's reclaimer thread flushes at most every 60 s, on its loop, and once more when it stops.
- A crash loses at most that interval. Per the design, that only ever means less extension for a later dynamic
  rule.

**Exposed:**
- **Perf counters**, logger `replicavault`, for the current vault hour summed over pools:
  - `rv_deleted_objects_<kind>` and `rv_deleted_bytes_<kind>` for delete, overwrite, retire, stray and recovery;
  - `rv_counter_hour`;
  - `rv_policy_state`: 1 at mount, 0 once the reclaimer has loaded a valid policy, 1 again whenever it fails
    closed (design §2.5).
- **`rv counters dump [pool]`** (admin socket, so also `ceph tell`): per-pool totals by kind over the kept hours,
  plus the first and last hour and the number of hours. Read-only, and totals only, as §8 argued. r09 compares
  these totals with the client op log.

**Also added: `rv clock dump`.** A read-only asok command that returns the vault time, high-water mark,
`legacy_vt`, lease, epoch, `epoch_seconds` and `epoch_min`.
- The scenario harness needs each OSD's record epoch, which the wall clock no longer gives (`notes/rc/phase3.md`).
- It gives an attacker nothing: these values cannot be changed through any command, and the clock only ever
  holds data longer.

**Test:** RVReclaimTest `DeletionCounters`. It checks that:
- an overwrite is counted once per record, for first-change bytes only;
- an overwrite under NONE is not counted;
- adds merge into the stored hour keys;
- a count without a vault time is dropped;
- an hour past `rv_counter_hours` is dropped at flush, and old stored hours are trimmed;
- the dump totals per pool;
- pending figures survive an umount;
- a zero-window reclaimer pass leaves `rvctl_counters` alone;
- a deep fsck is clean.
