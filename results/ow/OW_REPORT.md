# ReplicaVault overwrite-retention spike — report (Phase 4)

- **Date:** 2026-11-12.
- **Build under test:** Ceph `replicavault-ow` **`7eb31e335c4db6a3ab2ed943b64d02977d1a66e8`** (tree `c744464560bf…`), three commits on `replicavault-pgd` `01d1398`. `bin/ceph-osd.ow` sha256 `4f2ed872c808b93b`.
- **Configuration:** `rv_overwrite_retention = true` and `rv_epoch_seconds = 300` in the `[osd]` section of `/data/zc/ceph.conf`; `rv_ow_inplace` at its default, `redirect`.
- **Cluster:** vstart on node5, fsid `0fabc9ec-5fd4-4483-a1f3-6adeeba9278e`.
  - 1 MON, 1 MGR, 6 OSDs.
  - HDD block devices, with the 6 GiB DB on SSD.
  - Debug build (`notes/environment.md`).
- **Gate:** `OW_CRITERIA.md` (frozen 2026-11-09, `b4edcb7`).
- **Design and notes:** design in `notes/ow/design.md`, build in `notes/ow/phase2.md`, running record in `notes/log.md`.
- **Patch series:** `ceph-patch/ow/`, 13 patches, v19.2.3 → `7eb31e3`.

Every number here comes from a Debug build on one host with HDD block devices. The SSD class is emulated (Phase 0 option (b)), so SSD-class numbers are **path shares only**. Latency is reported only as pgd against ow on the same cluster. The path shares come from the OSDs' `rv_*` counters, so they are report-only. Every gate number comes from a disk scan with the OSD stopped, compared with the client's checksums.

## Summary

On the final build, every object touched in every o-scenario restored **exactly** to its epoch-start state: data, size, holes and existence. Each was checked against the client's checksums, from both the primary and the retainer, including all five o06 crash runs.
- **Planning errors:** 0 in every run.
- **fsck:** every per-run fsck and every batch deep fsck was clean.
- **Allocator:** o06 found no retained extent on the free list, in 5 of 5 runs.
- **Format:** no on-disk format change.
- **Path shares:** zero-copy carried 97–100 % of retained bytes, except for compressed data and snapshot clones. Those take the copy path by design (decision 3), at about 100 %.

Two retention bugs were found by the Phase 3 scenarios and fixed before the final runs (§2.2):
- **an under-retention of the epoch-start size**, when a truncate extends an object (`7eb31e3`);
- **record omap values carrying 26 bytes of stack** (`157d7f7`).

The unit tests passed with both bugs present. Since the fixes, there are 27 unit tests, and all pass.

**One gate clause is not met as written.** Q2's capacity bound is exceeded in o06 by replicas that become primary or retainer mid-epoch, when the killed OSD drops out:
- per-OSD totals exceed it by 3–4 % on one OSD in 2 of the 5 runs;
- individual objects exceed it in every run.

This is over-retention, not loss. The promoted replica keeps versions written earlier in the same epoch (§1.2).

**Recommendation: go** (§7), with two conditions before v1:
- a rule for the role-change over-retention, which fixes the Q2 shortfall;
- the shared-blob zero-copy optimisation, since snapshot clones are now 100 % copy and trim is 4.9× slower.

---

## 1. The four questions

All result files are under `results/ow/`. "pgd" files are the baseline: the same scenario on the PG-destruction build, where Q3 fails by design. Those are the losses that overwrite retention is meant to remove.

### 1.1 Q1 — epoch tracking without a format change: **GO**

- **No on-disk format change.**
  - A retention record is an ordinary onode in the meta collection's vault namespace, with ordinary xattrs, omap and blobs.
  - There is no new RocksDB prefix, no encoding change and no version bump.
  - fsck and deep fsck count the record extents like any other: every one was clean, and o06's free-list check found no overlap.
