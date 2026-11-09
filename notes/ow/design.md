# Overwrite retention — design note (spike Phase 1)

Written 2026-11-08. Pinned trees: **v19.2.3** (`c92aebb`) for upstream code. All `BlueStore.cc:N` and
`bluestore_types.h:N` citations are at v19.2.3 unless marked **pgd:** (`replicavault-pgd` `01d1398`).
**verified** = I read the code at that line; **inferred** = reasoning, not read. Nothing is
implemented. The experiment in §2.4 ran on the dev cluster (fsid `649c7dbd…`, build pgd `01d1398`).

**Summary.** The release point and the in-place paths are as the brief describes, with three
corrections:
- the small-write deferred overwrite runs in place whatever `prefer_deferred_size` is;
- a big deferred write never covers a whole pextent;
- `bluestore_max_blob_size` is a second attacker knob.

The candidate W_E design can be made safe. But even without a crash it **cannot restore holes,
object size or creation exactly**. Fixing that needs a durable per-(object, epoch) record. Once
that record exists, it alone decides retention, so W_E becomes unnecessary and the relocation trap
disappears. I recommend building that **logical-record design**.

For in-place overwrites I also recommend **redirect-on-first-touch**: refuse the in-place path for a
range the epoch has not yet retained. The old blocks are then released and kept zero-copy, which
makes the attacker's `prefer_deferred_size` irrelevant. Copy remains the fallback for compressed and
shared blobs and for partial allocation units.

No on-disk format change. Q1–Q4 estimates in §8.

---

## 1. Release taxonomy

**There is one release point** (verified):
- `_wctx_finish` inserts every freed data extent into `txc->released` (`BlueStore.cc:17130–17132`);
- `_txc_finalize_kv` writes it to the freelist (`:14398–14404`);
- `_txc_release_alloc` returns it to the allocator after commit, possibly via discard (`:14567–14587`, `handle_discard` `:5668–5673`).

`_wctx_finish` has exactly four callers (verified, `grep`): `_do_gc` (`:17327`), `_do_write`
(`:17390`), `_do_zero` (`:17487`) and `_do_truncate` (`:17521`).

Extents enter a write context's `old_extents` only through `ExtentMap::punch_hole` (`:4386–4440`)
and `set_lextent` (`:4447–4458`). Inside punch_hole each dropped lextent creates an `OldExtent`
(`:4402–4435`) whose blob reference is put at that point (`OldExtent::create` → `put_ref`, `:2986–2995`, verified). So the physical release is computed when
the extent map changes, before `_wctx_finish` runs. That matters for §4.

The other `alloc->release` calls do not free user data:
- fsck and repair (`:11182`, `:11262`; `fm->release` `:11647`, `:19140`, `:20623`);
- the unused remainder of a preallocation (`_do_alloc_write`, `:16921`);
- the discard callback (`:5672`).

| path | how it reaches `_wctx_finish` | class |
|---|---|---|
| overwrite, big path (`_do_write_big` punch_hole `:16684`, `:16742`) | `_write` → `_do_write` (`:15754`, `:17441`) | **destroys user data** |
| overwrite, small path, new or reused blob (`:16305`, `:16367`, `:16423`) | same | **destroys** (the dropped range; a partially referenced AU is not released, see §3.4) |
| overwrite through either deferred in-place path (`set_lextent` `:16276`, `:16548`) | same | **destroys, but releases nothing**: the old lextent's AU is still referenced by the new lextent of the same blob. Only a copy can keep the old bytes (§2) |
| `writefull` | the OSD issues `truncate(0)` or `truncate(len)`, then `write(0, len)` (`PrimaryLogPG.cc:6805–6810`, verified) | **destroys** (truncate + write) |
| truncate (OP_TRUNCATE `:15775`) | `_truncate` → `_do_truncate` (`:17554`) | **destroys** |
| zero / punch-hole (OP_ZERO `:15762`; OSD `CEPH_OSD_OP_ZERO` → `t->zero`, `PrimaryLogPG.cc:6851`, verified) | `_zero` → `_do_zero` (`:17463`) | **destroys** |
| object remove (OP_REMOVE `:15781`) | `_do_remove` → `_do_truncate(0)` (`:17582`) | **destroys**. Already vaulted by the move on the primary and the retainer: the move leaves a placeholder, and the remove is a no-op (phase3.md) |
| OP_CLONE onto an existing target (snapshot rollback) | `_clone` → `_do_truncate(newo, 0)` (`:18027`) | **destroys** the target |
| OP_CLONERANGE2 | `_clone_range` → `_do_zero` (`:18147`) or `_do_write` (`:18154`) | **destroys** the target range |
| clone removal at snap trim | `_do_remove` of the clone → `_do_truncate` → shared-blob `put_ref` reaching zero (`:17101–17118`) | **destroys** the clone's unique blocks |
| compressed-blob garbage collection | `_do_gc` (`:17276–17329`): reads live ranges, rewrites them into a new blob through a fork of the write context, and releases the old blob | **relocation, content preserved**. The old compressed blob can also hold bytes that the user had already overwritten (a compressed blob is released only as a whole, `get_release_size`, `bluestore_types.h:947–956`). Those were destroyed earlier, when their lextent was dropped (§3.4) |
| GC of fragmented mutable blobs (`above_blob_threshold`, `:16403–16420`) | same `_do_gc` | **relocation** |
| deferred replay at mount (`_deferred_replay`) | none: it re-applies writes already decided and committed | n/a, no release |
| fsck / repair | own `fm->release` / `alloc->release` | n/a, offline |
| ReplicaVault's own releases (future reclaimer), and every meta-collection object (osdmaps, superblock, vault entries) | `_do_write`/`_do_truncate` on meta | **never retain** (rule R0, §3) |

