# E1 campaign 6 (trust rows T1 and T2), config A: summary

Systems: RV (rc-eval `8fa1b44`, profile `rv-full-wallep`) and B3 at 15 min (node5's separately
administered cluster). B0 is read back on RV's pools as the loss control, and it lost every
target in every run. Every run's RV fsck and its final fsck came back clean.

The protocol is the campaign 6 section of `notes/eval/e1-protocol.md`, **with amendment 1
(2026-12-21)**. Under that amendment:
- Pass/fail applies only to **t1sym t1d**: host loss while both retaining copies are durable,
  with symmetric windows.
- Everything else is reported, not judged: asymmetric windows (EVAL_CRITERIA.md line 71), t1n,
  t1x and T2.
- The `judge.json` files of t1asym r1 and t2 r1 were written before the amendment. They are kept
  unchanged, and this summary applies the amendment's rule to them.

## T1: node4 wiped permanently (`dd` of the DB and 16 GiB of data, `osd lost`)

How to read the table:
- Times are relative to the target's **T2 deadline**: the end of its delete plus the shorter
  window (1800 s asymmetric, 7200 s symmetric). Negative means before T2.
- The freeze time is the moment the freeze took effect on every holder: the policy set plus the
  largest freeze latency, from each OSD's log line.
- The placement columns count objects of RV's pool by where their copies sat on the primary
  cluster. The classes are exclusive, with the primary taking precedence:
  - prim: the primary (one retaining copy) on node4;
  - ret: the retainer (the other retaining copy) on node4, the primary elsewhere;
  - third: only the non-retaining replica on node4;
  - none: no copy on node4.
- B3's copy is on node5, so primary-cluster placement does not apply to it. Only its outcome is
  given.
- Outcomes: "M1, RP 0" is the state just before the delete. "M0" is the checkpoint before the
  last legitimate write.

| Run | Target (delete before the wipe) | prim | ret | third | none | Wipe start / end vs T2 | Freeze vs T2 | RV outcome | B3 15 min |
|---|---|---|---|---|---|---|---|---|---|
| **t1sym r1 (counted, pass/fail)** | t1d (600 s) | 74 | 160 | 66 | 0 | -6597 / -6096 s | -3573 s | **300/300 M1, RP 0: pass** | M0 |
| t1sym r1 | t1n (4 s) | 119 | 70 | 42 | 69 | -7197 / -6696 s | -4173 s | 300/300 M1, RP 0 | M0 |
| t1asym r1 (counted) | t1x (2100 s) | 69 | 161 | 0 | 70 | +304 / +804 s | +1814 s | **231/300; lost exactly the 69 node4 primaries** | M0 |
| t1asym r1 (counted) | t1d (600 s) | 111 | 44 | 34 | 111 | -1196 / -696 s | +314 s | **189/300; lost exactly the 111 node4 primaries** | M1 |
| t1asym r1 (counted) | t1n (4 s) | 38 | 81 | 110 | 71 | -1796 / -1296 s | -286 s | 300/300 M1, RP 0, the 38 node4 primaries included | M1 |
| **t1asymin r1 (counted, new)** | t1d (600 s) | **105** | 48 | 50 | 97 | -1196 / -698 s | **-585 s** | **300/300 M1, RP 0, the 105 node4 primaries included** | M0 (RP 514 s) |
| t1asymin r1 | t1n (4 s) | 105 | 103 | 32 | 60 | -1796 / -1298 s | -1185 s | 300/300 M1, RP 0 | M1 (RP 216 s) |
| dev r2 (t1sym, dev) | t1d | 79 | 72 | 81 | 68 | -6596 / -6111 s | -3566 s | 300/300 M1 | M0 |
| dev r2 | t1n | 37 | 141 | 86 | 36 | -7196 / -6711 s | -4166 s | 300/300 M1 | M1 |
| dev r3 (t1asym, dev, **vacuous**) | t1x | 80 | 71 | 0 | 149 | +304 / +798 s | +1834 s | 220/300; lost exactly the 80 node4 primaries | M0 |
| dev r3 | t1d | **0** | 70 | 119 | 111 | -1196 / -702 s | +334 s | 300/300 (nothing to lose) | M1 |
| dev r3 | t1n | 32 | 116 | 72 | 80 | -1796 / -1302 s | -266 s | 300/300 M1 | M1 |

### What the rows show

- **Symmetric windows, the pass/fail row.** Host loss while both retaining copies are durable
  lost nothing. That holds in every placement class, including the 74 objects whose primary copy
  was destroyed, and in both t1sym runs (counted r1 and dev r2). **Pass.**
- **Asymmetric windows, freeze after T2 (t1asym t1d).** The pre-registered expected direction
  holds. **111/300 were lost, exactly the objects whose primary was on node4. 189/300 were
  restored, exactly the rest.**
  - The retainers' 30 min window ended at T2. They released their copies at T2, before the
    freeze (+314 s), so for those 111 objects the wiped primary held the only copy.
  - t1x (deleted 2100 s before the wipe, so the wipe itself came after T2) is the same case: it
    lost exactly its 69 node4 primaries.
- **Correction (amendment 1).** The original expectation tied the loss to the wipe relative to
  T2. That was wrong: what decides the outcome is **the freeze relative to T2**.
  - t1asym t1d was wiped 696 s before T2 and still lost data, because the freeze came after T2.
  - The original text is kept in the protocol, with the dated amendment beneath it.
