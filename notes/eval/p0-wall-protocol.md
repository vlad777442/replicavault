# P0 follow-up: wall-numbered epochs (D3), protocol and expected outcomes

Written and committed before any counted run, 2026-12-07. Vlad, 2026-12-06: "try wall-clock
epochs", after P0's stop rule fired (`notes/eval/p0-report.md`). `EVAL_CRITERIA_P0.md` is
unchanged; this note adds runs, it does not alter P0's criteria or results.

## Question

With `rv_epoch_clock = wall`, do all holders share their epoch boundary, so that RV restores
an image to one application manifest even when a two-object write lands just after the
boundary, under the condition that tore the image in P0 (OSDs restarted with 0–300 s
downtimes, which spread per-OSD boundaries 142–290 s apart)?

## Set-up

As P0 (config A, epoch 600 s, T1 = T2 = 2 h, the 8 GiB ext4 image, B1 aligned, B3 every
2 min, the a6 full incident, fresh OSDs and S restarts per run), except:
- build `rc-eval` (`8fa1b44`), profile `rv-full-wallep` = `rv-full` + `rv_epoch_clock = wall`
  (startup option, locked; the rest of the profile and the policy unchanged);
- the upmap balancer is switched on before the pool is created and off once the pool is
  balanced, for the rest of the run (P0 report, observation 1);
- each OSD host's chrony state is recorded at the incident.

## Cells (3 runs each, 9 runs)

E is the wall boundary of the chosen epoch. B3's ticks fall on wall multiples of 120 s, so E
is also a B3 tick.

| Cell | Write | Incident | RV expected | B1 expected | B3 expected |
|---|---|---|---|---|---|
| S-I1-Wpost | E + 5 s | after B3 captured M1 (tick E + 120 s) | M0 | M0 | M1 |
| S-I2-Wpost | E + 5 s | before the next tick | M0 | M0 | M0 |
| S-I1-Wpre | E − 15 s | E + 5 s or later, after B3 captured M1 (tick E) | M1 | M1 | M1 |

In P0, Wpost's write time (5 s after the first boundary of the group) was inside G and gave
"neither" in 6/6 W-in runs.

## Measurements

- The wall boundary per OSD, measured independently of the planner: each OSD's records of
  the incident's epoch carry their start in vault time (`rv.ow.start_vt`); through that OSD's
  clock sample it gives a wall time. Reported per OSD relative to E, and G_records = their
  spread. Sampling error about ±0.2 s (the `ceph tell` round trip).
- The restore uses, per OSD, the vault time at E estimated from the samples, moved 2 s
  earlier (the previous epoch's records start 600 s earlier, so this selects the same
  records; stated in `rv-rbd-restore.py`). Criterion 2 uses each OSD's measured record start.
- Everything P0 reports: per-object correctness from both copies, matches for RV (primaries'
  and retainers' copies), B1 and B3, legitimate-write survival, times, downtime, fsck.

## Pass criteria (per run)

1. RV (the primaries' copies) matches the expected manifest.
2. Every object restored by RV equals its state at its own holder's epoch start, from both
   copies.
3. Aligned B1 matches its expected manifest.
4. B3 matches its expected manifest, restored after another sync cycle.
5. Every fsck is clean.

## Expected

- G_records within the sampling error (well under 1 s); every cell passes; the retainers'
  image matches the same manifest as the primaries'.
- If any run's RV image matches a manifest other than the expected one, or neither, that is
  the result: stop and report.

## Not tested here

- Writes within the clocks' skew of E (chrony: tens of µs on these hosts): the residual the
  design states; this testbed cannot place a write that precisely.
- Wall-clock steps (covered by the unit tests `RVWallEpoch.Numbering`), restarts across E,
  and expiry, which stays on the vault clock.