- **The under-retention argument** (design.md §3.2) rests on the record: one per (object, nid, epoch), holding size0, existed0 and the covered ranges.
  - It held everywhere except one gap that the argument did not cover. `_do_truncate` reached the pre-pass only when shrinking, so an extending truncate made no record and the epoch-start size was lost (§2.2).
  - Fixed in `7eb31e3`. A new unit test, `TruncateExtend`, covers it, and o04 passed 3 of 3 runs afterwards.
  - Writes, zeros and `clone_range` reach the pre-pass before the size changes (`BlueStore.cc:18361–18362` for `clone_range`, verified).
- **Unit tests:** RVOverwriteTest 17/17 and RVMoveTest 10/10 pass on `7eb31e3`, each followed by a deep fsck (`unit/RVOverwriteTest-RVMoveTest-7eb31e3-20261110.gtest.txt`).
  - The tests are the 15 listed in OW_CRITERIA, plus copy mode, plus `TruncateExtend`.
  - The test helper now also checks the exact omap value format.
- **Planning errors:** 0 in every unit test and every scenario run on ow (the `planerr` column in §1.5).

### 1.2 Q2 — capacity bound: **met in every run without recovery; not met in o06**

The bound, per retaining OSD and per epoch: retained bytes are at most the unique bytes first-changed, plus one `min_alloc_size` at each end of each retained run.
- **Retained bytes** are the records' data ranges, rounded out to 4 KiB, from the disk scan.
- **Unique bytes** come from the client's op log. That is fio's `write_iolog` for o02 and o03, a `block_rq_issue` trace of the krbd device for o01, and the scenario's own op log for o04, o06 and o07.
- The evaluator also checks each object on its own (`owrun.py evaluate`).

| Scenario (ow) | Runs or epochs | Objects over the bound | Retained / bound (MiB, all OSDs) | Unique first-changed (MiB) |
|---|---|---|---|---|
| o04 | 3 runs | 0 | 91.1 / 100.4, 89.8 / 107.5, 68.4 / 81.9 | 52.5, 65.9, 47.4 |
| o03 | 1 | 0 | 2048.0 / 2052.0 | 1024.0 |
| o02 | 2 epochs | 0 | 47.2 / 140.5, 48.2 / 143.5 | 23.6, 24.1 |
| o01 | 5 variants | 0 | full 1035.6 / 1038.7; chunks50 742.4 / 748.4; pct10 181.7 / 194.3; newfile-discard 1028.3 / 1069.8; newfile-nodiscard 558.3 / 566.0 | 517.8, 371.2, 90.8, 532.8, 279.2 |
| o05-o04 | 3 settings | 0 | 82.2 / 91.7, 75.2 / 91.7, 82.2 / 87.5 | 49.7, 45.4, 56.0 |
| o05-o02 | 3 settings | 0 | 45.5 / 136.5, 45.7 / 137.1, 77.5 / 232.2 | 22.8, 22.9, 38.8 |
| o07 (512 MiB) | 1 | 0 | 3072.0 / 3078.0 | 1536.0 |
| **o06** | 5 runs | **10, 9, 6, 7, 11** | 80.7 / 90.0, 94.9 / 107.6, 92.8 / 103.2, 80.7 / 94.0, 86.7 / 92.0 | 29.2, 35.1, 33.7, 30.6, 30.0 |

How to read the table:
- **Retained is about 2× unique** in the runs without recovery. Each object is retained once on its primary and once on its retainer, and the unique column counts it once.
- **o03, the second pass:** the per-OSD record bytes from a disk scan between the passes equal those after both passes. The rv counters read just before and after the second pass also show 0 bytes retained by it.
- **o06, per-OSD totals:** the bound is exceeded on osd.0 in run 2 (3.75 against 3.59 MiB) and on osd.2 in run 5 (12.49 against 12.14 MiB).
- **o06, per object:** 6–11 objects are over in every run, all on the third replica of a PG whose primary or retainer was the killed OSD.

**Cause of the o06 overrun:**
- F1's roles are recomputed for every write: the primary, and the first acting OSD after it. While the target OSD X is down, the third replica becomes the retainer, or the primary, and starts retaining.
- Its first record for the epoch takes size0 and "covered" from the object as it is at that moment, not at the epoch start. It therefore keeps versions written earlier in the epoch, and bytes beyond the epoch-start size. For example, o06-r1-33's record on osd.1 has size0 1482752, the size reached after earlier writes in the epoch.
- Nothing is lost: every o06 object restored exactly from both copies.
- The frozen Q2 makes no exception for runs with recovery (Q3 does), so **Q2 is not met in o06 as written**. I have not reinterpreted it.
- A later design could hand over size0 and the covered ranges at a role change, or accept bounded over-retention under failures. The excess here was at most one object's size per promoted OSD. Vlad's call.

