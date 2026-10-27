# ReplicaVault — PG-level destruction phase (instructions for Claude Code)

You are helping Vlad (PhD student, GSU) with **ReplicaVault**, a Ceph prototype that keeps hidden, bounded-lifetime copies of deleted data so that an attacker with Ceph admin credentials cannot destroy it irreversibly.

**Where the project stands.** Three studies are done and their results are in this repository:

1. **Pilot** (`results/GATE_REPORT.md`): a replica can hold hidden pre-delete data without disturbing peering, backfill, recovery or scrub.
2. **Correctness study** (`results/phase2/PHASE2_REPORT.md`): the primary and one retaining replica both vault every object delete (fix F1).
3. **Zero-copy study** (`results/zc/ZC_REPORT.md`): an object delete moves the object's onode into a vault namespace of the OSD's meta collection, metadata only, with copying as the fallback for objects with shared blobs. Ceph branch `replicavault-zc`, commit `33b89ae`; patch series `ceph-patch/zc/`.

So far **only object deletes** are retained.

**This phase:**
- three small checks left over from the zero-copy study (Phase 1);
- extending retention to **PG-level destruction**: pool deletion first, then pool size reduction and stray-PG removal (Phases 2–4).

Read first:
- `docs/ReplicaVault-proposal-v4.md`: §§3, 4.1, 4.2, 4.5, 4.8.
- `results/zc/ZC_REPORT.md`.
- `notes/destructive-paths.md`: the pool-deletion, size-reduction, stray-removal and boot-time rows.
- `notes/zc/phase2.md` and `notes/zc/phase3.md`: how the move works.

---

## Ground rules

1. **Dev cluster only.** Use only the vstart cluster recorded in `notes/environment.md`. Never run commands against a cluster configured in `/etc/ceph` or managed by cephadm. Check the `fsid` before every destructive command.
2. **Frozen files stay frozen:**
   - `PILOT_CRITERIA.md`, `PHASE2_CRITERIA.md`, `ZC_CRITERIA.md`;
   - every `docs/revision-*.md`;
   - every existing file under `results/`.

   New results go under `results/pgd/`, new notes under `notes/pgd/`. `PGD_CRITERIA.md` is frozen once committed. If you think a frozen criterion is wrong, say so in your report.
3. **No on-disk format change.** No new RocksDB prefix, no change to onode or blob encodings, no format version bump. If something needs one, stop and report.
4. **Limits.**
   - Do not change how peering decides authority, PG log contents, scrub, backfill, or replication messages.
   - Changes to the PG *removal* path (`do_delete_work` and the boot-time removal paths) are expected in this phase.
   - Anything beyond that: stop and ask.
5. **Stop at every STOP.** Write your findings to `notes/log.md` and wait for Vlad.
6. **Cite code.** Every claim about Ceph behavior carries a `path:line` into the pinned tree and is marked **verified** (you read it) or **inferred**.
7. **Git.** Ceph changes go on branch `replicavault-pgd`, created from `replicavault-zc` (`33b89ae`). Workspace changes go to `main`. Small commits, no force-push. Commit locally; push only if Vlad has set up credentials on this node and says to.
8. **Vanilla first.** Every new scenario runs on unmodified Ceph first, to validate the script. Where vault checks don't apply, they are skipped.
9. **Check against the disk, never the log.** Count vault entries with the disk scan (`rvcheck.py --disk-scan`, `scripts/vault-scan.py`), and compare content to checksums the client recorded at write time.
10. **Crash timing scales with the operation.** Kill delays must land inside the operation under test. Every crash run records whether its kill actually landed mid-operation (the lesson from ZC_REPORT finding 1).

---

## Phase 0 — the new environment (half a day)

Vlad has set up a new node and cloned this repository. Find out what is there before building anything.

1. **Record the node.** Add a new section to `notes/environment.md`, keeping the old sections: host, OS, cores, RAM, and every disk with its size and rotational flag (`lsblk -o NAME,SIZE,ROTA,MOUNTPOINT`).
2. **The pilot requires a source build run with `vstart.sh`.** If what Vlad set up is a package or cephadm install, stop and tell him before going further.
3. **Rebuild the prototype.** Following `ceph-patch/README.md`:
   - Apply `ceph-patch/zc/` to a clean v19.2.3 checkout, and check that the result matches `33b89ae`.
   - Configure with `-DWITH_TESTS=ON`. Also consider `-DWITH_RADOSGW=ON`: the full evaluation's Object Lock baseline will need RGW, so building it now saves a reconfigure later. Tell Vlad the build-time cost and do it unless it is large.
   - Build `ceph-osd` three ways and save the binaries where `scripts/use-build.sh` expects them: vanilla, `zc` (rename), and `zccopy` (copy).
   - Run `ceph_test_objectstore --gtest_filter='ObjectStore/RVMoveTest.*'` and confirm 7/7.
