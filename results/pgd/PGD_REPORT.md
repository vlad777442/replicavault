# ReplicaVault PG-level destruction — report (Phase 4)

- Date: 2026-11-02
- Build under test: Ceph `replicavault-pgd` **`01d1398f30b9ffab1540651fd2ec323f17258171`** (tree `320c1fce…`), on top of the zero-copy prototype `33b89ae`. `bin/ceph-osd.pgd` sha256 `22d2268d11de8897…`.
- Cluster: vstart on node5, fsid `649c7dbd-9a72-4230-b833-a0afdc807b65`, 1 MON, 1 MGR, 6 OSDs, HDD block, 6 GiB SSD DB per OSD, Debug build (`notes/environment.md`).
- Gate: `PGD_CRITERIA.md` (frozen 2026-10-27). Design: `notes/pgd/design.md`, stray retention: `notes/pgd/stray-retention.md`, g06: `notes/pgd/g06.md`, Phase 1 checks: `notes/pgd/checks.md`. Running record: `notes/log.md`.
- Patch series: `ceph-patch/pgd/` (10 patches, v19.2.3 → `01d1398`).

## Summary

On the pgd build, no run lost an object, and the gate holds with the deviations listed under "Deviations from the frozen criteria".
- **Pool deletion.** Every PG collection is retired on every holder instead of removed. It is O(1) per PG and takes the same wall time as vanilla.
- **Stray removal and size reduction.** These are retained per object, by the zero-copy move, on every holder.
- **Recovery deletes** are retained on every OSD that applies them.
- **The sole-owner unshare** brings k02's copy share from about 100 % down to 0 %.

The full regression passed, with two exceptions. One k01 run failed on a harness bug, which is now fixed and rerun 3/3. z01 did not run at first, because of a script guard; rerun separately, it passed 10/10 (§1.7). There is no on-disk format change.

The price is capacity. A deleted pool keeps its full size on every holder until the window expires (3× at size 3). Every rebalance keeps one extra copy of the data it moved (g06b: vault bytes = moved bytes).

**Recommendation:** accept the gate. Before the full evaluation, decide two things:
- whether to add the "stray covered" check (item 3 in `stray-retention.md`), which needs a field added to `MOSDPGRemove`;
- the window, or reclaimer policy, for stray entries.

Both are capacity questions, not correctness questions. Vlad makes the call.

---

## 1. Gate conditions and evidence

All files are under `results/pgd/`. "Regression" means `results/pgd/regression/`, run 2026-10-30 16:16 MDT to 2026-11-02 00:42 MST by `scripts/scenarios/pgd-regression.sh` on `01d1398`. The Phase 3 runs used `83219fc` (the same pool-deletion code; `01d1398` adds only stray and recovery-delete retention). Every run did a per-run fsck of every OSD, and every batch ended with a deep fsck of every OSD; all of them were clean unless stated otherwise.

### 1.1 Pool deletion (g01–g04): **pass**

| scenario | build | runs | result |
|---|---|---|---|
| g01 | 83219fc (`g01-…-20261027T191342`) | 3 | 3/3. 3,000 objects, 96/96 holder PGs retired, 0 missing, 0 mismatch |
| g01 | 01d1398 (regression `g01-…-20261101T071044`) | 3 | 3/3. 3,000 objects, 96/96 retired (9,000 retired objects), 0 missing, 0 mismatch; deletion 16.1 / 18.9 / 17.5 s (vanilla 17.2 s) |
| g02 (OSD down during deletion, retires after it starts) | 83219fc / 01d1398 | 3 + 3 | 6/6. 1,500 objects, 96/96 retired, 0 missing |
| g03 (OSD kill mid-deletion), time-triggered | 83219fc (`…T211008`) | 12 | 12/12. Landed mid-deletion in **4**, before in 5, after in 3 |
| g03, log-triggered | 83219fc (`…T182246`) | 10 | 10/10. Landed mid in **9**, after in 1; Loop B injected in 5 |
| g03, log-triggered | 01d1398 (regression `…T100555`) | 10 | 10/10. Landed mid in **10/10** (2–6 of 12–21 PGs retired at the kill); Loop B injected in 6 |
| g04 (snapshots: clone families, shared blobs) | 83219fc / 01d1398 | 3 + 3 | 6/6. 600 objects, 2,400 versions, 96/96 retired, 0 missing; deletion 8.7–9.3 s (vanilla 8.1 s) |