`_rename` cannot destroy a target: it returns `-EEXIST` if the target exists (`:18184–18185`,
verified). `setattr`/`rmattr`/omap ops have no extents (OP list `:15742–16040`, verified). Omap and
xattr overwrites are the known gap (out of scope).

**The relocation trap** in the candidate design comes from allocations that carry old content.
There is exactly one such path: the GC path's `_do_alloc_write(txc, c, o, &wctx_gc)` (`:17320`).
Every data allocation goes through `_do_alloc_write` (`alloc->allocate` `:16907`;
`txc->allocated.insert` `:17013`). The other `allocate` calls are label, freelist init, fsck,
`inject_leaked` and stats (`:6811`, `:7137–7140`, `:11172`, `:11211`, `:11596–11608`, `:19154`,
verified by grep). There is no zoned cleaner in this tree (only the freelist-type check, `:7125`).
`_clone` with `bluestore_clone_cow=false` (`:18028–18035`) also copies data into new allocations,
but only into a *new* object, the clone. That is not a relocation of existing content.

## 2. In-place paths

### 2.1 Where BlueStore overwrites live data in place

Both in-place paths need a **mutable** blob. A blob is mutable only if it is neither compressed nor
shared (`bluestore_types.h:600–602`). **Shared (snapshotted) and compressed blobs are never
overwritten in place.**

| path | condition (verified) | old bytes readable at |
|---|---|---|
| **A. small chunk-aligned deferred overwrite**, `_do_write_small` `:16216–16281` | only for writes **shorter than `min_alloc_size`** (`ceph_assert(length < min_alloc_size)` `:16062`). The blob is mutable, not offset-skewed (`:16129–16133`), and the chunk-aligned range is allocated (`:16217–16220`). **No `prefer_deferred_size` test.** It runs in place on every device class | before `set_lextent` at `:16276`: the extent map still maps the range to the old blob, so `_do_read(c, o, b_off-range)` returns the old bytes. That is what the head/tail pre-reads at `:16225–16250` already do for the padding |
| **B. big deferred overwrite**, `_do_write_big` `:16598–16673` with `BigDeferredWriteContext::can_defer` `:16446–16480` and `apply_defer` `:16482–16499` | `prefer_deferred_size` ≠ 0; chunk `l ≤ 2 × prefer_deferred_size` (`:16598–16599`); a mutable blob; `blob_aligned_len() < prefer_deferred_size` and allocated (`:16471–16473`). **And the write must not cover a whole pextent**: `apply_defer` falls back to a regular write if it does (`:16487–16497`) | inside `_do_write_big_apply_deferred` (`:16501–16562`), before `set_lextent` at `:16548` |
| small write into **unused** blocks of an allocated blob (`:16155–16202`) | needs the `unused` bitmap, i.e. `min_alloc_size ≠ block_size` (`:16431`) | not an overwrite: unused chunks hold no live data. Never used on this cluster (4 KiB = 4 KiB) |

New allocations written through the deferred path (`_do_alloc_write`, `data_size < prefer_deferred_size`,
`:17047–17058`) are **not** in place: they go to fresh blocks.

