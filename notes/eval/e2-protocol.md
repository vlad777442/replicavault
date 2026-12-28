# E2 protocol, config A (written 2026-12-21, before any E2 measurement)

`EVAL_CRITERIA.md` (Protocol) and `plan.md` §4.2 govern. This file fixes what they leave open. E2 is report only. Driver: `scripts/eval/bench/e2.py`; one run = `bench.py run`; results in `results/eval/e2/A/<system>/`.

## Systems and order

| Leg | System | Build | Profile |
|---|---|---|---|
| 1 | `vanilla` | vanilla | vanilla |
| 2 | `rv-full` | rc-eval | rv-full-wallep (the system evaluated as RV, criteria change 1) |
| 3 | `vanilla-nodefer` | vanilla | vanilla-nodefer (`bluestore_prefer_deferred_size_hdd = 0`) |
| 4 | `rv-noow` | rc-eval | rv-noow (overwrite retention off) |
| 5–8 | B1 and B3 at 15 min and 1 h | vanilla | vanilla; four workloads only (below) |

- The order puts the main comparison first, in case the experiment ends early. S6 fits after leg 2 once its bundle exists; otherwise the legs continue.
- `rv-noow` uses rc-eval, not rc, so both RV legs run the same binary.
- Policy: `policy-default.conf`, windows 2 h / 2 h. A leg lasts longer than that, so entries are released during the later rounds: the steady state an operator would see.

## One leg

1. A new cluster (`teardown.sh`, then `create-cluster.sh` with `OSD_SERIAL=1`), then RGW on node4, CephFS (MDS on node2, node3) and the S3 users.
2. Bench pools of 128 PGs, autoscaler off. **Every leg has the same PG placement** (`results/eval/e2/A/layout.json`): the balancer settled it once, in a smoke test before any counted run; each leg reapplies its upmaps, and stops if any PG's acting set differs. `noscrub` and `nodeep-scrub` set on every system: when a scrub of a fresh pool starts is random, and would add noise that has nothing to do with the system.
3. Fill a **100 GiB** RBD image with sequential 1 MiB writes. The OSDs' caches total about 32 GB (8 × 4 GB), so a smaller image would be read from memory.
4. **Five rounds.** Each runs all 17 workloads in this order: rbd randwrite, randread, mix (4 KiB); seqwrite and seqread 64 KiB, then 1 MiB; rados write, seq, rand; rados delete; cephfs create, stat, unlink; rgw put, get, delete. Rounds rather than five repeats in a row, so slow drift (fill level, vault size, fragmentation) spreads over every workload the same way.
5. 30 s warm-up, 120 s measured. `rados-delete` is measured by count: 300,000 objects of 4 KiB, refilled before each round, the first 10 % as warm-up.
6. At the end: OSD crashes listed; every OSD stopped, then a deep fsck of all eight at once (separate disks); OSDs restarted.

Fragmentation from the random writes is still there when the sequential reads run, on every system. E3 measures that effect by itself.

## Failures

A run fails if the tool fails, an OSD is down, or more than 0.1 % of its operations return errors (every error count is recorded). A failed run keeps its file as `…-failed<n>.json` and is repeated once in place. A second failure stops the leg.

## B1 and B3 rows

rbd randwrite 4 KiB, rbd mix, rados write and rados delete, each over two full intervals (`plan.md`). At 15 min that is 30 min per run, about 10 h per system for 5 runs. **At 1 h it is 2 h per run, about 40 h per system.** The harness for these rows is not written yet.

**Run counts (Vlad, 2026-12-21, before any of these runs):** 5 at 15 min; 2 at 1 h, about 16 h per system, with more added if time allows. The 1 h rows are below the 5 runs `EVAL_CRITERIA.md` asks for, a deviation the report must state. With 2 runs, report both values and no confidence interval. Whether more runs are added depends only on machine time, never on the results.

## Changes before the first counted run (2026-12-21)

The smoke test (`vanilla`, 17 of 17 workloads, fsck clean, kept outside `results/`) showed that the first draft would have confounded systems with PG placement. A redeploy gives the pools new ids, and OSD ids depended on which host finished first, so each leg would have had its own placement. In the smoke test's, one OSD was primary for 1.63 times its share of `bench-rbd`. All five rounds of a leg share one placement, so the confidence intervals would not have shown it. Hence the new cluster per leg and the fixed layout. **Limit:** the absolute numbers are those of one placement. It was settled in the second smoke test (`rv-full`, 17 of 17, fsck clean): on `bench-rbd` the busiest OSD is primary for 22 of 128 PGs, against 16 if even.