Each entry is checked against client-side digests of data, xattrs and omap, read from the retired collection with the OSD stopped (`vault-scan.py --retired`). The landing criterion (at least 10 runs, at least 5 landed mid-deletion) is met by both log-triggered batches. The time-triggered batch, with 4 landings, is reported but not counted.

### 1.2 Retired collections stay put (g01, g02): **pass**

After every OSD restarted, every retired collection was still there and intact, no OSD listed a PG of the deleted pool, and `num_pgs` matched the count without the pool, in all 12 runs.

- **Phase 3 runs (old cluster).** Health was checked as "no health check beyond `BLUEFS_SPILLOVER` and `MGR_MODULE_DEPENDENCY`". Both warnings were already there in the vanilla runs and could not clear without rebuilding the cluster. Vlad accepted this as a disclosed deviation (log, 2026-10-28).
- **Regression runs (recreated cluster).** These recorded **no health checks at all** (`health_checks: []`): literal HEALTH_OK.

### 1.3 Restore (g01): **pass**

These are retired objects of the deleted pool, read with the OSD stopped and written into a new pool. Data, xattrs and omap all matched in every run:

| run (regression) | objects restored | xattrs / namespaces / locators covered |
|---|---|---|
| 1 | 211 | 53 / 23 / 2 |
| 2 | 223 | |
| 3 | 249 | |

The Phase 3 g01 restores also passed, each with at least 200 objects.

### 1.4 Size reduction and stray removal (g06): **pass, under the "a sequence destroys data" branch**

On vanilla, both pre-registered sequences destroy the only copy:
- (i) size 1 + `osd lost` + `force-create-pg`;
- (ii) `mark_unfound_lost delete`.

`notes/pgd/g06.md` has the details.

On `83219fc`:
- (i) still lost data 5/5.
- (ii) was covered by the F1 recovery-delete hook, but only because the sole holder happened to be the primary.

A third sequence, (ii′), puts the sole holder at acting rank 2. It lost data on vanilla (5/5) and on `83219fc` (1/1). Vlad's decisions of 2026-10-30 then added two things in `01d1398`:
- per-object stray retention in Loop A;
- recovery-delete vaulting on every holder.

| sequence | vanilla | 83219fc | **01d1398** |
|---|---|---|---|
| (i) | 5/5 lose | 5/5 lose | **0/5 lose** (`g06i-…-20261030T140601`) |
| (ii) | 5/5 lose | 0/5 | **0/5** (`g06ii-…-20261030T142945`) |
| (ii′) | 5/5 lose (`g06iip-…-T133607`) | 1/1 loses (`…T132910`) | **0/5** (`…T145250`) |

In every `01d1398` run, each object the sequence destroys on vanilla has an intact vault entry, matching client digests, on the OSD that held the only copy. That entry carries `rv.reason=stray` and `path=pgremove` for (i), and `path=recovery` for (ii)/(ii′).

### 1.5 Sole-owner unshare: **pass**

- **RVMoveTest: 10/10.** That is the 7 earlier cases plus `SoleOwnerAfterCloneTrimmed`, `SoleOwnerOnlyAfterEveryCloneTrimmed` and `LiveSnapshotStillRefused`, each followed by a clean deep fsck. They passed on `83219fc` (`/data/pgd-ostest/rvmove-pgd.out`) and again on the build rebuilt from the patch series (§7).
- **k02 copy share (1 GiB RBD image, 4 snapshots purged and trimmed, then `rbd rm`).**

| variant | zc `33b89ae` (Phase 1) | pgd `83219fc` (Phase 3) | pgd `01d1398` (regression) |
|---|---|---|---|
| 25 % overwrite | 100 % copy | 0 % | **0 %** (512/512 rename) |
| 2 % overwrite | 98.8 % copy | 0 % | **0 %** (512/512 rename) |
| no snapshots | 0 % | 0 % | 0 % |

  Every entry was intact and deep fsck was clean. The bar was at most 5 %.
- **No live-snapshot clone was lost or corrupted.** RVMoveTest `LiveSnapshotStillRefused` checks that the move still refuses while a clone lives. s10 (snapshot delete) and k02 passed with deep fsck clean.

### 1.6 Allocator (g07): **pass**