### 1.3 Q3 — exact restore: **GO**

Restore is done offline by `scripts/owrestore.py`: the OSD is stopped and read through FuseStore. It starts from the current object (or its F1 vault entry), applies the records newest first, and compares the result with the client's per-object sha256 and per-4 KiB checksums. Every touched object is restored from its PG's primary and from its retainer separately.

| Scenario (ow) | Objects restored exactly from both copies | Only one copy | Neither |
|---|---|---|---|
| o04 ×3 | 220/220 ×3 | 0 | 0 |
| o03 | 256/256 | 0 | 0 |
| o02, 2 epochs | 2349/2349, 2386/2386 | 0 | 0 |
| o01, 5 variants | 153, 147, 147, 285, 209 (all) | 0 | 0 |
| o05-o04 ×3 settings | 220/220 ×3 | 0 | 0 |
| o05-o02 ×3 settings | 1024/1024 ×3 | 0 | 0 |
| o07 (512 MiB): trimmed clones | 384/384 | 0 | 0 |
| o06 ×5 (crash runs) | 24/24 per run (own objects, see below) | 0 | 0 |

- **How often only one copy could restore:** never. o06 needs only one, and both copies restored in every run.
- **o06 runs 2–5** also report the earlier runs' objects as failures: 24, 48, 72 and 96. That is a harness artifact.
  - The epoch-start manifest covered only the run's own objects, while the manifest after the epoch covered the whole pool. The earlier runs' untouched objects therefore counted as "created in the epoch" and were expected to restore as absent.
  - The result file lists every failed name. All of them carry the earlier runs' prefixes (`scripts/owsummary.py` filters by run).
  - The script is fixed in `219689f`. A clean rerun is about 3 hours; Vlad's call.
- **o01, file-level:** every image object restored exactly, so every file's blocks did too. That includes the discard variant, where ext4 removed the originals and krbd turned the discards into RADOS removes, truncates and zeros (`files_with_failed_objects` = 0).
- **o07 at 1 GiB** (`o07-20261110T215750.json`): all 768 clones restored exactly. But the trim took 388 s, so 58 records fell into the next epoch, and the run fails the one-epoch rule. It was rerun at 512 MiB.
- **The known gap:** o04's `omap_clear` and `rmxattr` are not retained, as designed (Q2–Q3 cover data only). There were 14–18 of each per o04 run.

### 1.4 Q4 — path share and the attacker's config: **GO**

**The config cannot be changed on a running OSD** (`o05-config-20261111T040440.json`). For `rv_overwrite_retention` and `rv_epoch_seconds`, every OSD kept its value after each of these attempts:

| Attempt | Result |
|---|---|
| `ceph config set` | EINVAL: the MON doesn't know the option |
| `tell config set` | EPERM |
| `injectargs` | refused |
| `config set --force` | accepted, but no effect on the running OSD |

That holds because the options are `flags: startup` (`options.h:408`, `config.cc:1406–1412`).

A probe outside the gate restarted osd.0 while the `--force` value was stored in the MON. It still came up with retention on, because the local `ceph.conf` beats the MON's config database (`CONF_FILE` > `CONF_MON`, `src/common/config.h:31–37`, verified). **Deployment rule:** set these options in each OSD host's `ceph.conf`, never through the MON.

**Retention stays complete under the attacker's settings:** Q3 and Q2 hold in all six o05 runs (§1.2, §1.3).

