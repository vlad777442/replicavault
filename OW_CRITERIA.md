# ReplicaVault overwrite-retention spike — pre-registered criteria

- Date: 2026-11-09
- Base commit: `01d1398f30b9ffab1540651fd2ec323f17258171` (Ceph branch `replicavault-pgd`). Overwrite-retention work is on branch `replicavault-ow`, created from it.
- Source: `CLAUDE.md` (overwrite-retention spike), Phase 2 template, filled in from the design in `notes/ow/design.md` as decided by Vlad on 2026-11-09 (`notes/log.md`):
  - the **logical retention record** (design §3.2–3.3) replaces the in-memory W_E: one vault onode per (object, nid, epoch) in the meta collection's vault namespace, holding the epoch-start size, whether the object existed, the retained bytes and the hole ranges;
  - in-place overwrites use **redirect-on-first-touch** (`rv_ow_inplace=redirect`, the default, design §3.6). Copy mode (`rv_ow_inplace=copy`) is built last and may be dropped;
  - shared blobs are retained by **copy** for the spike (design §3.4);
  - the retaining OSDs are F1's: the **primary** and the **retainer** (acting rank 1), signalled to BlueStore by a local, unencoded `ObjectStore::set_rv_retain` (design §5);
  - the SSD class is emulated on the HDD OSDs with `bluestore_prefer_deferred_size_hdd=0` (Phase 0 option (b)); numbers from it are "path share only";
  - `rv_overwrite_retention` and `rv_epoch_seconds` are startup-only options (`flags: startup`).
- This file is frozen after its first commit.

Definitions used below:
- **epoch-start state** of an object: its data, its size, and whether it existed, at the start of the epoch, as recorded by the client (per-object checksum, plus per-4 KiB-block checksums for RBD images). Ranges that were holes restore as zeros and must not be filled with retained bytes from another epoch; an object created during the epoch restores as absent.
- **touched object:** an object changed by a write, writefull, zero, truncate, remove or snapshot trim during the epoch.
- **unique bytes first-changed** in an epoch: the size of the union, over all ops in the epoch, of the byte ranges that held data at the epoch start and that an op changed (holes and bytes beyond the epoch-start size excluded), per object, summed over all objects. Computed from the client's op log.
- **retained bytes** per epoch, on one OSD: the bytes held by that epoch's records on that OSD, counted with a disk scan (`ceph-objectstore-tool` with the OSD stopped), never from the OSD log.
- **retained contiguous range:** a maximal run of retained bytes at consecutive logical offsets within one record.
- **run without recovery:** a run in which no OSD is killed or marked out, and no PG enters recovery or backfill.
- **landed mid-workload (o06):** the killed OSD's log shows that, at the kill, it had committed at least one but not all of the scenario's overwrite ops.
- **planning error:** a range the pre-pass planned to retain zero-copy that `_wctx_finish` did not release (design §3.4). It is counted by the OSD and by the unit tests.

```
Overwrite-retention spike gate

GO if all of the following hold on the ow build:
- Q1 (epoch tracking): no on-disk format change; the under-retention argument
  in notes/ow/design.md §3.2 holds, and every unit test in RVOverwriteTest.*
  passes, each followed by a deep fsck:
    big overwrite (zero-copy); small deferred overwrite; big deferred
    overwrite under prefer_deferred_size; truncate, zero, punch-hole; second
    overwrite of the same block in the same epoch (not retained again);
    overwrite after an epoch roll (retained again); remount mid-epoch (no
    extra retention); relocation by compressed-blob GC (no under-retention);
    clone removal at snap trim; delete after overwrite; a shared or
    compressed blob (copy fallback); hole fill then overwrite; append then
    truncate; create in epoch; restart after a hole fill.
  The planning-error count is 0 in every unit test and every scenario run.
- Q2 (capacity): in every o-scenario, on each retaining OSD, retained bytes
  per epoch are at most the unique bytes first-changed in that epoch, plus
  one min_alloc_size at each end of each retained contiguous range; in o03,
  the second pass of an epoch retains nothing new. Record metadata (records,
  xattrs, hole keys) is not counted against this bound and is reported
  separately. Absolute numbers are reported for each workload.
- Q3 (restore): every object touched in o01-o05 and o07 is restored to its
  exact epoch-start state (data, size, holes, existence), matching client
  checksums recorded at the epoch start, from the primary and from the
  retainer each, in every run without recovery; and from at least one of the
  two in every o06 run. How often only one of them could restore is
  reported.
- Q4 (path share): with the attacker's config, retention is still complete
  (Q3 holds) in o05, which reruns o02 and o04 under each of:
  bluestore_prefer_deferred_size_hdd and _ssd set to 1 MiB;
  bluestore_max_blob_size set to 4 MiB; bluestore_compression_mode=force.
  o05 also shows that `ceph config set` of rv_overwrite_retention or
  rv_epoch_seconds has no effect on a running OSD. Zero-copy and copy shares
  are reported for the SSD-class and HDD-class settings.
- Allocator: after a crash and a disk fill, no retained extent is on the
  persisted free list, and deep fsck is clean (o06, at least 5 runs).
- Regression: the 10 existing RVMoveTest cases, and smoke, s01, s05, s06,
  z01 x3, g01, g07 x3, pass on the ow build.

NO-GO if any destroyed byte of an epoch-start state cannot be restored, if any
fsck error cannot be explained and fixed, or if the design needs an on-disk
format change.

Report only (no threshold): write latency p50/p99 against the pgd build;
record count and record bytes per epoch, the meta collection's object count,
and OSD startup time, against the pgd build; the share of copy fallbacks
(shared or compressed blobs, partial AUs), and in o05 the copy share and
latency per attacker setting; retained bytes against image size for each
workload; in o02, a sequential read of the whole image before and after the
random first touches, pgd against ow (fragmentation from redirect); copy mode
(rv_ow_inplace=copy) shares and latency, if built. omap_clear and rmxattr in
o04 are not retained: recorded as the known gap, not a failure.

Cut order if the code runs late: copy mode, then the shared-blob zero-copy
optimisation, then o03. A cut item is reported as cut; a cut o03 removes its
Q2 clause and nothing else.
```