Each run: pool deletion, SIGKILL, restart with the allocator rebuild confirmed in the OSD log, fill, free-list check, deep fsck, then every retired object's digest verified.

| batch | runs | result |
|---|---|---|
| 83219fc, first batch | 6 | 6/6 pass, then stopped at run 7 by the osd.5 segfault (§4.1) |
| 83219fc, fresh batch (`g07-…-20261028T045832`) | 10 | 10/10. Free-list overlap 0 in every run; full fills 69 % and 62 % |
| 01d1398, regression (`g07-…-20261101T152002`) | 10 | 10/10. Rebuild in every run, overlap 0, deep and quick fsck clean, 0 digest mismatches; fills 29–31 %, plus full fills of 70 % (run 5) and 62 % (run 10) |

### 1.7 Full regression on `01d1398`

Every step had its per-run fsck clean and its batch deep fsck clean.

| step | runs | | step | runs |
|---|---|---|---|---|
| smoke | pass | | z02 | 3/3 |
| s01 | 10/10 | | z03 (compression forced: s01 ×10, s05 ×3, s06 ×5, c01s ×10) | 28/28 |
| s02 | 20/20 | | z04 | 2/2 |
| s03 | 10/10 | | z05 | 2/2 |
| s04 | 2/2 | | z06 (1 h soak, 16,907 ops, 14 OSD kills; all 5,723 deletes found intact, 5,018 rename / 705 copy) | 1/1 |
| s05 | 3/3 | | k01 | 2/3, rerun **3/3** (below) |
| s06 | 5/5 | | k02 (25 % snaps + control) | 2/2 |
| s07 | 2/2 | | k02b (2 % snaps) | 1/1 |
| s08 | 6/6 | | g01, g02, g03, g04, g07 | 3/3, 3/3, 10/10, 3/3, 10/10 |
| s09 | 2/2 | | g05 (vanilla ×2, pgd ×2) | 4/4 (§3) |
| s10 | 3/3 | | z01 (run separately) | **10/10** |
| s11 | 2/2 | | | |
| s12 | 10/10 | | | |
| a01–a05 | 10, 10, 3, 10, 10 — all passed | | | |
| c01s | 30/30 | | | |
| c03s | 10/10 | | | |
| c04 A s / c04 B s | 10/10, 10/10 | | | |

The z06 per-run line prints `3=FAIL fsck=skip` before z06 replaces invariant 3 with its own FuseStore scan. That is by design (`z06-soak.sh:117-124`). The final record passes, and its per-run deep fsck of every OSD is clean.

**k01 run 2: a harness bug, not a build defect.** Its deep scrub fell across the daylight-saving change (2026-11-01 02:00 MDT → 01:00 MST). `deep_scrub_all` (`scripts/lib.sh`) waited for every PG's `last_deep_scrub_stamp` to pass its old value, comparing them as text. The stamps carry the local offset (`…T01:55-0600` before, `…T01:05-0700` after), so every new stamp sorted as older, and all 32 PGs stayed "pending" until the 1,200 s timeout. Invariant 2 therefore had no scrub result; every other invariant passed, including the k01 check itself (32 entries, at most 0.13 s from the OSD clock).

- **Fix:** the stamps are now parsed to epoch microseconds and compared as numbers. It is the only stamp comparison in the harness.
- **Rerun** (`k01-backdated-delete-20261102T004821`): **3/3 pass**. Every deep scrub completed in 24–30 s, the largest |vault time − OSD clock| was 0.12 s against 30-day-backdated `mtime`s, and the batch deep fsck was clean.
- The failing file is kept, unchanged.

**z01: not run by the regression; rerun separately.** `z01-alloc-rebuild.sh` accepted only `zc`/`zccopy` and exited at once with `FATAL: z01 needs the zc or zccopy build (installed: pgd)`. pgd vaults object deletes by rename exactly as zc does, so the guard now also accepts `pgd*` with the same expectation (`mode=rename`). The first attempt then showed a second gap. Each z01 run deletes its 8 GiB fill pool and waits until the OSD gets the space back. On pgd, a deleted pool is retired, not freed, so run 1 sat in the 30-minute reclaim wait and the batch would have filled the OSDs.
- **Stopped:** SIGTERM to the scenario, with nothing mounted. Run 1's fill (pool 87, about 8 GiB) is retired on osd.0. Log: `regression/logs/z01-pgd-attempt1.log`.
- **Fix:** on `pgd*`, z01 now keeps one fill pool per OSD for the whole batch and skips the reclaim wait, as g07 does. The zc and zccopy behaviour is unchanged.
- **Result** (`z01-alloc-rebuild-20261102T065457`): **10/10 pass, batch deep fsck clean.**
  - The allocator rebuild ran in every run (7.7–9.3 s) and the free-list overlap was 0.
  - Every z01 entry on the OSD was present, renamed and matched its client sha256: 16 per run in runs 1–6, and 32 in runs 7–10, which also re-check the previous batch's entries on the same OSD.
  - Fills reached 37–78 %, including the full fills to 70 % in runs 4 and 6.
  - Per-run deep fsck took 1,672–2,721 s.

