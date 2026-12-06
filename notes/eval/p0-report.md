# P0, the pilot incident: report (2026-12-06)

Protocol and criteria: `EVAL_CRITERIA_P0.md` (frozen); set-up choices: `notes/eval/plan.md`
amendments of 2026-12-06. Runs: `results/eval/p0/<cell>-r<n>/` (run.json with the verdict),
`batch.log`, `summary.json` (`scripts/eval/p0-summary.py`), `policy.conf`.

Config A (8 HDD OSDs on node1–node4), build `rc` (`e94457e`, all 8 OSDs report
19.2.3-21-ge94457e), cluster fsid 93d06126-dd6a-45ae-8bf8-f17c0091e5e3, epoch 600 s,
T1 = T2 = 2 h. An 8 GiB ext4 RBD image (64 files, 16 of them 12 MiB), fresh OSDs per run.
B1: RBD snapshots aligned to the epoch boundary. B3: rbd-mirror snapshot mode to node5,
every 2 min, with node5-side checkpoints. Incident: in-place encryption of every file
(`attack.py a6 --mode full`). 18 counted runs, 2026-12-06 06:28Z–17:57Z, no retries, no
dropped runs. The four shakedown runs in `results/eval/p0/dev/` are not counted (their
`.NOTE` files say why).

## Result: all five criteria pass in 18/18 runs; the stop rule fires (W-in)

| Cell | Runs | Pass | G (s), median [min–max] | RV | RV, retainers' copies | B1 aligned | B3 |
|---|---|---|---|---|---|---|---|
| F-I1-Wout | 3 | 3 | 0.02 [0.02–0.03] | M0 ×3 | M0 ×3 | M0 ×3 | M1 ×3 |
| F-I2-Wout | 3 | 3 | 0.02 [0.02–0.03] | M0 ×3 | M0 ×3 | M0 ×3 | M0 ×3 |
| S-I1-Wout | 3 | 3 | 265 [170–290] | M0 ×3 | M0 ×3 | M0 ×3 | M1 ×3 |
| S-I2-Wout | 3 | 3 | 244 [244–273] | M0 ×3 | M0 ×3 | M0 ×3 | M0 ×3 |
| S-I1-Win | 3 | 3 | 240 [221–245] | neither ×3 | neither, M1, M0 | M0 ×3 | M1 ×3 |
| S-I2-Win | 3 | 3 | 221 [142–248] | neither ×3 | M0, neither, M0 | M0 ×3 | M0 ×3 |

"Matches" is the pre-registered definition: the image opens, `e2fsck -fn` is clean, and
every file equals the manifest. Every restored image in every run opened and passed fsck.

1. **W-out, RV matches M0:** 12/12.
2. **Every RV object at its own holder's epoch start:** 2048/2048 objects from the
   primaries' copies and 2048/2048 from the retainers' copies, in all 18 runs, W-in
   included. 0 wrong, 0 ambiguous.
3. **Aligned B1 matches M0:** 18/18.
4. **B3:** M1 in all 9 I1 runs; in all 9 I2 runs the last checkpoint before the write (M0).
   In all 18 the restored checkpoint was restored *after* the next sync cycle had
   completed; in I2 that next cycle had already carried the encrypted state to node5.
5. **fsck:** every OSD's deep BlueStore fsck before its offline restore (8 per run) and
   every restored image's e2fsck clean.

**Expected outcomes, as pre-registered:** both held.
- W-in: RV's image matched neither M0 nor M1 in 6/6.
- RV lost the legitimate write in all 18 runs (as did aligned B1, by construction). B3
  kept it in 9/9 I1 runs and lost it in 9/9 I2 runs.

## The epoch question

The holders' epoch boundaries are as far apart as the reclaimer phase predicted:
- **F** (fresh deploy): G = 0.02–0.03 s. The vault clocks all start together.
- **S** (restarts with 0–300 s downtimes): G = 142–290 s.

In every W-in run the write spans two RBD objects on PGs with different primaries. One
primary's epoch started before the write, the other's after it. RV restores each object
correctly to its own holder's epoch start, so the file comes back half M0, half M1:

| Run | Write after first boundary (s) | Object A: primary, start vs write | Object B: primary, start vs write | Retainers' image |
|---|---|---|---|---|
| S-I1-Win r1 | 32.5 | osd.6 before → M0 | osd.4 after → M1 | neither (retainers 4 after, 6 before) |
| S-I1-Win r2 | 7.7 | osd.6 before → M0 | osd.5 after → M1 | M1 (retainers 5, 2 both after) |
| S-I1-Win r3 | 5.5 | osd.2 before → M0 | osd.4 after → M1 | M0 (retainer 0 holds both, before) |
| S-I2-Win r1 | 188.8 | osd.2 before → M0 | osd.5 after → M1 | M0 (retainer 3 holds both, before) |
| S-I2-Win r2 | 68.3 | osd.5 before → M0 | osd.1 after → M1 | neither (retainers 1 after, 2 before) |
| S-I2-Win r3 | 80.8 | osd.5 before → M0 | osd.6 after → M1 | M0 (retainers 3, 7 both before) |

The retainers' image matched one manifest in 4 of 6 runs only because both objects'
retainers happened to fall on the same side of the write. That is chance, not a property.

