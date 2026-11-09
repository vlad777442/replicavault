# ReplicaVault — overwrite-retention spike (instructions for Claude Code)

You are helping Vlad (PhD student, GSU) with **ReplicaVault**, a Ceph prototype that keeps hidden, bounded-lifetime copies of destroyed data so that an attacker with Ceph admin credentials cannot destroy it irreversibly.

**Where the project stands.**

1. **Pilot, correctness and zero-copy studies** (`results/GATE_REPORT.md`, `results/phase2/PHASE2_REPORT.md`, `results/zc/ZC_REPORT.md`): object deletes are vaulted on the primary and one retaining replica, by moving the onode into a vault namespace of the meta collection.
2. **PG-level destruction** (`results/pgd/PGD_REPORT.md`, gate accepted Nov 2): pool deletion retires PG collections, and stray removal, size reduction and recovery deletes are vaulted. The sole-owner unshare brought the copy share to 0 %. Ceph branch `replicavault-pgd`, commit `01d1398`; patch series `ceph-patch/pgd/`.

**What is not covered: overwrites.** In-place and intermittent (partial) encryption is mainstream ransomware behavior, and on RBD it reaches RADOS only as overwrites. So do truncate, zero and `writefull` from an attacker with credentials. Snapshot trimming is also not retained.