The six `zcfill-20261102T065457-osd*` pools, like g07's six fill pools, can only be freed under the vanilla build (§3.2), so they are still on the cluster.

### 1.8 No on-disk format change: **pass**

Everything new is ordinary state in existing structures:
- a pgmeta omap key `_rv_retired` (plain text) in the retired PG's own collection;
- plain xattrs on vault entries (`rv.reason`, `rv.snap`, `rv.pool_name`, `rv.epoch`, …);
- vault names in the existing 8-field form.

There is no new RocksDB prefix, no onode, blob or shared-blob encoding change, and no version bump. A vanilla OSD boots on a pgd store and reads it (the gx and crash-repro runs of 2026-10-28). The only incompatibility is semantic: the downgrade caveat (§3.2).

---

## 2. The design as built, and how it differs from `notes/pgd/design.md`

| | design.md recommendation (2026-10-22) | as built (`01d1398`) | why |
|---|---|---|---|
| Pool deletion | per-object move, copy fallback (option a) | **retire the PG collection** (option c): Loop A and Loop B write `_rv_retired` into pgmeta instead of removing objects and collection; the tombstone is kept; `init`, `clear_temp_objects` and `load_pgs` skip retired collections | Vlad, 2026-10-27: k02 showed (a) is about 100 % copy for any pool that ever had snapshots |
| Which OSDs | every holder | every holder | as recommended |
| Loop B | hook for the "no pool, no tombstone" case | hook kept, but that case is unreachable for a deleted pool: `OSD::init` aborts first (`OSD.cc:3852-3868`, verified). Loop B runs only via the `_remove` flag and `dne`; g03 exercises it by fault injection | finding while implementing |
| Strays and size reduction | none, unless g06 shows data loss | **per-object retention in Loop A whenever the pool still exists**: each head and clone moves into the vault (`path=pgremove`, `rv.reason=stray`), with the sole-owner unshare and the copy fallback. Copies go in their own transaction first. Batches close at the object count, 4,096 omap keys or 64 MiB copied. Temp and pgmeta objects are skipped, and `snap_mapper.remove_oid` is kept | g06 vanilla lost data; Vlad, 2026-10-30, decision 1 |
| Recovery deletes | primary + retainer (F1) | **every OSD that applies the delete** (`PrimaryLogPG::remove_missing_object`) | g06 (ii′); Vlad, 2026-10-30, decision 2 |
| Shared blobs | copy fallback | copy fallback, plus the **sole-owner unshare** (`can_move_to_collection` accepts a sole owner; `_move_to_collection` unshares in the same txc, then moves) | Vlad, 2026-10-27, decision 3 (moved up from §4.8) |
| Naming | add `rv.pool_name`, `rv.reason`, `rv.snap`, `rv.epoch`; snap id in the name | xattrs added; the name stays 8 fields (the snap goes in `rv.snap`); vault time is strictly increasing per OSD (`unique_now`) | keeps `vault-inspect.sh` and older entries readable |

Size: 10 files, +648 / −54 against `33b89ae` (`src/osd/{ReplicaVault,PG,OSD,PrimaryLogPG}.*`, `src/os/bluestore/BlueStore.*`, `src/test/objectstore/store_test.cc`).

Not changed, per ground rule 4: peering authority, PG log contents, scrub, backfill, and replication messages.

---

## 3. Cost and caveats (report only)

### 3.1 g05: pool deletion at scale

Indicative only: one host, Debug build, HDD block with an SSD DB, 2 runs per build. The proposal's numbers need the release-build pair, as in ZC Phase 6.

