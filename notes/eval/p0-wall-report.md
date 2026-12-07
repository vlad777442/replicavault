# P0 follow-up, wall-numbered epochs (D3): report (2026-12-07)

Protocol, committed before any run: `notes/eval/p0-wall-protocol.md` (`03f2a06`). Runs:
`results/eval/p0-wall/<cell>-r<n>/`, `batch.log`, `summary.json`. Build `rc-eval`
(`8fa1b44`, all 8 OSDs), profile `rv-full-wallep` (`rv-full` + `rv_epoch_clock = wall`),
config A, fsid 93d06126-dd6a-45ae-8bf8-f17c0091e5e3, the P0 policy (T1 = T2 = 2 h), epoch
600 s. 9 counted runs, 2026-12-07 00:44Z–05:45Z, no retries, none dropped. One shakedown run
(`dev/S-I2-Wpost-d1`, not counted) passed the same way.

Every run used the S condition: fresh OSDs, then each OSD restarted with a downtime drawn
from 0–300 s, the condition that put per-OSD boundaries 142–290 s apart in P0.

## Result: 9/9 pass; RV restores one manifest in every run

| Cell | Write vs E | Runs | Pass | RV | RV, retainers' copies | B1 aligned | B3 | Expected (RV/B1/B3) |
|---|---|---|---|---|---|---|---|---|
| S-I1-Wpost | +5 s | 3 | 3 | M0 ×3 | M0 ×3 | M0 ×3 | M1 ×3 | M0/M0/M1 |
| S-I2-Wpost | +5 s | 3 | 3 | M0 ×3 | M0 ×3 | M0 ×3 | M0 ×3 | M0/M0/M0 |
| S-I1-Wpre | −15 s | 3 | 3 | M1 ×3 | M1 ×3 | M1 ×3 | M1 ×3 | M1/M1/M1 |

- **Per object:** 2048/2048 objects at their holder's epoch start from the primaries' copies
  and 2048/2048 from the retainers', in all 9 runs (0 wrong, 0 ambiguous).
- **fsck:** every OSD's deep BlueStore fsck and every restored image's e2fsck clean.
- **No PG moved** during any run (balancer off after balancing; `acting_changed` empty ×9).
- The retainers' image matched the same manifest as the primaries' in 9/9 runs (P0: by
  chance in 4/6 W-in runs).

In P0, the same write time as Wpost (5 s after the group's first boundary) gave an image
matching neither manifest in 6/6 runs.

## The boundaries, measured

Each OSD's boundary was measured from its own records of the incident's epoch (their start,
`rv.ow.start_vt`, converted to wall time through that OSD's clock sample), not taken from
the planner:

| | Value |
|---|---|
| Spread across the 8 OSDs (G_records), per run | 7–20 ms (P0 with per-OSD clocks: 142–290 s) |
| All 8 OSDs' offset from the wall boundary E, per run | a shared offset of −0.09 to +0.09 s, varying run to run |
| chrony offset of each OSD host from NTP, at the incident | 3–250 µs |

The shared per-run offset and the millisecond spread are the measurement's own error: the
clock sample is a `ceph tell` with a ~0.23 s round trip, timed at its midpoint. chrony bounds
the true disagreement between hosts at a quarter of a millisecond. Every OSD began the epoch
at the same wall boundary, within what this testbed can measure, despite vault clocks that
had paused for 3–300 s each.

## Times (report only; each system's own restore, median [min–max])

| Cell | B1 (s) | RV (s) | of which fsck (s) | B3 (s) | RV: longest OSD down (s) |
|---|---|---|---|---|---|
| S-I1-Wpost | 1.9 [1.7–1.9] | 740 [730–777] | 71 [71–76] | 25.4 [25.1–26.3] | 102 [89–113] |
| S-I2-Wpost | 2.1 [1.9–2.1] | 781 [769–806] | 71 [69–74] | 26.0 [26.0–26.6] | 92 [88–97] |
| S-I1-Wpre | 1.9 [1.8–2.3] | 786 [759–799] | 72 [69–74] | 26.4 [26.0–26.7] | 105 [92–117] |

As in P0. The option does not change the restore path's cost.

## What this shows, and what it does not

- With `rv_epoch_clock = wall`, RV's overwrite recovery point is **image-wide**: one shared
  epoch start, so a multi-object write is restored whole (M0 after the boundary, M1 before
  it), under the restart condition that tore it with per-OSD clocks.
- **Residual, not tested:** a write within the hosts' clock skew of the boundary (here under
  0.25 ms) can still be split. The testbed cannot place a write that precisely. Wall-clock
  steps are covered only by the unit tests (`RVWallEpoch.Numbering`). Restarts across the
  boundary and expiry (still on the vault clock) were not exercised here.
- The option is not in `e94457e`; adopting it changes the system the paper evaluates from
  `rc` to `rc` + this option (a change beyond the approved ablation options' role, D3).

## Decision for Vlad (D3)

1. Adopt wall-numbered epochs for the evaluation (E1 onward on `rc-eval`, profile
   `rv-full-wallep`) and claim an image-wide recovery point at the epoch start, with the
   clock-skew residual stated; or
2. keep per-OSD epochs and claim a per-object recovery point (P0's result).

The primary cluster is still on `rc-eval` with `rv-full-wallep`.