**Read coherence for a copy (verified).** A txc with deferred writes reaches `_txc_finish` only after
the deferred I/O is done:
- `STATE_KV_DONE` → `_deferred_queue` → `STATE_DEFERRED_CLEANUP` → `_txc_finish` (`:14237–14255`);
- `_txc_finish` is where the buffers' `finish_write` runs (`:14489`).

So until a block's pending deferred write reaches the disk, its new bytes are in the buffer cache,
and `_do_read` returns them. A copy taken through `_do_read` is coherent. Raw `bdev->read` would not be.

### 2.2 Which writes take which path (verified options, inferred routing)

- `_do_write_data` splits a write at `min_alloc_size` boundaries (`:17148`). The aligned middle goes
  to `_do_write_big` and the sub-AU head and tail to `_do_write_small` (inferred; at `:17148`
  I read only the entry).
- With `min_alloc_size` = 4 KiB (`global.yaml.in:4497–4511`), **4 KiB-aligned client I/O never takes
  path A**. Path A is for unaligned sub-4 KiB writes only.
- Path B is the HDD-default path: `prefer_deferred_size_hdd` = 64 KiB, `_ssd` = 0
  (`global.yaml.in:4546–4560`); `max_blob_size_hdd` and `_ssd` = 64 KiB (`:4718–4730`). On HDD,
  every overwrite shorter than 64 KiB into an existing mutable blob goes in place, unless it covers a
  whole pextent. A 64 KiB-aligned write into a 64 KiB blob is not deferred (`<`, not `≤`, at `:16471`).
- On SSD (0), path B is off and every aligned overwrite allocates new blocks and releases the old ones.

### 2.3 What the attacker can change

All of these are runtime options:
- `prefer_deferred_size{,_hdd,_ssd}` (observer `:5729–5731`, applied in `_set_alloc_sizes` `:5794–5796`, `:6988–6998`, verified);
- `bluestore_max_blob_size*` (`_set_blob_size` `:5932`, verified);
- `bluestore_compression_mode` (`_set_compression` `:5831`);
- `bluestore_clone_cow`, `bluestore_zero_block_detection` (read at each use, `:18028`, `:16307`).

With `prefer_deferred_size` = 1 MiB and the default 64 KiB blobs, every overwrite of a chunk inside
an allocated mutable blob goes in place, except one that covers a whole pextent. Raising
`max_blob_size` as well (for example to 4 MiB) makes the chunk `l` up to 4 MiB (`:16589–16590`), so
nearly every overwrite goes in place. `min_alloc_size` is fixed at mkfs (the brief; options
`:4483–4511` have `create` semantics, inferred). Forced compression makes every new blob immutable,
which pushes retention onto the copy path (§3.4).

**Consequence:** a copy-on-first-touch design that follows BlueStore's choice of path has a copy share
the attacker controls. §3.6 proposes to take that choice away from the attacker.

### 2.4 Measured on the dev cluster (pgd build, path counters only)

The one-off `ow-p1-paths.sh` (scratchpad, copy in `/data/ow-p1-paths.sh` on node5):
- 2 GiB RBD image in `rvrbd`, filled with 4 MiB sequential writes;
- then `rbd bench` overwrites: random 4 KiB (256 MiB), random 64 KiB (512 MiB) and sequential 1 MiB (1 GiB);
- under `bluestore_prefer_deferred_size_hdd` = default (64 KiB), 0 (SSD-class emulation) and 1 MiB (attacker);
- BlueStore counters summed over 6 OSDs (`ceph tell osd.N perf dump bluestore`); config removed and image deleted afterwards.

Each overwrite run reaches the OSDs as about 3 × the client ops (size 3), and every one was a `write_big`
(4 KiB-aligned; `write_small` = 0 in all runs, as §2.2 predicts). "In place" is
`write_big_deferred`, "new allocation" is the rest:

| setting | rand 4 KiB | rand 64 KiB | seq 1 MiB |
|---|---|---|---|
| default, HDD (64 KiB) | **195,894 / 195,894 in place (100 %)**; 81 IOPS | 0 / 24,576 in place: all new allocations (64 KiB covers the whole blob, `<` at `:16471`) | 0 / 49,152 in place |
| `prefer_deferred_size_hdd=0` (SSD-class) | **0 / 196,026 in place**: all new allocations; 589 IOPS | 0 / 24,576 | 0 / 49,152 |
| **attacker, 1 MiB** | **185,244 / 195,903 in place (94.6 %)**; 75 IOPS | 0 / 24,576: each write covers a whole 64 KiB pextent, so `apply_defer` falls back (`:16487–16497`); the new blocks go through the deferred path (`write_new` = 0, data < 1 MiB, `:17047`) | 0 / 49,152 |