Setup: 100,000 small objects of 4 KiB (every 100th with 16 omap keys) and 32 large objects of 16 MiB; 64 PGs, size 3.

| | vanilla (`g05-scale-20261101T234835`) | pgd (`g05-scale-20261102T001645`) |
|---|---|---|
| write (client) | 149 s, 149 s | 148 s, 140 s |
| deletion wall time (`pool rm` until every OSD has dropped the PGs) | 432 s, 477 s | **408 s, 444 s** |
| left on disk | no collection of the pool | 192/192 holder PGs retired; 300,096 objects (= 3 × 100,032); 576 sampled objects all matching |
| RocksDB change after the deletion and a compaction, all 6 OSDs, vs before the write | −147 MiB, +28 MiB | +12 MiB, +44 MiB |

**Reading.**
- Retiring is no slower than vanilla's per-object removal; it was faster here, within the noise of two runs.
- At this scale the RocksDB numbers are dominated by compaction state carried over from earlier runs: one vanilla run *shrank* by 147 MiB. So these runs cannot resolve the DB growth retention adds. A retired collection keeps every onode, omap key and pgmeta entry it had, so its RocksDB footprint is the pool's own (inferred).
- The 6 GiB DB never spilled over, so the SSD's spare 114 GiB was not needed.
- 1M objects waits for the multi-host cluster (PGD_CRITERIA).

### 3.2 The downgrade caveat (`gx-downgrade-caveat-20261028T121232`)

A vanilla OSD booting on retired collections deletes them: osd.3 had retired 9/9 PGs, and one boot on vanilla removed all 9. Rolling back a pgd OSD therefore destroys the vault of every deleted pool on it. Operational rule: never downgrade within a retention window. If a downgrade is unavoidable, export the retired collections first (`vault-inspect.sh retired`).

### 3.3 g06b: what stray retention costs on a normal rebalance

The test is one OSD out, then in, on a healthy size-3 pool: 32 PGs, 1,500 objects, 5 runs (`g06b-stray-cost-20261030T151624`).