4. **Start a fresh vstart cluster with 6 OSDs**, so size-reduction and stray scenarios have room to remap. **BlueStore's DB and WAL must be on a non-rotational device.** Check that `ceph osd metadata` reports `bluefs_db_rotational: 0` for every OSD. On a rotational DB, a crash never runs the allocator rebuild and the crash tests check nothing (`notes/zc/step1.md` Q6; how the earlier cluster was set up: commit `404a823`). Record the new `fsid`.
5. **Reproduce a baseline** on the `zc` build, to confirm the new environment behaves like the old one:
   - `smoke.sh`;
   - s01, s05 and s06;
   - c01 ×5, using `--max-delay 0.04`;
   - z01 ×3.

   Every run passes, or you stop and report.

Report: the environment, and anything that differs from the earlier node.

---

## Phase 1 — three checks from the zero-copy study (1–2 days)

Each check gets a short section in `notes/pgd/checks.md`.

**C1 — where a vault entry's deletion time comes from.**
- Find the source of the `<sec>.<nsec>` in vault names and of `rv.vaulted_at`, on every path: repop, primary, recovery, and copy fallback. Is it the OSD's local clock at apply time, or the client op's `mtime` / the PG log entry's time? Cite the code.
- **Why it matters:** an attacker controls the client timestamp. Backdated deletes would make vault entries look old, and they would expire at the reclaimer's first pass.
- **If any path uses a client-supplied time**, switch it to the OSD's local clock (`ceph_clock_now()` or equivalent). Keep the client's time as a separate attribute, for information only.
- **New scenario k01.** Delete objects through librados with the op `mtime` set 30 days in the past (Python `WriteOp` with `remove()`, passing `mtime` to `operate_write_op`). Check that every vault entry's deletion time is within a few seconds of the OSD's clock.

**C2 — how often snapshots force the copy path.**
- In code: once a snapshot clone is trimmed, does BlueStore ever clear the shared state of blobs it shared with the head? In other words, can an object stay "shared" after every snapshot is gone? Cite the code.
- Also find out whether a shared blob's reference information lets BlueStore tell that one onode is now the *only* remaining owner of its shared extents. The planned snap-trim and sole-owner design (proposal §4.8) depends on this. Report only; do not implement it.
- **New scenario k02, an RBD workload.** If the `rbd` CLI or librbd bindings are missing, build them.
  1. Create an image and write it full.
  2. Take snapshots every few minutes while overwriting part of the image.
  3. Purge all snapshots and wait until snap trimming completes.
  4. Remove the image.

  Report the share of vault entries with `mode=copy` against `mode=rename`, from the disk scan. Also report a control run with no snapshots at all.

**C3 — vault omap keys under pool id 0** (ZC_REPORT finding 2).
- First check: can a pool with id 0 exist in v19.2.3 at all? Check how `OSDMap` assigns pool ids, and whether any pool or upgrade path can hold id 0.
- **If id 0 cannot exist:** document that, with the citation, and change nothing.
- **If it can:** propose a fix that fsck accepts with no format change, for example rekeying vault omap under the meta pool's id. Do not implement it; include it in the Phase 2 STOP report.

At the end of Phase 1, append a summary to `notes/log.md` and **continue to Phase 2 without waiting**. Phase 2 is reading only.

---

## Phase 2 — design for PG-level destruction (1–2 days, reading only) — **STOP after this phase**

`notes/destructive-paths.md` already traces three paths: pool deletion, size reduction and stray removal all reach `PG::do_delete_work` (`osd/PG.cc`), which removes objects in batches and then the collection. There are also boot-time paths: `OSD::load_pgs` for PGs of deleted pools, and `recursive_remove_collection` for collections flagged for removal.

Write `notes/pgd/design.md`, answering each question below with citations.

1. **Hook points.** Confirm that every way an OSD destroys a PG's objects goes through one of these paths, and list every path. In particular, what happens when an OSD was down while its pool was deleted, and starts afterwards? Does its removal go through `do_delete_work`, or through a different loop?
2. **Which removals destroy data that exists nowhere else?**
   - **Pool deletion:** all copies are destroyed.
   - **Size reduction:** the data stays live on the remaining replicas, so only redundancy is lost.
   - **Stray removal after a remap:** the data has already been recovered elsewhere.

   For each path, analyse what an attacker with Ceph credentials can achieve by combining it with other commands, for example reducing a pool to size 1 and then marking its OSDs out or destroyed. Then recommend which paths need retention in version 1, and why. Retaining what is already live elsewhere costs capacity and buys nothing, so be explicit about any case where it does buy something.
3. **Which OSDs retain on pool deletion.**
   - The object-delete rule is the primary plus one retainer. When a pool is deleted, every OSD holding a PG deletes it independently, and the pool may already be gone from the OSDMap.
   - Can each OSD work out, from its own PG info or past intervals, whether it was the primary or the retainer of that PG's last interval?
   - Compare that rule with simply retaining on every OSD that holds the PG. Zero-copy keeps the I/O small, but capacity is 3× at size 3.
   - Recommend one.
4. **Shared blobs inside a deleted PG.** Heads and their clones share blobs within the same collection, and the per-object move refuses them. Compare three options:
   - **(a)** the per-object copy fallback;
   - **(b)** moving a whole clone family, meaning every onode that references the shared blob, together. `Collection::split_cache` already re-homes onodes, and possibly shared blobs, between collections during a PG split. Check whether that logic covers moving a family into meta;
   - **(c)** retiring the whole collection instead of moving its objects (proposal §4.5 fallback).

   Recommend one. Include the risk to the allocator rebuild and fsck for each.