Reading:
- On HDD defaults, **every** 4 KiB random overwrite is in place. Under copy-on-first-touch that is a
  100 % copy share for database-like RBD workloads (o02).
- At 1 MiB the share is 94.6 %, not 100 %. The SSD-class run just before it had relocated many 4 KiB
  blocks into single-AU pextents, which a 4 KiB write then covers whole (inferred from
  `apply_defer`; the runs share one image in sequence).
- The 7× IOPS gap between in-place and new allocation on 4 KiB random writes (81 vs 589) is
  **"path share only"**: Debug build, one HDD, and a different image state per run. It does
  suggest that redirect (§3.6) may not cost HDD write latency here. Read-side fragmentation was not
  measured.
- Raw files: node5 `/data/ow-p1/` (counter dumps before and after each run, plus the `rbd bench` output).

## 3. Epoch tracking (question 1)

### 3.1 The candidate (W_E), evaluated

Each point is where the candidate as written can under-retain, with the fix:

1. **Granularity: use `block_size`, not `min_alloc_size`.** In-place writes are chunk-aligned
   (`chunk = max(block_size, csum_chunk)`, `bluestore_types.h:617–619`), not AU-aligned. On an OSD
   with `min_alloc_size` = 64 KiB (any OSD created before Pacific, per the threat report Q4b),
   path A rewrites one 4 KiB chunk of a 64 KiB AU. If the whole AU then enters W_E, a later
   overwrite of a neighbouring chunk in the same epoch skips retention: under-retention.
   - **Fix:** W_E at `block_size` (4 KiB), with a unit set only when it is **entirely** rewritten
     (fresh allocation, or an in-place chunk write).
   - A release is "intermediate" only if **every** unit of the released AU is in W_E.
   - Release granularity is `max(csum_chunk, min_alloc_size)` (`get_release_size`, `bluestore_types.h:947–956`).
   - On this cluster block = AU = 4 KiB, so the two coincide, but the code must not assume it.
2. **Relocation: exactly one path, GC** (§1). `_do_gc`'s allocations (`wctx_gc`, `:17286–17287`,
   `:17320`) must not enter W_E. `WriteContext::fork` copies the options (`:17287`), so a
   non-encoded `bool relocation` on `WriteContext` set in `_do_gc` is enough. No other allocation
   carries old content.
3. **Partially referenced AUs are never released.** An overwrite of part of an AU that another
   lextent still uses (unaligned object tails, sub-4 KiB writes into a new blob, `:16425–16434`) drops
   the old lextent but frees nothing. The candidate retains only at release, so it misses those bytes.
   **Fix:** copy them when the lextent is dropped (§3.4).
4. **Compressed blobs** are released only as a whole (`get_release_size` returns the logical length,
   `bluestore_types.h:948–950`). A partial overwrite in epoch E1 drops a lextent and frees nothing.
   The blob may be freed in E2, by GC or by the last overwrite. At that point the E1 mapping
   "object X, offset O → these bytes" is gone. Retaining the blob in E2 does not restore X's E1-start
   state. **Fix:** copy at lextent drop (§3.4); never retain a compressed blob physically.
5. **Holes, size and creation (the blocking one).** The candidate retains old *blocks*, so it can
   only restore bytes that existed at the epoch start. It **cannot restore**:
   - a range that was a **hole** at the epoch start and was filled during the epoch: the new block
     enters W_E, and a later overwrite frees it;
   - the **size**: an append beyond the epoch-start size destroys nothing, so nothing records the old
     size; a later truncate sees the extended size;
   - **creation**: an object created during the epoch has no epoch-start state at all.

   This breaks Q3 ("exact epoch-start content (data, size)") **without any crash**. It is common on
   RBD: guest filesystems write new data into never-written blocks, which are holes in the RADOS
   object. The per-4 KiB-block checksums the gate asks for would catch it. After a crash it is worse:
   a hole filled before the crash and overwritten after it is retained with the *intermediate* bytes,
   so restore returns wrong data rather than zeros.

   **Fix:** a durable record per (object, epoch) holding the epoch-start size, whether the object
   existed, and the ranges that were holes and have since been filled. It is written in the same txc
   as the first change.