## Change after leg 1 (`vanilla`), before any other system was measured (2026-12-21)

**Problem.** `cephfs-create` puts all 8 threads in one shared directory. The MDS splits that directory as it grows (`fragmentdir`), and its log shows every create waiting behind the split, for up to about 220 s. In `vanilla`, 3 of 8 runs completed nothing in their 120 s, and the other five gave 580 to 1,868 ops/s. The failure rule discarded the three and repeated them, which overstates throughput.

**Change, the same on every leg.** Nothing in Ceph's configuration changes.
1. **Added after the five rounds:** `cephfs-dirs-create`, `-stat`, `-unlink`, five times. Each thread fills directories of its own, 1,000 files each, far below the split size (10,000). Before it, the OSDs restart, RGW stops, and node2's MDS is made active. The deep fsck comes after it. These are the CephFS rows of the paper's figure.
2. **Kept in the rounds:** the shared-directory workloads, so that every leg's rounds are the same as leg 1's. Two failures there no longer stop the leg. **Every attempt is reported, the zeros included**; a median of the kept runs alone must not be.

Leg 1 was completed on its own cluster (`e2.py leg --tail-only`), after its first fsck, so it has two fscks. The change was decided from vanilla's results only.

## B1 rows on RBD (2026-12-24, before any of these runs)

Driver: `scripts/eval/bench/e2b.py`; results in `results/eval/e2/A/b1-15m/`. The two RBD workloads (random write 4 KiB, 70/30 mix), vanilla build, a new cluster with E2's PG layout and a filled 100 GiB image.

- **Snapshots kept:** 2 h of history, RV's window, as in E1 ("matched horizon"): 8 at 15 min, 2 at 1 h.
- **Conditioning, not measured:** random writes until the first snapshot is due for trimming (2 h). Without it the early runs would contain no trimming.
- **A run** is two full intervals (30 min at 15 min), workloads alternating, 5 runs each. It counts only if it holds at least one snapshot and one trim, and none failed. fio's one-second averages are kept.
- **Comparison:** E2's `vanilla` runs lasted 120 s on an image without this conditioning, so they are not a matched control. A vanilla leg with the same conditioning and length is proposed to Vlad.
- **Not covered here:** the rados write and delete rows, and every B3 row. They do not fit the clusters as planned; the change is with Vlad.

## B1 and B3 rows on raw RADOS: changed before any run (Vlad approved, 2026-12-24)

**Deviation from `plan.md` §4.2.** As planned (full speed over two intervals) one run would write 1.7 TB raw at 15 min and 7.0 TB at 1 h, and the delete run would need 20 or 78 million prefilled objects. The cluster has 7.8 TB free. B3 exports the whole pool at each sync into 7-day locked storage on node5, with about 560 GB usable.

- **`rados-rewrite`** replaces rados write: full rewrites of a fixed set of 4,000 objects of 4 MiB (17 GB), chosen at random, 16 in flight.
- **`rados-delete-rate`** replaces rados delete: 500 deletes/s of 4 KiB objects, open loop. The measure is latency, taken from each delete's scheduled time, not top speed.
- **15 min interval only.** The 1 h row is dropped for these two workloads.
- Two full intervals per run (30 min), 5 runs, on vanilla, B1 and B3 alike, so that each has a matched control.

Details fixed on 2026-12-25, before any run (driver `bench/e2r.py`):

