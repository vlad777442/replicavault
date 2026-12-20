# E1 campaign 4 (A10: attacks against B3's sync), config A: summary

Counted set **s1**, runs r1-r5 at T_d = 1 h; development run `dev/r1` (pass, not counted).
rc-eval `8fa1b44`, profile `rv-full-wallep`, windows 2 h, harness `e521761` (campaign 4 section of
`notes/eval/e1-protocol.md`). Copies: rv, b3q (B3 at 15 min), b3h (B3 at 1 h). Attacks: campaign 1's
full set. After T_d, B3 is restored twice: from its newest checkpoint before each attack (`b3`) and
from its first completed checkpoint after it (`b3post`).

## Outcomes (identical in all five runs, apart from the pre-attack recovery points)

| Target (attack) | RV | B3 pre-attack checkpoint | B3 post-attack checkpoint, 15 min and 1 h |
|---|---|---|---|
| r (A1 librados delete) | M1, RP 0 | M0 or M1 | lost: deletion propagated |
| s (A2 pool snapshots, delete) | M1, RP 0 | M0 or M1 | lost: deletion propagated |
| d (A3 pool deletion) | M1, RP 0 | M0 or M1 | no checkpoint: every export attempt failed (4 at 15 min, 1 at 1 h, each run) |
| o (A7 overwrite/truncate/zero) | M0 (epoch start) | M0 or M1 | destroyed state propagated |
| a1 (A1 RBD remove) | M1, RP 0 | M0 or M1 | no checkpoint: no attempt (no mirror snapshot of a removed image) |
| a2 (A2 RBD snap purge, remove) | M1, RP 0 | M0 or M1 | no checkpoint: no attempt |
| a6f, a6p (A6 encryption, full, 10 %) | M0 (epoch start) | M0 or M1 | encrypted state propagated |
| fa1, fa2 (A1, A2 CephFS) | M1, RP 0 | M0 or M1 | lost: deletion propagated |
| g (A1 RGW deletes) | M1, RP 0 | M0 or M1 | lost: deletion propagated |

**RV passes 5 of 5** (all 11 targets every run); every RV fsck and final fsck clean. Freeze
latency 0.1-29.5 s.

**B3's pre-attack checkpoints survive the next sync** in every run, at both intervals: each
target restores to M0 or M1 from the checkpoint before its attack, after at least one later sync
attempt from the damaged source. Measured recovery points (incident minus restored source time),
55 cells per interval:

| | median | min | max | restored M1 (legitimate write kept) |
|---|---|---|---|---|
| B3 15 min | 459 s | 51 s | 820 s | 18 of 55 |
| B3 1 h | 1085 s | 329 s | 2219 s | 0 of 55 |
| RV overwrites (o, a6f, a6p; deletes are 0) | 439 s | 320 s | 515 s | 0 of 15 (by design) |

## What A10 shows

- Where a sync completes from the destroyed source (librados and CephFS deletes, RGW deletes,
  overwrites, encryption), the copy's **newest** state is the destroyed one: B3 is protected only
  by keeping older checkpoints, as configured (secondary-side snapshots, immutable export
  history, Object Lock versions). Its recovery depends on the defender restoring the right,
  older checkpoint, i.e. on knowing the incident time.
- Where the source is gone (pool deleted, RBD image removed), no later checkpoint is taken at all;
  the last pre-attack checkpoint stays the newest.
- The post-attack wait found every target already had a post-attack attempt at T_d (1 h) in
  r1-r5 (wait 2 s); the four removed RBD images were recorded as `source_image_gone`
  (harness change after the dev run, see the protocol).