6. **Epoch roll.** Read the epoch under W_E's lock at each decision. W_E is cleared under the same
   lock at the roll. Anything allocated after the roll holds post-start content, so freeing it is
   safe. Anything allocated before the roll is not in the new W_E, so it is retained (over-retention
   only). No per-txc pinning is needed (inferred from the argument; the unit test "epoch roll" checks it).
7. **Restart.** W_E empty ⇒ over-retention only, **once fix 5 is in**. Without it, a restart can
   produce *wrong* restores (point 5).

### 3.2 The recommended design: a logical retention record replaces W_E

With fix 5 in place, the record already says, for each object and epoch, which logical ranges have
been retained or were holes, and the epoch-start size. That is enough to decide retention by itself:

> **Rule.** An op that changes a byte range D of an existing user object X (by write, zero,
> truncate, remove, or clone onto it) retains `U = D ∩ [0, size0) − covered(R)`.
> - `R` is the record for (X, X's nid, current epoch E).
> - `covered(R)` is the union of R's retained ranges and R's hole ranges.
> - `size0` is R's epoch-start size.
>
> If R does not exist, the op is X's first change in E, and it creates R with
> `size0 = X.size` and `existed0 = X.exists` before the op.
> Holes inside U are recorded as holes; data inside U is retained (zero-copy or copy, §3.4).

Why it cannot under-retain (inferred argument; RVOverwriteTest checks each step):
- a byte's epoch-start value can only be lost by an op that changes it;
- every such op goes through `_do_write`, `_do_zero` or `_do_truncate`, the only callers of `punch_hole` on a user object outside GC (§1);
- the first such op in E finds the byte uncovered and retains it, or records it as a hole;
- its record update and the op are in **one txc**, so one KV batch;
- later ops in E find it covered and leave it alone.

GC never changes logical content, so it needs no rule. **The relocation trap cannot occur.**

**Restart and crash:** the record is on disk, so after a restart the rule behaves exactly as before.
The design has no in-memory state that matters for correctness, and **a restart does not even cause
over-retention**. The brief's "remount mid-epoch (over-retention only)" test still applies; under
this design it should show *no* extra retention.

**What W_E would still be good for:** a fast path that skips the record lookup. That is not needed:
- the lookup is a cached onode in meta (one RocksDB get on a miss, inferred);
- it is needed anyway for the first touch of each object in each epoch;
- its later checks are in-memory interval tests.

**Memory.** For the record, the meta collection's onode cache: one onode per object touched per epoch,
evicted like any other.

For comparison, the candidate's W_E at 4 KiB units:
- **plain bitmap:** 1 TB → 2^28 bits = **32 MiB**; 10 TB → **320 MiB** per OSD, regardless of load;
- **sparse** (`interval_set` / btree map, ~48–64 B per interval, inferred from node sizes): proportional to the number of runs written in one epoch. A 10-minute epoch of random 4 KiB writes at 5,000 IOPS gives 3 M runs ≈ 150–190 MiB. Sequential writes coalesce to almost nothing;
- **two-level bitmap**, with 4 KiB pages allocated on first touch: ≤ 32 MiB/TB, and ≈ 4 KiB per 128 MiB touched. This is the best of the three, if W_E is wanted at all.

**Cost of the record** (report-only numbers for Phase 3):
- one metadata write per object per epoch at its first change, including pure appends (for `size0`);
- one omap key per hole range filled.

For RBD this is per 4 MiB object per epoch, which I expect to be small next to the data writes
(inferred).

### 3.3 What the record is, without a format change

A **vault onode** in the meta collection's vault namespace, as the zc entries are (`hobject_t::POOL_META`,
`VAULT_NSPACE`; pgd: `ReplicaVault.cc:363–365`, verified):
- name: a new reason tag in the existing name scheme, carrying (pool, hash, object name, snap, **nid**, epoch). The **nid** is there so that a delete-and-recreate within the epoch cannot mix two incarnations (§4.3);
- **data**: its extent map, at the object's own logical offsets, holds the retained bytes. Zero-copy entries reference the released physical extents through a new, unshared blob (§4.1); copy entries are ordinary writes into the vault onode;
- **xattrs**: `rv.ow.size0`, `rv.ow.existed0`, `rv.ow.epoch`, `rv.ow.src` (pool, oid, snap, nid), `rv.ow.created_at`. These go on the vault onode, not on the user object (rule 4);
- **omap**: one key per hole range (`hole.<offset hex>` → length), merged when adjacent.

All of these are existing encodings in existing prefixes. No new RocksDB prefix, no onode, blob or
shared-blob change, no version bump. **Q1: no format change needed.**