- One leg per system (`vanilla-rados`, `b1-15m-rados`, `b3-15m-rados`), each a new cluster with E2's PG layout. Two phases, each on its own pool: deletes, then rewrites. Only the pool under test is snapshotted or exported.
- Each phase starts with at least 2 h of the same workload, unmeasured, on every system, so that B1 keeps 2 h of snapshots (8) and trims in every run, as in its RBD rows.
- A run is valid if no operation failed, all 8 OSDs were up and, inside the measured window: B1 had at least one snapshot and one trim, none failed; B3 completed at least one export, none failed; vanilla had neither. An export longer than the interval is a result: its duration is reported.
- **Changed on 2026-12-26, before any counted run (Vlad approved), after the driver's smoke test:**
  - **B3 exports from pool snapshots.** Plain `rados export` aborts when a listed object is deleted before it is read, which at 500 deletes/s happened every time. The primary now snapshots the pool every 15 min (the last 2 kept) and node5, with its read-only key, exports each new snapshot. The copy is point-in-time (restore checked: 32,500 of 32,500 objects). A valid B3 run also has at least one snapshot in its window. The snapshots' cost on the primary counts as B3's. The primary's admin can stop future snapshots, not touch the locked copies. E1's B3 rows used the plain export and stay as recorded.
  - **The delete row runs at 50 deletes/s, not 500, on vanilla, B1 and B3** (91,500 objects per run). A snapshot export reads about 220 small objects/s, so 915,000 objects would take about 70 min against the 15 min interval. This row therefore shows delete latency at a light load. The export's speed limit is itself reported.
- Every OSD host's CPU and 10 GbE counters are sampled every 10 s in all three legs, for B3's source-side cost.

## Extra legs (2026-12-24, before any of these runs)

Proposed to Vlad, who answered "proceed after fsck is done". They add measurements and change nothing approved earlier.

- **`vanilla-long`** (`e2b.py`): vanilla with b1-15m's image, conditioning and run length, without snapshots: the control for B1's RBD rows.
- **`rv-nodefer`** in E2 (`e2.py`, profile `rv-full-nodefer`): full RV with `bluestore_prefer_deferred_size_hdd = 0`, the setting of `vanilla-nodefer`.
- **`vanilla-nodefer`** in E3, 5 replicates, E3's protocol unchanged.

### B3's RADOS export tool (2026-12-26, before any counted RADOS run)

`rados -s <snapshot> export` does not complete either while objects are deleted, once the pool has
more than one snapshot: a listing at the newer snapshot also names objects that only the older one
still holds, and the tool aborts on the first (ENOENT). Reproduced on a throwaway pool; it completes
again once the older snapshot is trimmed. Trimming cannot be waited for: the default HDD trim sleep
(5 s) is too slow for 45,000 deletes per interval.

B3's raw-RADOS rows therefore use `scripts/eval/baselines/b3-rados-snapexport.py` on node5: the
same snapshot, read one object at a time as `rados export` does, skipping names that do not exist
at the snapshot, and failing if the snapshot is gone at the end. It copies data, xattrs, omap,
namespace and locator (not omap headers) and has its own import. No Ceph change; the read-only key,
the object-locked bucket, the interval and the workloads stay as approved. E1's B3 rows used plain
`rados export` and are not affected.

### B1 on RBD at 1 h: snapshots removed before the final fsck (2026-12-27, before the leg)

After the last measured run, `e2b.py` stops the snapshot service, deletes the remaining snapshots
and waits for trimming (at most 4 h) before the deep fsck. No measured run changes. The `b1-15m` leg kept
its 8 snapshots, and its fsck took 25 h; fsck time is therefore not comparable between the two legs.

## B3 on RBD: smaller design (Vlad approved, 2026-12-27, before any run)

**Deviation from `plan.md` §4.2.** Each history checkpoint of the 100 GiB image can rewrite 100 GiB on node5, which has about 295 GiB usable left.

- Same image, workloads, 2 h conditioning, run length (30 min) and 5 runs as `b1-15m` and `vanilla-long`, which are the comparison. Vanilla build, new cluster, E2's PG layout.
- rbd-mirror in snapshot mode, one mirror snapshot every 15 min. **No history checkpoints on node5** (`b3hist`): that copy runs only on node5 and puts no load on the primary. E1 showed that history restores; the recovery point with history would be older than what these rows show, and the report must say so.
- **15 min only.** The 1 h row (2 runs, decided 2026-12-21) is dropped.
- Reported: client throughput and latency, the OSD hosts' CPU and 10 GbE counters (every 10 s), and how far the mirror falls behind. A sync longer than the interval is a result, not a failed run.

## Config B: no `prefer_deferred_size_hdd = 0` systems (Vlad approved, 2026-12-27)

`vanilla-nodefer` and `rv-nodefer` are not run on config B, in E2 or E3: the option applies to rotational devices only, and config B's OSDs are on SSDs. To be confirmed there from the running OSDs (`bluestore_prefer_deferred_size` in effect).