**The idea under test.** BlueStore frees overwritten, truncated, zeroed and snapshot-trimmed blocks through one point: `txc->released.insert(...)` in `_wctx_finish` (`src/os/bluestore/BlueStore.cc:17132` at tag v19.2.3, verified by Vlad's reviewer). If ReplicaVault keeps those blocks instead of freeing them, it retains every destroyed byte with one mechanism, zero-copy. Overwrites that BlueStore performs **in place** need a copy of the old bytes first:
- the chunk-aligned deferred overwrite in `_do_write_small` (`:16216`);
- big writes under `prefer_deferred_size`, via `BigDeferredWriteContext::can_defer` (`:16446`) in `_do_write_big` (`:16564`).

Defaults at v19.2.3: `min_alloc_size` 4 KiB on HDD and SSD, `prefer_deferred_size` 64 KiB on HDD and 0 on SSD (`src/common/options/global.yaml.in:4497–4560`).

Capacity is bounded by **epochs**. Each block is retained at most once per epoch, so the vault holds each block's state as of the epoch start, and versions written and overwritten within an epoch are not kept.

**This phase is a timeboxed spike: 7 working days, ending by November 20.** Its purpose is a go/no-go decision, not a finished feature. It answers four questions, which are the gate:

1. Can the epoch be tracked **without an on-disk format change**, in a way that can never under-retain?
2. Is the **capacity** bounded as designed, and what does it come to on realistic workloads?
3. Can every overwritten object be **restored** exactly to its state at the epoch start?
4. What share of retained bytes takes the **zero-copy path** rather than the copy path, on SSD-class and HDD-class settings? Does the copy path still retain everything when an attacker forces in-place writes through config?

If the answer is no-go, the fallback is snapshot-trim retention, and the paper states overwrites as a non-goal. Vlad makes that call.

Read first:
- `results/pgd/PGD_REPORT.md`, `notes/pgd/design.md`;
- `notes/zc/phase2.md` and `notes/zc/phase3.md`, for how the move and the vault namespace work;
- the sole-owner unshare in `ceph-patch/pgd/`, which reuses `_do_remove`'s ref_map test;
- `notes/ow/threat-research-2026-11-08.md`, the threat-model research report (Vlad adds it). Its Q2 table and Q4 section motivate this phase.

---

## Ground rules

1. **Dev cluster only.** Use only the vstart cluster in `notes/environment.md` (node5, fsid `649c7dbd-9a72-4230-b833-a0afdc807b65`, unless Vlad has recreated it; then record the new one). Never touch a cluster configured in `/etc/ceph` or managed by cephadm. Check the `fsid` before every destructive command.
2. **Frozen files stay frozen:**
   - all `*_CRITERIA.md`;
   - every `docs/revision-*.md`;
   - every existing file under `results/`.

   New results go under `results/ow/`, new notes under `notes/ow/`. `OW_CRITERIA.md` is frozen once committed. If you think a frozen criterion is wrong, say so in the report.
3. **No on-disk format change.** No new RocksDB prefix, no change to onode, blob, shared-blob or extent encodings, no format version bump. New keys under existing prefixes, such as omap in the meta collection's vault namespace, are allowed as before. If a design needs a format change, **stop and report**: that answers question 1 by itself.
4. **Limits.**
   - Changes are expected in: `_wctx_finish`, the deferred-overwrite paths of `_do_write_small` and `_do_write_big`, `_do_truncate`, `_do_zero`, and the vault code (`ReplicaVault.cc`).
   - Do not change peering, PG log contents, scrub, backfill or replication messages. In particular, **do not add an encoded op or field to `ObjectStore::Transaction`**, because transactions travel in repop messages. Telling BlueStore "this OSD retains" must be a local, unencoded decision, made the way F1 makes it for deletes.
   - Do not add any attribute to user objects. Scrub compares attributes across replicas, and clients can list some of them.
   - Anything beyond that: stop and ask.
5. **Stop at every STOP.** Write your findings to `notes/log.md` and wait for Vlad.
6. **Cite code.** Every claim about Ceph behavior carries a `path:line` into the pinned tree and is marked **verified** (you read it) or **inferred**.
7. **Git.** Ceph changes go on branch `replicavault-ow`, created from `replicavault-pgd` (`01d1398`). Workspace changes go to `main`. Small commits, no force-push. Commit locally; push only when Vlad says to.
8. **Vanilla first.** Every new scenario runs on the `pgd` build first, to validate the script and record the baseline losses. Where vault checks don't apply, they are skipped.
9. **Check against the disk, never the log.** Count and verify retained extents with a disk scan, and compare content to checksums the client recorded.
10. **Crash timing scales with the operation.** Every crash run records whether its kill landed mid-workload.
11. **Never SIGKILL `ceph-objectstore-tool` or a mounted FuseStore.** Mount read-only where possible, unmount with `fusermount -u` before any cleanup, and never `rm -rf` through a mount (PGD_REPORT §4.2).
12. **Timebox.** If day 4 ends without a design that passes question 1, stop and report. A clear "no-go, and here is why" is a successful spike.

---

## Phase 0 — environment check (2 hours)

1. Confirm the cluster, the `fsid`, `bluefs_db_rotational: 0` on every OSD, and that the `pgd` binaries match `PGD_REPORT.md`. Record any change in `notes/environment.md`.
2. **SSD-class path.** The block devices on node5 are HDDs. Choose one of these and record which:
   - (a) If the spare SSD space allows, add one or two OSDs with SSD block devices, in a separate CRUSH root, for a size-2 test pool. That gives real SSD latency.
   - (b) Otherwise, emulate the SSD path on HDD OSDs by setting `bluestore_prefer_deferred_size_hdd=0`. This exercises the same code path, so the **path shares** are valid, but latency numbers are not. Label every such number "path share only".
3. **Guest filesystem.** Check whether `krbd` or `rbd-nbd` works on this host, so a real ext4 filesystem can sit on an RBD image. If neither works, emulate guest I/O with fio's `rbd` engine and 4 KiB-aligned writes, and say so.

---

## Phase 1 — design note (2 days, reading plus small experiments) — **STOP after this phase**

Write `notes/ow/design.md`, answering each question with citations.

1. **Release taxonomy.** List every path by which extents reach `txc->released`, and classify each one:
   - **destroys user data:** overwrite through the big path, truncate, zero, punch-hole, object remove, clone removal at snap trim (shared-blob `put_ref` reaching zero);
   - **internal relocation, content preserved:** compressed-blob garbage collection, any rewrite or defragmentation, the deferred-replay path, fsck or repair;
   - **ReplicaVault's own releases** (future reclaimer).

   Only the first class may be retained. For the second class, note the trap in question 3.
2. **In-place paths.** List every path that overwrites allocated, live data in place: deferred small writes, deferred big writes, and any other. For each one, say where the old bytes can be read inside the same transaction, before the deferred op is queued, for a copy on first touch. The head and tail pre-reads at `:16216` are a starting point. Check how `bluestore_prefer_deferred_size_*` and `bluestore_min_alloc_size` change which path a write takes. Note that these options can be set with `ceph config set` by the attacker; existing OSDs keep the `min_alloc_size` they were created with.
3. **Epoch tracking (question 1).** The candidate design, to evaluate rather than assume:
   - Each OSD keeps an **in-memory set W_E of physical blocks written during the current epoch E**, at `min_alloc_size` granularity (a bitmap or an exact sparse structure).
   - When a block is **freed**: if it is in W_E, free it normally, since it's an intermediate version. Otherwise **retain it zero-copy**.
   - When a block is **overwritten in place**: if it is in W_E, write normally. Otherwise **copy the old bytes into the vault first**, then add the block to W_E.
   - When a block is **newly allocated for new user data**, add it to W_E.
   - At each epoch boundary, W_E is cleared.
   - **After a crash or restart, W_E starts empty.** That can only over-retain, never under-retain, so W_E needs no persistence.

   Points to settle:
   - **The relocation trap.** Blocks allocated by an internal relocation, such as compressed-blob GC, carry old content and must **not** enter W_E. Otherwise a later overwrite in the same epoch would skip retention of pre-epoch data. Find every such path.
   - **Granularity.** W_E must be exact, or err toward "not written". A coarser granularity is unsafe: it would skip retention of untouched neighbours.
   - **Memory** of W_E per OSD, measured or estimated for a 4 KiB unit on 1 TB and 10 TB devices. Compare a plain bitmap with a sparse structure.
   - **Shared and compressed blobs.** What happens when the freed extent belongs to a shared blob (snapshot clones) or a compressed blob? Copy fallback is acceptable in the spike; report how often it happens.
   - **Alternatives.** If the candidate fails, propose an alternative and say whether it needs a format change.
4. **Where retained extents live, and restore (question 3).**
   - A retained extent must be addressable as "object X, logical offset O, length L, epoch E". The candidate is one vault onode per (object, epoch) in the meta collection's vault namespace. Its extent map references the retained physical extents through a new, non-shared blob, carrying the checksum slice of the old blob.
   - Check that this uses only existing encodings, and that fsck and the allocator rebuild count these extents as allocated (the z01/g07 question again).
   - Define restore: the object at the start of epoch E is its current content (or its deleted-object vault entry), overlaid with the retained extents of E. Truncations need the old size recorded.
5. **Which OSDs retain.** Keep the F1 rule: the primary and the acting-rank-1 replica. Find how the OSD layer can tell BlueStore, locally and without an encoded field, that this transaction's frees and in-place overwrites are to be retained. Reuse the mechanism F1 uses for deletes if possible. **If the plumbing costs more than a day, retain on every holder for the spike and say so.**
6. **Epoch clock.** The reclaimer phase will provide the monotonic per-OSD vault clock. For the spike, use `floor(ceph_clock_now() / rv_epoch_seconds)`, with a short epoch (for example 10 minutes), and note that it is a placeholder.
7. **Interaction with existing hooks:**
   - object deletes still go through the onode move;
   - pool deletion still retires collections;
   - a delete after overwrites in the same epoch must leave both the deleted object and its retained extents restorable.

End the note with the design you intend to build, its expected cost, and your own go/no-go estimate for each of the four questions.

**STOP.** Wait for Vlad's approval of the design before writing code.

---

## Phase 2 — pre-register and build (3 days) — after Vlad approves

1. **Pre-register.** Write `OW_CRITERIA.md` from the template below, fill in the bracketed parts from the approved design, show it to Vlad, and commit it **before any Phase 2 code**. Never edit it afterwards.

```
Overwrite-retention spike gate

GO if all of the following hold on the ow build:
- Q1 (epoch tracking): no on-disk format change; the under-retention argument
  in notes/ow/design.md holds, and every unit test in RVOverwriteTest.* passes,
  including the relocation case, epoch roll and remount.
- Q2 (capacity): in every o-scenario, retained bytes per epoch are at most the
  unique bytes first-overwritten in that epoch, plus [slack] for alignment;
  absolute numbers are reported for each workload.
- Q3 (restore): every object touched in o01-o04 is restored to its exact
  epoch-start content (data, size), matching client checksums recorded at the
  epoch start, on [the OSDs the approved design specifies], in every run,
  including runs with an OSD killed mid-workload.
- Q4 (path share): with the attacker's config (prefer_deferred_size set to
  1 MiB), retention is still complete; zero-copy and copy shares are reported
  for the SSD-class and HDD-class settings.
- Allocator: after a crash and a disk fill, no retained extent is on the
  persisted free list, and deep fsck is clean (o06, at least 5 runs).
- Regression: smoke, s01, s05, s06, z01 x3, g01, g07 x3 pass on the ow build.

NO-GO if any destroyed byte of an epoch-start state cannot be restored, if any
fsck error cannot be explained and fixed, or if the design needs an on-disk
format change.

Report only (no threshold): write latency p50/p99 against the pgd build, W_E
memory per OSD, the share of copy fallbacks (shared or compressed blobs), and
retained bytes against image size for each workload.
```

2. **Build** the approved design on `replicavault-ow`, behind an option that is off by default (for example `rv_overwrite_retention`). Keep the log-line format, with the new path names (for example `path=release` and `path=inplace`).
3. **Unit tests**, `ceph_test_objectstore --gtest_filter='ObjectStore/RVOverwriteTest.*'`, each followed by a deep fsck:
   - big overwrite (zero-copy);
   - small deferred overwrite (copy);
   - big deferred overwrite under `prefer_deferred_size`;
   - truncate, zero, punch-hole;
   - second overwrite of the same block in the same epoch (not retained again);
   - overwrite after an epoch roll (retained again);
   - remount mid-epoch (over-retention only);
   - relocation by compressed-blob GC (no under-retention);
   - clone removal at snap trim;
   - delete after overwrite;
   - a shared or compressed blob (copy fallback).

   The existing 10 RVMoveTest cases must still pass.

---

## Phase 3 — scenarios (2 days)

Each scenario goes in `scripts/scenarios/` and runs on the `pgd` build first. Record client checksums at the epoch start: per object, plus per 4 KiB block for RBD images. Use one epoch per run unless stated otherwise.

- **o01 — encryptor on a guest filesystem**, on an RBD image with ext4, or emulated (Phase 0.3). Fill a few thousand files of mixed sizes. Then run three variants:
  - full in-place encryption (read, encrypt, write back);
  - intermittent encryption: every other 1 MiB chunk, and a 10 % variant, as reported for PLAY and Akira;
  - write a new file and delete the original, with `discard` on and off.

  Restore every file's blocks to the epoch-start state.
- **o02 — database-like.** fio `rbd` engine, 4 KiB random writes with a zipf distribution over a 10 GiB image, for two epochs. Report retained bytes per epoch against unique bytes overwritten, and against image size.
- **o03 — sequential rewrite.** fio 1 MiB sequential overwrite of a whole image, twice per epoch. The second pass must retain nothing new.
- **o04 — RADOS-level attacker.** Through librados: `writefull`, `write` at offsets, `truncate`, `zero`, on a pool of mixed-size objects. Also `omap_clear` and `rmxattr`: these are expected **not** to be retained. Record them as the known gap; they do not fail the gate.
- **o05 — attacker config.** Rerun o02 and o04 after `ceph config set osd bluestore_prefer_deferred_size_hdd 1048576` (and the `_ssd` option). Retention must stay complete through the copy path. Report the copy share and the latency.
- **o06 — allocator**, built like z01 and g07: overwrite workload, SIGKILL an OSD mid-workload, restart (rebuild confirmed in its log), fill, check the free list, deep fsck, restore and verify. At least 5 runs; record where each kill landed.
- **o07 — snapshot purge.** An RBD image with three snapshots and partial overwrites. Purge the snapshots and wait until trimming completes. Every trimmed clone's unique blocks must be restorable through retained extents.

Then run the short regression listed in the gate.

---

## Phase 4 — report (half a day)

Write `results/ow/OW_REPORT.md`:

- the four questions, each with **GO** or **NO-GO** and its evidence (result files, run counts);
- the design as built, and how it differs from `notes/ow/design.md`;
- capacity per workload, path shares, copy-fallback share, W_E memory, and latency, with each number's limits stated plainly (Debug build, one host, emulated SSD path if 0.2(b));
- what is still uncovered (omap and xattr overwrites, anything else found);
- **a recommendation, stated plainly:** go (overwrite retention becomes v1 and replaces snap-trim retention) or no-go (fall back to snap-trim retention), with the reasons. Vlad makes the call.

Export the Ceph changes as a patch series to `ceph-patch/ow/`, and verify that it rebuilds from a clean v19.2.3 checkout.

---

## Out of scope for this spike

- The reclaimer: expiry, release of retained extents, the policy file, the vault clock, freeze, fail-closed. Retained extents simply accumulate; size the workloads so the disks don't fill, except in o06.
- Omap and xattr overwrite retention.
- Erasure-coded pools, and RGW-specific workloads beyond o04.
- Release-build performance numbers and multi-host runs.
- Any online restore tool. A spike script that reads with the OSD stopped is enough.