### 3.4 Zero-copy vs copy, per changed range

For each lextent L of X that overlaps U (from `fault_range` + `seek_lextent` before any change):

| L's blob | U-part of L | retention |
|---|---|---|
| plain (mutable, uncompressed, unshared) | AUs fully inside the U-part | **zero-copy**: the AU is released by this op (sole user, use tracker), as long as no in-place path overwrites it (§3.6) |
| plain | partial AU at either edge | **copy** the edge bytes (≤ 2 × 4 KiB per range) |
| shared (a live snapshot clone also references it) | any | **copy** for the spike (the bytes survive in the clone, but restoring X from the clone would need cross-object restore). Optimisation for later: zero-copy for AUs whose `ref_map` count drops to zero, using the same `ref_map` test as the sole-owner unshare (pgd patch 0009, `_onode_sole_owner`) |
| shared, at clone removal (snap trim) | AUs reaching ref 0 | **zero-copy** under the clone's own record (X@snap, nid, E) |
| compressed | any | **copy** the logical bytes (decompressed by `_do_read`); the blob itself is always freed physically |

**When the copy reads happen:** in a pre-pass at the top of `_do_write`, `_do_zero` and
`_do_truncate`, before the extent map changes, through `_do_read`. That read is coherent (§2.1).
`_do_gc` calls `_do_write_data` directly (`:17302`), so GC never runs the pre-pass.

The pre-pass also records, per zero-copy AU:
- its pextent;
- its blob-relative offset;
- the csum slice.

It has to: once `punch_hole` has run, the old blob's pextents are marked invalid (`OldExtent::create` → `put_ref`, `BlueStore.cc:2986–2995`, verified; then `release_extents`, `bluestore_types.h:968`, inferred from its declaration).