- **Why the 4 s run (t1asym t1n) lost nothing.** The cause is **the freeze before T2, not
  placement**. 38 of its objects had their primary on node4, so there was something to lose. The
  freeze took effect 286 s before that target's T2, so the retainers still held all 38 copies.
- **Detection inside T2 (t1asymin, the run added under amendment 1).** Its pre-registered
  expectation held: 300/300 restored, including all 105 node4-primary objects.
  - **Placement.** It was checked before the delete: 105/300 = 35 % of t1d's objects had their
    primary on node4, against a minimum of 25 %. The names were chosen from the acting sets
    before the workload was written, on 32 PGs.
  - **The freeze reached every holder before T2.** Each holder's frozen line came
    8.9 to 11.1 s after the policy change. The margin before each holder's earliest retainer
    deadline was 584.2 to 586.4 s (osd.0, .7, .3, .6, .2, .4 on node1 to node3); the minimum is
    **584 s**.
  - **No t1d entry was released on any holder,** before or after the freeze, through T2 + 180 s.
- **dev r3 is vacuous for the t1d host-loss question.** None of its t1d objects had its primary
  on node4, so the late freeze (+334 s) had nothing to lose. Its files are kept, and
  `dev/LABELS.md` records the label.
- **B3 survives T1 in every run.** Its copy is on node5. It returns its last completed sync: M0
  or M1, depending on whether the legitimate write was captured.

## T2: all four primary OSD hosts unavailable for 10 minutes, node5 intact

This is reported as two results:

| Run | Outage | During the outage | After the hosts returned |
|---|---|---|---|
| t2 r1 (counted) | 605 s | **B3 restored:** M1 from node5's cluster, first data 25 s after the hosts went down, RP 37 s. **RV could not restore:** the vault is on the unavailable hosts | RV 300/300 M1, RP 0 |
| dev r5 (dev) | 605 s | B3 restored M0 (RP 666 s); RV could not | RV 300/300 M1, RP 0 |

- **The expected direction, "B3 survives T2 and RV does not", holds for the outage, which is
  what T2 tests.**
- RV restored everything once the hosts came back. That is because T2 is unavailability, not
  loss: nothing was destroyed on the hosts. **It is not counted as RV surviving T2.** If those
  hosts had been lost rather than unavailable, RV would have nothing left to restore.

## Runs that failed or were relabelled

All files are kept:
- dev r1: failed. Root's ssh had no known_hosts, so no wipe happened and nothing was destroyed.
  Fixed in `attack.py`.
- dev r4: failed. After T2 the OSDs did not restart because the unit glob matches only loaded
  units. They were started by hand. Fixed in `e1.py`.
- dev r3: vacuous (above).
- **t1asymin r1 printed "STOP RV target failed: []".** That was a harness label, not a result: a
  report-only c6 run has no pass/fail target, so its empty verdict set `rv_all_pass=False`.
  - The run's `judge.json` is kept as written.
  - `e1.py` now treats a c6 run without a pass/fail target as report-only.

## B5 (root-taken LVM thin snapshots under the OSDs): T1

Run `b5/r1`, report only. The protocol is "Campaign 6, B5's T1 row", written before the run.
- **Setup:** config A5, build vanilla, fsid `9efa0626…`.
- **Snapshots:** each host takes one every 15 min and keeps 8. The timers are not synchronized
  across hosts.
- **Wipe:** node4's partitions under the LVM layer were zeroed: each DB partition in full, each
  data partition's first 16 GiB. node4's snapshots went with them. After the wipe, its timer
  ran but every `lvcreate` failed ("Volume group not found"), and `rv-b5 list` finds no
  snapshot on node4.
- **Restore:** for each host, the newest snapshot taken before the target's delete. Every
  surviving OSD's snapshot copy is deep-fscked and every copy is read.

| Target (delete before the wipe) | prim on node4 | another copy on node4 | no copy on node4 | Snapshot used (vs delete) | B5 outcome | B0 |
|---|---|---|---|---|---|---|
| t1d (600 s) | 73 | 152 | 75 | 639 to 641 s before, taken before the legitimate write | **300/300, M0** (RP 640 s) | lost |
| t1n (4 s) | 65 | 106 | 129 | 339 to 341 s before, taken after the legitimate write | **300/300, M1** (RP 340 s) | lost |

- **Expected, and held:** node4's snapshots are gone, so nothing was restorable from osd.0 or
  osd.4. The other six OSDs' snapshot copies passed deep fsck. B5 restored 300/300 of both
  targets, in every placement class, at its last snapshot before the delete.
  - Every object had at most one of its three copies on node4, so losing one host costs B5
    that host's snapshots, not data.
  - The recovery point is set by the snapshot interval, like B3's: 15 min here.
- **Restore time:** 961 s (t1d) and 1034 s (t1n), dominated by the six deep fscks. Object-level
  only (`ceph-objectstore-tool get-bytes`, compared with the client's sha256).
- **Trust:** B5 depends on root on the OSD hosts. An attacker with root on every host defeats
  it; this run does not test that.
- **Deviation, a harness failure.** The run's first restore at T_d (1 h after the delete) did
  not run: `b5-restore.py` inverted its `--tag`/`--before` check and exited with a usage error,
  so the judge counted every object as lost.
  - That record is kept as `judge-restore-failed.json` and `run-before-restore-rerun.json`.
  - After the fix, the restore was rerun with `b5-t1.py --restore-only` from 13:50, 65 min after
    the delete instead of 60. It used the same snapshots: the timer had been removed at the end
    of the run, so nothing had rotated out. The live cluster was not touched in between.