| Setting | o04: zero-copy / copy | o02: zero-copy / copy |
|---|---|---|
| default (HDD class) | 97.4–98.2 % / 1.8–2.6 % | 100 % / 0 % |
| deferred1m (`prefer_deferred_size_hdd` and `_ssd` = 1 MiB) | 97.8 % / 2.2 % | 100 % / 0 % |
| blob4m (`max_blob_size` = 4 MiB) | 97.6 % / 2.4 % | 100 % / 0 % |
| compress (`compression_mode=force`) | 0.7 % / **99.3 %** | 100 % / 0 % (*) |
| SSD class (`prefer_deferred_size_hdd=0`, emulated, path shares only) | 98.1 % / 1.9 % | 100.0 % / 0.0 % |

(*) **The o02 fill under compress was not stored compressed** (`o05-compress-check-20261111T192601.json`).
- BlueStore rejected fio's `buffer_compress_percentage=50` buffers: 393,216 compressions rejected, 6 accepted.
- Data written through librados in the same check compressed at about 2:1 (14,559 accepted, 0 rejected).
- So the compression clause is covered by o05-o04, and o05-o02 says nothing about compressed RBD data.

**Why the attacker's deferred setting changes nothing:** redirect-on-first-touch refuses BlueStore's in-place deferred paths for ranges not yet covered in the epoch (`_do_write_small`, `_do_write_big`). So no in-place copy is needed, and forcing deferred writes through config moves nothing onto the copy path. The rest of the copy share in o04 is sub-4 KiB and unaligned overwrites: partial AUs.

### 1.5 Allocator (o06): **GO, 5/5**

`o06-20261111T120129.json` (5 runs, target OSD 0–4). Each run:
1. an overwrite workload, with SIGKILL of the target mid-workload;
2. restart, with the onode-walk allocation rebuild confirmed in the log;
3. recovery;
4. an 8 GiB fill of the target through a size-1 pool upmapped to it;
5. with the target stopped: `free-dump`, deep fsck, qfsck, and a check that no physical extent of any record of the pool is on the free list (`o06check.py`, every record of every run so far: 48–157).

| Check | Runs passed |
|---|---|
| Kill landed mid-workload (the target had committed some, but not all, of the retained txcs) | 5/5 (124 of 601 client ops acked before the kill in run 1; similar in the others) |
| Rebuild ran | 5/5 |
| Deep fsck | 5/5 |
| qfsck | 5/5 |
| Free-list overlap | 0 in every run |
| Batch deep fsck | clean |

### 1.6 Regression: **pass**

`scripts/scenarios/ow-regression.sh` on `7eb31e3` (2026-11-11 19:31 to 2026-11-12 11:27), results in `regression/`. Every s/z/g run did a disk scan of every OSD (`RV_DISK_SCAN=all`) and a regular fsck of every OSD.

| Scenario | Runs | Batch deep fsck |
|---|---|---|
| RVMoveTest | 10/10 (unit-test file) | each followed by a deep fsck |
| smoke | pass | – |
| s01 (kill primary before delete) | 10/10 | clean |
| s05 (deep scrub with vault) | 3/3 | clean |
| s06 (recreate after delete) | 5/5 | clean |
| z01 (allocation rebuild with vault entries) | 3/3: 16/16 entries intact per run, no free-list overlap, fill 50–57 % | clean |
| g01 (pool deletion) | 3/3 | in the final deep fsck (below) |
| g07 (allocation rebuild after pool deletion) | 3/3: 67, 118, 184 retired objects, all digests match, no free-list overlap, fill 61–68 % | in the final deep fsck |

**g01 and g07 had no per-scenario deep fsck.** Each per-scenario deep fsck had grown to about 1.5 h, so Vlad chose (2026-11-12) to run them without it and do one deep fsck of every OSD at the end instead. The final deep fsck of every OSD was clean (`regression/deep-fsck-after-g01-g07-20261112T112701.json`).

---

## 2. The design as built

### 2.1 As approved (`notes/ow/phase2.md`)

The as-built design follows decisions 1–6 and the additions. Nothing on the cut list was cut:
- copy mode (`rv_ow_inplace=copy`) is built and unit-tested;
- the shared-blob zero-copy optimisation was not built, since decision 3 was copy;
- o03 ran.