In `_wctx_finish`, a released extent that matches a planned zero-copy AU is **not** inserted into
`txc->released`. It goes into the vault blob instead, with the statfs moved from X's pool to meta
(zc's two-pool delta, `notes/zc/phase2.md`). A planned AU that is *not* released is a planning
error: it is counted and logged, and the unit tests require the count to be 0. Its bytes are still
on disk, since they were not freed, and the in-place guard (§3.6) has kept them from being
overwritten.

### 3.5 Shared and compressed blobs: how often

Report-only. Every RBD pool with live snapshots, and every pool with compression on, hits the copy
path. On RBD without snapshots or compression, expect only the partial-AU edges (≈ 0 for 4 KiB-aligned
guests). Measured per scenario in Phase 3.

### 3.6 In-place overwrites: redirect instead of copy (decision for Vlad)

At both in-place sites (§2.1 A and B), when the target range is not yet covered by R:
- **(i) copy-on-first-touch** (the brief's design): `_do_read` the old bytes, write them into the
  vault onode in the same txc, then let the in-place write proceed. Cost per first touch: a read
  (often an HDD random read) and an extra write of ≥ 4 KiB. Its share is what §2.3's attacker controls.
- **(ii) redirect-on-first-touch** (proposed): **refuse the in-place path** for an uncovered range,
  so the write takes the ordinary allocate-and-release path. For path B that is `will_defer = false`;
  for path A, falling through to blob reuse or a new blob. The old AUs are then released and
  retained zero-copy.
  - **No extra read and no extra write.** A new small allocation still goes through the deferred path
    (`:17047`), so HDD write latency keeps its WAL shape (inferred).
  - Later overwrites of the same range in the same epoch are covered, so they go in place as usual.
  - **The attacker's `prefer_deferred_size` / `max_blob_size` no longer affect retention**, only performance.
  - The cost is **fragmentation**: a 4 MiB RBD object whose 4 KiB blocks are first-touched at random
    ends up in up to 1,024 pextents. That hurts later sequential reads on HDD, and adds extent-map
    and blob metadata.

I'd build (ii) as the default and keep (i) as an option (`rv_ow_inplace=redirect|copy`), so Phase 3
can measure both. (i) is needed anyway for the copy fallbacks of §3.4. Q4's gate asks for the
zero-copy/copy share under the attacker config; with (ii) I expect it near 100 % zero-copy, and with
(i) near 0 % on HDD.

## 4. Where retained extents live, and restore (question 3)

### 4.1 The zero-copy vault blob

A new, unshared `bluestore_blob_t` in the vault onode, created in the meta collection
(`c->new_blob()`, the meta `Collection`):
- `extents` = the released pextents, in blob order;
- `logical_length` = their total;
- `FLAG_CSUM` with the old blob's `csum_type` and `csum_chunk_order`, and `csum_data` = the old
  blob's slice for those blob offsets. This is exact, because the AU is a multiple of the csum chunk
  (`get_release_size` ≥ chunk, `bluestore_types.h:951–955`);
- no `FLAG_SHARED`, no `unused` bitmap (none on this cluster; if the old blob has one, slice it).

The vault onode's lextent: `logical_offset` = X's offset O, `blob_offset` = O minus the AU's start
inside the new blob, `length` = the U-part. Several AUs from one op go into one blob when they are
contiguous in O, and into one blob each otherwise. Same encodings as any written blob.

**fsck and the allocator rebuild (the z01/g07 question).** Inferred, to be confirmed by o06:
- the vault onode is an ordinary onode in meta with an ordinary blob;
- fsck walks every collection, meta included, and counts its extents as allocated, the same as the zc vault entries (z01 ×10, g07 ×10 passed with renamed onodes in meta);
- the NCB rebuild (`read_allocation_from_onodes`) walks every onode key regardless of collection (pgd/design.md §4, verified there).

There is no shared blob between collections, so fsck's same-pool assert (`:9879–9880`, verified) is
not involved. Statfs:
- `allocated` moves from X's pool to meta;
- `stored` grows in meta by the lextent lengths;
- X's pool loses `stored` as on any overwrite.

fsck recomputes per-pool statfs from onodes (phase2.md), so the move must be exact. The unit tests check it as RVMoveTest does.

### 4.2 Restore

The state of (X, nid) at the start of epoch E:
1. **Base:** X's current content if the onode with that nid is live; otherwise the deleted-object vault entry with that nid (zc move keeps the onode and so its nid, inferred from `move_onode_to`, phase2.md).
2. **Overlay** every record R(X, nid, E') for E' ≥ E, **newest first**, so that older records win:
   - retained data at its offsets;
   - hole ranges as zeros;
   - then size = `size0` of the oldest record;
   - if that record has `existed0 = false`, the object did not exist.

Truncations need nothing more: the truncated data is retained like any destroyed range, and `size0`
restores the length. The spike's restore script reads the vault onode with the OSD stopped
(`ceph-objectstore-tool`, as `vault-scan.py` does), uses `fiemap` to find the retained ranges and
the hole omap for the holes, and compares the result with the client's epoch-start checksums.

### 4.3 Identity: the nid, and two edge cases

- **Delete, then recreate in the same epoch.** The new incarnation has a new nid (`_assign_nid`), so it gets its own record and cannot pollute the old one's.
- **Recovery or backfill re-pushes onto a stale copy** (temp object + rename: a new nid on that OSD).
  The chain of records on that OSD restarts. The authoritative copy's chain lives on the OSD that
  had it. For the spike: restore across all retaining OSDs, and note it. Not a gate case.

## 5. Which OSDs retain

Keep F1's roles: the primary, and `retainer_osd() == whoami` (pgd `ReplicaVault.cc:83–97`, decided at
`ReplicatedBackend.cc:544–554` for the primary and `:1158–1168` for repop, verified).

**Plumbing without touching `Transaction`** (`ObjectStore.h:141–168`, `:240–243`, verified: neither
`CollectionImpl` nor `queue_transactions` carries anything usable):
- a new virtual `ObjectStore::set_rv_retain(CollectionHandle&, bool)`, default no-op, with the zc
  `can_move_to_collection` (`ObjectStore.h:460`) as precedent. BlueStore stores it in its
  `Collection`, and `queue_transactions` copies it into the `TransContext` when the txc is created;
- the OSD calls it, under the PG lock, right before `queue_transactions` at the same three sites
  where F1 decides (submit, repop, recovery delete), with F1's own predicate;
- other writers on the collection use the last value. **The default for a fresh handle is `true`
  (fail-safe).**

Not encoded and not sent anywhere: it stays local, as F1's choice does.

**Estimated cost: half a day.** That is under the brief's one-day limit, so I plan to build it. If it
slips, the fallback is every holder retains, with capacity ×1.5 at size 3.

## 6. Epoch clock (placeholder)

`E = floor(ceph_clock_now() / rv_epoch_seconds)`, with `rv_epoch_seconds` = 600 for the spike. It is
read under the record lock at each decision (§3.1.6), and records are named by E.

**Attacker notes for the real clock** (out of scope here, recorded for the reclaimer phase):
- `rv_overwrite_retention` and `rv_epoch_seconds` are config the attacker can set. Turning retention off, or changing the epoch length, must be non-runtime (`flags: startup`) and covered by the command-surface audit.
- A short epoch does not lose data; it multiplies capacity, which is the capacity attack.

## 7. Interaction with existing hooks

- **Object delete.** The move (zc) still runs first on the primary and retainer, and the remove is a no-op on the placeholder (phase3.md). The pre-pass sees `!o->exists` and does nothing.
  - On a non-retaining replica, the remove runs `_do_truncate`; with `rv_retain=false` nothing is kept, as today.
  - With the every-holder fallback, a rank-2 remove would retain the extents as an overwrite record. That needs a rule: skip the pre-pass for `_do_remove` when F1 did not vault, to keep F1's delete roles.
- **Delete after overwrites in the same epoch.** The overwrite records stay keyed by nid. The deleted entry keeps the nid, so restore(E) = deleted entry + R(X, nid, E). Unit test "delete after overwrite".
- **Pool deletion** retires collections (pgd). Records live in meta, so they are unaffected. Restore of a retired object uses the retired collection's onode as the base.
- **Stray removal / size reduction** (pgd Loop A move): the moved onode keeps its nid, so records still apply. The copy fallback writes a new object, and its new nid starts a new chain. That is fine, because copies are made only at PG removal.
- **Snap trim:** clone removal is a `_do_remove` of the clone → its unique AUs are retained zero-copy under (X@snap, nid, E). o07 checks this.

## 8. The design to build, cost, and my go/no-go estimates

**Build, on `replicavault-ow`, behind `rv_overwrite_retention` (default off):**
1. `set_rv_retain` + txc flag + the three OSD call sites (½ day).
2. The record (vault onode, xattrs, hole omap) and the pre-pass in `_do_write`/`_do_zero`/`_do_truncate` (1 day).
3. Zero-copy diversion in `_wctx_finish` into a vault blob with the csum slice, and the two-pool statfs (1 day).
4. Copy fallback (compressed, shared, partial AU), and the in-place guard in `_do_write_small` / `_do_write_big` with `rv_ow_inplace=redirect|copy` (½ day).
5. Log lines `path=release` / `path=inplace` / `path=copy` from the commit callback, like the vault line.
6. RVOverwriteTest (the brief's 11 cases, plus "hole fill then overwrite", "append then truncate", "create in epoch" and "restart after a hole fill"), each with a deep fsck; RVMoveTest 10/10.

That is about 3½ days of code against the 3 the brief allots, so it is tight. If needed, the first
cut drops the shared-blob optimisation (already copy) and `rv_ow_inplace=copy`.

| question | estimate | why |
|---|---|---|
| **Q1** epoch tracking, no format change, never under-retains | **GO (likely)** | the logical record uses existing encodings (§3.3); the argument (§3.2) needs no in-memory state; the relocation trap does not arise. Risk: the in-place guard and the zero-copy plan must agree exactly (§3.4 planning error count) |
| **Q2** capacity bounded | **GO (likely)** | ≤ unique bytes first-changed per epoch, plus the AU edge slack, **plus one record per touched object per epoch**. With redirect, also **fragmentation**, which costs no capacity but costs HDD reads |
| **Q3** exact restore | **GO only with the record** (§3.1.5); the candidate as written is **NO-GO** on holes, size and creation | needs a restore script using `fiemap` + the hole omap |
| **Q4** zero-copy share; complete under the attacker config | **GO (likely)**: ≈ 100 % zero-copy on 4 KiB-aligned RBD without snapshots or compression, in both device classes, with redirect. With copy-on-first-touch: ≈ 0 % zero-copy on HDD, and attacker-controlled | §2.3, §3.6, §2.4 measurements |

**Decisions for Vlad (STOP):**
1. Accept the logical-record design (§3.2) in place of the in-memory W_E? It changes the brief's `OW_CRITERIA` text only in the "remount" item (expect *no* over-retention) and adds restore cases for holes, size and creation.
2. Redirect (ii) as the default for in-place paths, with copy (i) as an option to measure (§3.6)?
3. Shared blobs: copy for the spike (§3.4), with the ref-count zero-copy left as an optimisation?
4. `[slack]` for the Q2 criterion: I propose one `min_alloc_size` per end of each retained contiguous range (≤ 8 KiB per range), plus the record metadata, reported separately.
5. Environment (`notes/log.md`): SSD option (b), fio, and the space left on the OSDs.