5. **Cost.** Vanilla `do_delete_work` already removes objects one by one, and a move is a key rewrite. Estimate the extra metadata work per object and per omap key. Estimate how deleting a pool with 1M objects compares with vanilla, and what it adds to RocksDB size.
6. **Naming and restore.**
   - Are pool ids ever reused after a pool is deleted? Verify in `OSDMap`.
   - Should vault entries also record the pool *name* at deletion time?
   - How will a restore address objects whose pool no longer exists? (Restore into a new pool, as new objects.)
7. **Operational consequence.** After a protected pool deletion, the space is not freed until the window expires. Check how vault bytes show up in OSD fullness and in `ceph df`. Write two or three sentences the paper can use.
8. **Interaction with the existing object-delete hooks:** PG removal of a PG that still has in-flight deletes, recovery deletes, and the c03 situation.

End with a recommended design for version 1: which paths, which OSDs, shared-blob handling, and expected cost. Include the C3 fix proposal, if Phase 1 produced one.

**STOP.** Wait for Vlad's decision before writing any code.

---

## Phase 3 — pre-register and implement (about 1.5–2 weeks) — after Vlad approves the design

1. **Pre-register.** Write `PGD_CRITERIA.md` from the template below, fill in the bracketed parts from the approved design, show it to Vlad, and commit it **before any Phase 3 code**. Never edit it afterwards.

```
PG-level destruction gate

Pass if all of the following hold on the pgd build:
- Pool deletion (g01-g04): every object present in the pool when it was
  deleted has an intact vault entry, matching the client-side checksum
  (data, xattrs, omap), on [the OSDs the approved design specifies], in every run,
  including an OSD down during the deletion and OSD kills that land
  mid-deletion.
- Restore: every retained object of a deleted pool can be restored into a new
  pool with matching data, xattrs and omap (g01, a sample of at least 200 objects).
- [Size reduction / stray removal: as the approved design specifies.]
- Allocator: after pool deletion, a crash and a disk fill, no vault extent is on
  the persisted free list, and deep fsck is clean (g07, at least 10 runs).
- Full regression (smoke, s01-s12, a01-a05, c01s, c03s, c04 A/B s, z01 x10,
  z02-z06, k01, k02) passes on the pgd build.
- No on-disk format change.

Fail if any object present at deletion lacks an intact entry, if any fsck error
cannot be explained and fixed, or if the change requires an on-disk format change.

Report only (no threshold): pool-deletion wall time and RocksDB growth against
vanilla at scale (g05).
```

2. **Implement the approved design** on `replicavault-pgd`. Keep the log-line format and add the new path name (for example `path=pgremove`). Keep the copy fallback.
3. **Scenarios**, each in `scripts/scenarios/`, vanilla first:
   - **g01 — pool deletion.** A pool of a few thousand objects, mixed sizes from 4 KiB to 16 MiB, some with xattrs and omap. Delete the pool, then check every object's vault entries on disk. Restore a sample into a new pool.
   - **g02 — an OSD down during the deletion** that starts afterwards (the boot path).
   - **g03 — OSD kills mid-deletion.** Scale the delay to the measured deletion time and record whether each kill landed mid-deletion. At least 10 runs.
   - **g04 — pool deletion with snapshots**, so clone families and shared blobs are present.
   - **g05 — scale.** At least 100,000 small objects plus some large ones. Measure deletion wall time and RocksDB size, vanilla against pgd. If the numbers are going into the paper, use a release-build pair, as in ZC Phase 6. Label single-host numbers as indicative.
   - **g06 — size reduction and stray removal**, as the approved design specifies.
   - **g07 — allocator rebuild after pool deletion**, built like z01: delete a pool, SIGKILL an OSD, restart (rebuild confirmed in its log), fill, check the free list, deep fsck, verify every entry.
4. **Full regression** on the pgd build, as listed in the gate.

If any scenario loses data, stop and report with logs before changing anything.

---

## Phase 4 — report

Write `results/pgd/PGD_REPORT.md`:

- each gate condition, with its evidence: result files and run counts;
- the design as built, and how it differs from `notes/pgd/design.md`;
- C1–C3 findings, and the k02 copy-fallback share;
- g05 cost numbers, with their limits stated plainly;
- what changes in the proposal (§§3.3, 4.5, 4.6, 4.8, H1–H3), drafted as text but not applied to `docs/`;
- a recommendation, stated plainly. Vlad makes the call.

Export the Ceph changes as a patch series to `ceph-patch/pgd/`, and verify that it rebuilds from a clean v19.2.3 checkout.

---

## Out of scope for this phase

- Snap-trim retention and sole-owner moves (C2 only investigates them).
- The vault namespace guard and the command-surface audit.
- The reclaimer, the policy file, asymmetric windows, and the fail-closed capacity policy.
- An online restore tool. Manual restore with `scripts/vault-inspect.sh` is enough here.
- Multi-host deployment and the full evaluation.