- **Coverage.** 6,684/6,684 expected stray entries were intact (data, xattrs and omap).
- **Capacity.** Vault bytes / moved bytes = **1.000** in both directions: every rebalance keeps one extra copy of everything it moved, until expiry. On the OSD marked out and back in, used space grew by 0.35–0.68 GB per run.
- **Speed.** All entries were renames (no copies), and settle time was unchanged (48–70 s out and 48–59 s in, against vanilla's 59 and 65 s).

The mgr upmap balancer also moves PGs, and its moves are retained too (g06b run 2: 292 extra entries). It was turned off for the regression, so placement matches every earlier phase (`notes/environment.md`).

### 3.4 Can the primary tell that a stray is covered? (item 3; report only, nothing built)

Only the primary can tell, at `purge_strays` (`PeeringState.cc:241-291`, verified): it has the stray's `peer_info` and its own authoritative log, and the PG is clean. A rule it could apply (inferred; each input verified to exist):
1. the same `history.epoch_created`;
2. the stray's `last_update` is on the primary's log or equal to its tail;
3. no `LOST_*` entry since then;
4. otherwise, retain.

The rule would skip retention for PGs that have had few writes since the stray left. It would retain PGs that have had more than about `osd_min_pg_log_entries` (250) writes since, because the stray's `last_update` then falls below the log tail. `MOSDPGRemove` carries only an epoch and pgids, so the stray cannot know the verdict without a message field (option (a)), which ground rule 4 does not allow in this phase. Citations: `stray-retention.md` §3.

### 3.5 Harness speed

The regression took about 57 h, about 1.4–1.8× the zc regression per scenario. Every run scans every OSD's vault (`RV_DISK_SCAN=all`), and the vault grew to tens of thousands of entries during the phase (z06 scanned 48,826; inferred cause, not profiled). This needs a reclaimer, or a per-run vault reset, before the full evaluation.

---

## 4. Incidents and findings

### 4.1 osd.5 segfault (2026-10-28 04:14, pgd `83219fc`)

The crash was in `OSD::tick_without_osd_lock` → `OSDSuperblock::get_newest_map()` (`OSD.cc:6492`). The likely mechanism is an upstream race: the tick reads `superblock.maps` without `osd_lock`, while `handle_osd_map` mutates it (`:6450`, `:6464`, `:8049`, `:8153`, `:8352`, verified by reading; the race itself is inferred).

- **No modified code is on the crashing path**, and `git diff 33b89ae 83219fc -- src/osd/OSD.cc` touches neither the tick nor the superblock (verified).
- **No core exists** (apport, with `ulimit -c 0`).
- **No reproduction:** the vanilla repro ran 40 cycles, i.e. 240 restarts, without a crash. At the observed rate, 0 crashes in 240 restarts has probability ≈ 0.69, so the vanilla run proves nothing either way.
- **No recurrence:** it has not happened again in any later run, including the 56 h regression.

Backtrace: `results/pgd/logs/osd5-segfault-20261028T041404.txt`.

### 4.2 osd.1 damage (2026-10-29): the harness, not pgd

Stopping a scenario ran its EXIT trap, `rm -rf "$WORK"`. That walked into a live, read-write FuseStore mount of osd.1. FuseStore turns unlink into truncate, rmattr and omap_rmkey (`os/FuseStore.cc:1013-1074`, verified), so the `rm -rf` emptied 1,332 objects of 7 retired collections, including 81.f's pgmeta and its `_rv_retired` marker. osd.1 then failed in `PG::peek_map_epoch` (upstream code).

- **Fix:** `rv_rm_work` unmounts first and never kills the tool, and then runs `rm -rf --one-file-system`.
- **Cluster:** recreated with larger DBs (decision B).
- **Evidence:** kept in `/data/pgd-logs/g06/osd1-evidence/`.

The standing rule since then: never SIGKILL `ceph-objectstore-tool` or a mounted FuseStore.

### 4.3 The scan mount is read-write

`ceph-objectstore-tool --op fuse` hard-codes FuseStore's argv (`os/FuseStore.cc:1186-1198`), so it cannot be mounted read-only.

- **As root:** `vault-scan.py` remounts it `bind,ro`. Tested: writes fail with EROFS, and `fusermount -u` still lets the tool exit cleanly.
- **As `vlad777`:** the scenarios run as this user, who cannot remount, and node5 blocks unprivileged user namespaces. There the mount stays read-write. This is documented in `vault-scan.py`.

### 4.4 The DST harness bug, and z01 on pgd (§1.7)

All three were fixed in the harness. The only result any of them affected is k01 run 2, which was rerun.

---

## 5. Phase 1 findings (C1–C3)

- **C1, the deletion time.** It is the OSD clock on every path. `vault_object` takes `ceph_clock_now()` once for both the name and `rv.vaulted_at` (`ReplicaVault.cc:306` at `33b89ae`, verified); `01d1398` keeps that through `unique_now()`. k01 passed 3/3 in Phase 1 and 3/3 in the regression rerun. Every entry was within 0.12 s of the OSD clock, although each delete carried `mtime = now − 30 days`.
- **C2, snapshots and the copy path.** Blob sharing outlives every snapshot: `_do_remove` un-shares only generation objects (`BlueStore.cc:17714`, verified). The sole-owner test already existed there (`:17761-17790`) and is now used by the move (§1.5). Before the unshare, k02 was 100 % copy at 25 % overwrite and 98.8 % at 2 %, and `rbd rm` took 57–141 s against vanilla's 1 s. After it, both are 0 %.
- **C3, pool id 0.** v19.2.3 never assigns pool id 0 (`OSDMonitor.cc:8212-8214`, `OSDMap.h:680`, verified). An id-0 `rbd` pool created on Jewel or earlier survives upgrades (inferred from v10.2.11). Its only effect is the `ceph df` per-pool omap estimate. No change made.

---

## 6. Proposal changes (drafted; not applied to `docs/`)

**§3.3 Operations covered, version 1.** Replace the second and third sentences with:
> The PG-level paths that destroy data without per-object deletes — pool deletion, pool size reduction and removal of stray PG copies — are built and tested (§4.5, §6.5). Recovery-applied deletes, including `mark_unfound_lost delete`, are retained on every OSD that applies them. Snapshot removal followed by snap trimming remains to be built.

**§4.5 PG-level destruction.** Replace the section body with:
> Pool deletion, size reduction and stray removal destroy whole PGs. ReplicaVault treats them differently by whether the pool survives.
> - **When the pool is deleted,** every OSD that holds a PG *retires* the PG's collection instead of removing it. It writes a marker into the PG's own metadata object and leaves objects, omap and PG metadata in place, and boot-time enumeration skips retired collections. This is O(1) per PG, independent of snapshots and shared blobs, and measured at vanilla wall time: [g05 numbers from the release pair]. Restore reads a retired collection with the OSD stopped and writes the objects into a new pool.
> - **When the pool survives** (stray removal after a remap, or size reduction), each object moves into the vault with the same zero-copy move used for object deletes.
>
> Retaining strays protects against a sequence an attacker can run with admin credentials: shrink a pool to size 1, declare its OSD lost, and force-create the PG. On unmodified Ceph this destroys the only copy (g06). The cost is one extra copy of everything a rebalance moves, for the length of the window. The primary could skip retention for strays its own log proves are covered, but only with a field added to the PG-removal message; that is left for future work.

**§4.6 Capacity.** Add:
> PG-level retention changes the arithmetic. A deleted pool is held at full size on every holder (3× at size 3) until its window expires. Every rebalance, including the balancer's, holds a copy of the data it moved. Stray entries are therefore the first candidates for a short asymmetric window (§4.4). Rolling an OSD back to an unmodified build deletes its retired collections, so downgrade within a window is forbidden by policy.

**§4.8 The remaining copy cost.** Replace item 1 with:
> 1. **Sole-owner unshare (built).** Blob sharing outlives the snapshots that caused it: BlueStore never un-shares a clone's blobs when the clone is trimmed. Before a move, ReplicaVault applies BlueStore's own sole-owner test and, if the object is the only remaining owner, un-shares in the same transaction and moves. On an RBD workload whose snapshots were purged, the copy share falls from about 100 % to 0 %. Copying remains only for objects with a live snapshot. Vaulting at snap-trim time is still the plan for those.

**H1.** Unchanged; add "(and, for PG-level destruction, retiring is O(1) per PG)".

**H2.** Add to the evidence plan: "including pool deletion, size-1 + `osd lost` + `force-create-pg`, and `mark_unfound_lost delete` (g01–g06)".

**H3.** Add: "Stray retention doubles the capacity cost of rebalancing for the window. H3 is evaluated with stray entries on the short window."

---

## 7. Patch series

`ceph-patch/pgd/` has 10 patches, v19.2.3 (`c92aebb`) → `01d1398`: the 7 `zc/` patches, then
- `0008` (`7cc2f22`): retired collections;
- `0009` (`83219fc`): sole-owner unshare;
- `0010` (`01d1398`): stray retention and recovery deletes on every holder.

Verification, on node5 `/data/verify-ceph`, branch `verify-pgd`: a fresh `--depth 1` clone of v19.2.3, then `git am --committer-date-is-author-date`.
- **Result:** HEAD is **`01d1398f30b9ffab1540651fd2ec323f17258171`** and the tree is `320c1fceef4d3f675c1ed2bd4b9e7baa54e62441`. Both are identical to the original branch.
- **Build:** a fresh build dir `build-pgd` (Debug, `ENABLE_GIT_VERSION=OFF`, `WITH_TESTS=ON`). Times: clone and apply 144 s, cmake 19 s, `ninja ceph-osd ceph_test_objectstore` 499 s with rc 0. The binary contains the `pgremove` strings.
- **Tests:** `RVMoveTest` passed **10/10** on the rebuilt binary (summary `regression/logs/rvmove-verify-summary.txt`; full log on node5 `/data/pgd-logs/rvmove-verify.log`).

The rebuild ran only after the regression and the k01 rerun had finished, so it did not overlap any timed run.

---

## 8. Deviations from the frozen criteria

1. **Stay-put "HEALTH_OK" (Phase 3 runs only).** Checked as "no warning beyond two pre-existing ones" on the old cluster (§1.2), as accepted by Vlad. The regression runs on the recreated cluster reached a literal HEALTH_OK.
2. **The full regression's z01 ×10** was not in the regression batch itself (script guard). It was run separately on the same build afterwards, with the fill pools kept per OSD on pgd (§1.7): 10/10.
3. **k01** counts the rerun (3/3), with the failing run kept and explained (§1.7).
4. **The gate's stray clause** names only sequences (i) and (ii). (ii′) was added by Vlad's decision 4 and is reported alongside them.
5. **What I think the frozen criteria miss.** The gate has no cost bound on stray retention, so a design that doubles rebalance capacity passes it. g06b's number belongs in any future gate as an explicit, pre-registered bound.