**Conclusion:** with today's per-OSD vault clocks, RV provides a **per-object** recovery
point (each object to its own holder's epoch start), not an image-wide one. A multi-object
write that lands within G of a boundary can be torn in the restored image. With fresh OSDs
G is about 20 ms, but any restart, or anything else that stops the vault clock, moves an
OSD's boundary by that downtime, and it never re-aligns. This is the case the stop rule
names: the claim, and possibly the design, change before E1. Vlad's decision (D3); the
candidate fix, `rv_epoch_clock=wall`, exists in rc-eval (`5e6fde5`, `8fa1b44`, default off)
and has not been run in P0.

## Recovery point, restore time, downtime (report only)

Each system's own restore, from the start of its restore to a first usable image. The
driver ran the restores one after another (B1, then RV, then B3 after waiting for its
next sync cycle) and its verdict times are measured from the incident's end, so the
verdict's B3 time (about 850 s) contains RV's restore and that wait. Both are in
`summary.json`; the table uses the systems' own durations. Median [min–max] over 3 runs.

| Cell | B1 (s) | RV (s) | of which BlueStore fsck (s) | B3 (s) | RP age B1 (s) | RP age B3 (s) | RP age RV (s), over the holders | RV: longest OSD down (s) |
|---|---|---|---|---|---|---|---|---|
| F-I1-Wout | 1.9 [1.9–2.0] | 726 [699–745] | 72 [67–72] | 25.3 [24.8–25.4] | 162 [151–163] | 53 [42–53] | 162 [152–163] | 101 [93–114] |
| F-I2-Wout | 2.0 [2.0–2.2] | 760 [750–761] | 69 [66–71] | 25.5 [25.3–26.3] | 9 [9–9] | 20 [19–20] | 9 [9–9] | 101 [94–109] |
| S-I1-Wout | 2.0 [1.8–2.1] | 743 [742–776] | 69 [68–73] | 25.6 [24.8–26.2] | 351 [284–387] | 44 [43–51] | 97–351 | 103 [87–106] |
| S-I2-Wout | 2.0 [1.9–2.0] | 759 [741–773] | 70 [70–73] | 25.2 [25.1–25.6] | 311 [301–337] | 8 [8–8] | 63–311 | 84 [84–99] |
| S-I1-Win | 1.9 [1.9–2.0] | 765 [743–794] | 72 [71–72] | 26.3 [25.1–26.4] | 245 [226–250] | 183 [148–206] | 4–245 | 106 [106–129] |
| S-I2-Win | 2.0 [2.0–2.0] | 751 [740–784] | 73 [70–75] | 25.7 [25.3–25.7] | 138 [133–253] | 68 [61–69] | 4–517 | 99 [85–123] |

- **Recovery-point age** = incident start − source time of the restored state: B1's
  snapshot time, B3's checkpoint source time, RV's holders' epoch starts (a range, since
  each holder has its own). In the I2 cells the incident follows the write within about
  4 s (W-out) or about 60 s (W-in), so B3's age there is small although it lost the write.
  The age alone does not say which writes survived; the table above does.
- **RV restore** is offline: the OSDs are stopped one at a time (noout), each for 84–129 s
  (fsck, owrestore, restart, back to active+clean), and the image is assembled from the
  dumps. The cluster stays online throughout, at reduced redundancy for the PGs of the
  stopped OSD. Without the fsck about 70 s less. B1 and B3 cause no source downtime.
- **Not comparable yet:** this is one 8 GiB image on a quiet cluster. E5 measures restore
  time properly.

## Observations

1. **The upmap balancer moved PGs during 4 of 18 restores** (F-I2-Wout r3, S-I1-Win r2,
   S-I2-Wout r1, S-I2-Win r3; 4–10 PGs each, every move to a single target OSD; the
   `pg_upmap_items` of S-I2-Win r3 match its moves exactly). That was despite the driver
   waiting for no new upmap for 150 s before the workload. Criterion 2 still held in all
   four: the OSD that lost a PG vaulted it as a stray, and owrestore reads a removed
   clone's vault entry first (the d3 fix). Proposal for E1's protocol: switch the balancer
   off once the pool is balanced, before the workload, and record it. This is a
   test-harness choice, not a change to RV.
2. **The policy was not recorded per run.** p0.py read `/etc/ceph/replicavault-policy.conf`
   on node0, which has none, so every run.json has `policy: null`. The file on node1–node4
   was identical, root:root 0644, last written 2026-12-05 18:35Z (before the batch);
   recorded once in `results/eval/p0/policy.conf`. Fixed for the next experiments by
   reading it from an OSD host.
3. **RV's dumped object bytes are not in git** (~540 MB per run, 9.6 GB in all; 1.1 GB from
   the dev runs, taken out of the unpushed commit before any push, at Vlad's request). They
   are on node0's disk only, listed with sha256 in each run's `rv/dump.sha256`. They go with
   the experiment (expires about 2026-12-11) unless copied off.

## Stop

Per `EVAL_CRITERIA_P0.md`: W-in matched neither manifest, so RV provides a per-object
recovery point, not an image-wide one. Before E1, Vlad decides:
- **D3:** keep per-OSD epochs and state the per-object recovery point (with G as measured),
  or adopt the wall-clock epochs (`rv_epoch_clock=wall`) and rerun the W-in cells with it.
  That option's residual: boundaries agree only to within clock skew.
- Whether to switch the balancer off during E1 restores (observation 1).
- Then AB1, and `EVAL_CRITERIA.md` stage 2, which records this as a changed definition.
