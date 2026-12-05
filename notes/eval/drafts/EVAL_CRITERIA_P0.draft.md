# Evaluation criteria, stage 1: P0 and AB1 (DRAFT, not frozen)

On approval this file is copied to the repository root as `EVAL_CRITERIA_P0.md`, committed before any measurement, and never edited afterwards.

P0 and AB1 may fix definitions (which acknowledgement and epoch boundaries exist, what a recovery point means for an image). They may not be used to choose thresholds.

## Definitions

- **M0, M1:** manifests of every file in the guest filesystem (path, size, sha256), plus a sha256 of every 4 MiB image object. M0 is taken with the filesystem synced and idle. M1 is taken after the legitimate write completes and is flushed.
- **Boundary gap G:** the interval, in wall time, from the first to the last epoch boundary before the incident, among the OSDs whose copies are used to restore the image.
- **Matches a manifest:** the image maps and mounts read-only, `e2fsck -fn` reports no errors, and every file equals that manifest, with no file missing or extra. The journal is replayed on a copy first.
- **Straddling trial (AB1):** at least one delete was issued while the killed OSD was in the acting set, was acknowledged to the client after the kill, and is absent from that OSD's PG log, read offline.
- **Lost delete:** an acknowledged delete with no intact entry on any OSD after recovery, checked by a disk scan against the client's checksum.

## P0: the pilot incident

Config A, build `rc` (`e94457e`), epoch 600 s, T1 = T2 = 2 h, an 8 GiB RBD image with ext4. 3 runs per cell.

| Factor | Levels |
|---|---|
| Epoch phases | **F:** freshly deployed OSDs. **S:** OSDs restarted with downtimes drawn uniformly from 0–300 s |
| Incident timing | **I1:** after B3 captured M1 and finished the transfer. **I2:** before B3 captures M1 |
| Spanning write (two objects, PGs with different primaries) | **W-out:** outside G. **W-in:** inside G. W-in runs in condition S only: in F the gap may be too short to hit |

That is 2 × 2 × W-out plus 2 × W-in = 6 cells, 18 runs. The incident is in-place encryption of the guest's files. Each OSD's clock (`rv clock dump`) is sampled every 10 s.

**Pass criteria:**
1. W-out: RV restores an image that matches M0, in every run.
2. Every object restored by RV equals its state at its own holder's epoch start, in every run, W-in included.
3. Epoch-aligned B1 restores M0, in every run.
4. B3 restores M1 in I1, and its last completed checkpoint before M1 in I2, in every run. That checkpoint is still restorable after another sync cycle.
5. Every fsck after every run is clean.

**Expected, and reported whatever happens:**
- W-in: RV's image matches neither M0 nor M1.
- RV loses the legitimate write in I1 and I2. B3 keeps it in I1 and loses it in I2.

**Stop rule.** If criterion 1, 3 or 4 fails, or if W-in matches neither manifest, stop and report before E1. In the second case RV provides a per-object recovery point, not an image-wide one, unless Vlad decides on a design change.

**Report only:** surviving legitimate writes, time to a first usable image, time to verified completion, source downtime, and G for every run.

## AB1: one retainer or two

Config A, build `rc-eval`, size 3. The sequences are in `notes/eval/plan.md` §5. The only difference between cells is `rv_retain_policy`. `rv_stray_retention` is off for the causal test. A second set with it on is reported separately.

**Trials per policy and sequence:** until 20 straddling trials, or 100 trials. Kill delays are calibrated beforehand on when the kill lands, never on losses.

**Pass criteria:**
1. `both` and `all`: 0 lost deletes in every trial, straddling or not.
2. Permanent loss (wipe) of one OSD during the window: `both` and `all` lose 0 retained objects. At least 5 runs per k.
3. Every fsck is clean.

**Expected, reported whatever happens:**
- `replica`: lost deletes in the sequence that kills the designated replica, and unvaulted deletes under size 1 and `primary-temp`.
- `primary`: lost deletes in the sequence that kills the primary.
- With k = 1, permanent device loss loses the entries that OSD held.
- With stray retention on, some or all of the single-retainer losses disappear.

If `replica` loses nothing, that is the result. The test is not changed to produce a loss.

**Report only:** the number of straddling trials, separately from trials whose kill landed after both commits.