Where the build differs from `design.md`:
- **One record per created object.** `_assign_nid` makes it, so that a create restores as absent. This is what makes the meta collection grow (§4).
- **Holes are recorded explicitly** (omap kind `h`) and restore as zeros.
- **Online vault reads can be stale** while deferred writes are pending (a Phase 2 finding). Restore is offline by design.
- **The meta collection lock serializes copies across PGs.** That shows in the copy-heavy cases (§5).
- **Recovery deletes don't call `set_rv_retain`.** They retain under the collection's last flag value, which can only over-retain.

### 2.2 Fixed during Phase 3

| Commit | Bug | Found by | Effect | Test |
|---|---|---|---|---|
| `157d7f7` | `v.append(val)` with `char val[32]` resolved to bufferlist's char-array overload (`src/include/buffer.h:1139–1141`, verified), so every record omap value carried 26 bytes of stack after the NUL | `owrestore.py` crashed on the first ow run | stack bytes written to disk; the readers stopped at the NUL, so restore was unaffected | exact value format checked in `ow_records` |
| `7eb31e3` | `_do_truncate` called the pre-pass only when shrinking, so an extending truncate made no record, and a later record took the extended size as size0 | o04: 7 of 220 objects restored with the wrong size, identically from both copies | **under-retention of the epoch-start size** (no bytes lost) | `RVOverwriteTest.TruncateExtend` |

Not ours, but a trap for any librados client test: the v19.2.3 Python binding passes `WriteOp.zero`'s arguments to `rados_write_op_zero(op, offset, len)` swapped (`src/pybind/rados/rados.pyx:1861–1873`, verified). The OSDs retained exactly what was sent. The o04 and o06 workloads now work around it (`zero_op()`); the pgd baselines ran with the swapped call.

---

## 3. Capacity per workload

Retained bytes per retaining OSD per epoch: about the unique bytes first-changed, with the per-object 4 KiB rounding visible only for small objects (o04).

| Workload | Image or data | Unique changed per epoch | Retained per retaining OSD | Against image |
|---|---|---|---|---|
| o02 zipf 4 KiB, 180 s per epoch (~17k writes per epoch on pgd, ~33k on ow) | 10 GiB | 23.6–24.1 MiB | ≈ 24 MiB | 0.23 % |
| o01 full encryption | 4 GiB (0.54 GB of files) | 518 MiB | 518 MiB | 12.6 % |
| o01 chunks50 / pct10 | | 371 / 91 MiB | same | 9.1 / 2.2 % |
| o01 new file + delete (discard / no discard) | | 533 / 279 MiB | same | 13.0 / 6.8 % |
| o03, two whole-image passes | 1 GiB | 1024 MiB | 1024 MiB: the second pass adds 0 | 100 % |
| o07 snapshot purge (3 snaps, 25 % rewrite) | 512 MiB | 1536 MiB of clones | 1536 MiB (copy) | 300 % |

**Record metadata** (report only):
- one record per touched or created object per epoch: 72–4772 per scenario epoch, summed over the OSDs;
- on the busiest OSD, the meta collection grew from about 1,500 objects on pgd to about 12,400 on ow over the whole of Phase 3. Nothing is ever reclaimed in this spike.

**OSD startup:** 6.6–7.7 s on both builds; the larger meta collection made no measurable difference.

---

## 4. Latency (pgd against ow; Debug, one host, HDD — report only)

| Workload | pgd | ow |
|---|---|---|
| o02 4 KiB random writes (zipf), IOPS | 90–91 | 177–187 |
| o02 write latency, p50 / p99 | 24.5 / 717 ms | 11–12 / 413–422 ms |
| o02 sequential read after the random writes | 55.7 → 55.7 MiB/s | 58.3 → 38.1 MiB/s (**−35 %**: fragmentation from redirect) |
| o04 write, p50 / p99 | 17 / 221 ms | 16–20 / 213–234 ms |
| o04 writefull, p99 | 164 ms | 246–464 ms |
| o05-o04 compress: writefull p50 / p99 | 24 / 131 ms | 64 / 811 ms (the copy path) |
| o07 snapshot trim, 1 GiB | 80 s | 388 s (**4.9×**: every clone byte copied) |

**Random writes are faster on ow.** Redirect turns HDD deferred overwrites, which are written twice (WAL, then data), into new allocations. **Sequential reads are slower** for the same reason: the data is fragmented. These are the trade-offs decision 2 accepted, now measured.

---

## 5. What is still uncovered

1. **Omap and xattr overwrites** (out of scope). o04's `omap_clear` and `rmxattr` are not retained.
2. **Over-retention on a role change** (§1.2), and recovery deletes retaining under a stale flag.
3. **Snapshot clones go 100 % through the copy path.** Trim is 4.9× slower; the shared-blob zero-copy optimisation would fix this.
4. **Compressed RBD data** was not exercised (§1.4); compressed librados data was.
5. **The meta collection grows without bound** until the reclaimer exists.
6. **Online vault reads** can be stale while deferred writes are pending.
7. **The meta collection lock** serializes copies across PGs.
8. **Retention depends on the local `ceph.conf`** (§1.4).
9. **The Python binding's swapped `zero` arguments** (§2.2).

---

## 6. Deviations from the frozen criteria

- **Q2 is not met in o06** (§1.2).
- **o06 runs 2–5 report Q3 for each run's own objects only** (§1.3).
- **o07 ran at 512 MiB:** at 1 GiB the trim did not fit one epoch.
- **o05-o02 ran on a 4 GiB image per setting**, not 10 GiB, for space.
- **The SSD-class shares** come from a separate o05 run with `prefer_deferred_size_hdd=0` (`o05-o04-ssdclass-20261112T140335.json`, `o05-o02-20261112T141036.json`). It ran on ow only (pgd retains nothing, so it has no shares to compare) and without a batch deep fsck (the per-run fsck was clean). Q2 and Q3 held: 220/220 and 1010/1010.

---

## 7. Recommendation

**Go: overwrite retention becomes v1 and replaces snap-trim retention.** Two conditions are listed below. Vlad makes the call.

Where the gate stands:
- **Q1, Q3, Q4, the allocator and the regression hold.**
- **Q2 holds in every run without recovery**, but not in o06 as written (§1.2).
- **None of the NO-GO conditions occurred:**
  - no destroyed byte of an epoch-start state was unrestorable in any run on the final build;
  - no fsck error at all;
  - no format change.

So the frozen gate is not met as a whole. It is short by one clause, and the shortfall is over-retention, not loss.

Reasons for go:
1. **It retains every destroyed byte through one mechanism.** That covers overwrites, truncates, zeros, removes after overwrites, ext4 in-place, intermittent and copy-and-delete encryption with and without discard, and snapshot trimming. All restore exactly from both F1 copies.
   - Snap-trim retention covers only the last of these.
2. **The attacker's config does not defeat it.** The `rv_*` options cannot change on a running OSD. They survive a MON override when set in the local `ceph.conf`. The deferred-write settings move nothing onto the copy path.
3. **Capacity is what the design said:** each epoch-start version once per epoch, about 1× the unique bytes changed per retaining OSD. For a database-like workload that is 0.23 % of the image per epoch.
4. **Two of the four bugs found in Phase 3 were in the retention code itself:** the record value and the extending truncate. Both were fixed and are now covered by unit tests; the scenarios found them, as they should. The other two were the client binding and my o06 manifest.

Conditions before v1:
1. **A role-change rule for Q2.**
   - Either hand over size0 and the covered ranges when a replica becomes primary or retainer mid-epoch,
   - or restate Q2 so that runs with recovery allow bounded over-retention: at most one object's epoch-start size per promoted OSD (§1.2).
2. **The shared-blob zero-copy optimisation**, deferred in this spike. Snapshot clones are now 100 % copy, and trim is 4.9× slower (§4). For RBD with snapshots that is the dominant cost.

Also needed, but not blocking:
- the reclaimer (meta collection growth, §3);
- retention configured only in the local `ceph.conf` (§1.4);
- omap and xattr retention (§5);
- a measurement of compressed RBD data;
- an online restore path that flushes deferred writes first;
- moving the copy reads outside the meta lock (§2.1).

The sequential-read cost of redirect (−35 % on o02 after the random first touches) and the faster random writes are trade-offs to state in the paper, not blockers.
