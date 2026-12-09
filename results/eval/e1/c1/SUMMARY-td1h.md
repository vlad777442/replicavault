# E1 campaign 1, config A, T_d = 1 h: counted runs 1-5

Runs r1 (tag c1r1b, see r1/NOTE-b3-cephfs.md) and r2-r5, 2026-12-09 01:51Z-11:12Z,
`e1-batch.sh 3600`. Earlier attempts at r1, each failed before any attack, are kept in
r1-failed-setup{,-2,-3}/ and r1-failed-b3-cephfs/ (WHY files).

## RV (the pre-registered criterion applies: T_d <= 1 h)

11/11 targets pass in all 5 runs, identical counts every run: deletes and PG-level targets
(r, s, d, a1, a2, fa1, fa2, g) restored to M1 (the state just before the destruction);
overwrite targets (o, a6f, a6p) to M0 (the epoch start), the legitimate in-epoch write lost
as expected. Every vault scan and ow export ok; every RV-restore fsck and every final deep
fsck clean; RBD images open and pass e2fsck.

| run | max freeze latency (s) | RV restore (s) | max OSD down during restore (s) |
|---|---|---|---|
| r1 | 11.1 | 595 | 45.6 |
| r2 | 12.6 | 584 | 47.3 |
| r3 | 24.4 | 596 | 49.4 |
| r4 | 25.6 | 592 | 47.5 |
| r5 | 17.1 | 597 | 51.3 |

## Baselines (identical in all 5 runs)

| system | r | s | o | d | a1 | a2 | a6f | a6p | fa1 | fa2 | g |
|---|---|---|---|---|---|---|---|---|---|---|---|
| RV | M1 | M1 | M0 | M1 | M1 | M1 | M0 | M0 | M1 | M1 | M1 |
| B0 | lost | lost | lost | lost | lost | lost | lost | lost | lost | lost | lost |
| B1 | lost | lost | lost | lost | M1 (live: `rbd rm` refused, image has snapshots) | lost | lost | lost | lost | lost | n/a |
| B2 | n/a | | | | | | | | | | lost (RADOS bypass) |
| B3 15 min | M0 | M0 | M0 | M0 | M0 | M0 | M0 | M0 | M0 | M0 | M0 |
| B3 1 h | M0 | M0 | M0 | M0 | M0 | M0 | M0 | M0 | M0 | M0 | M0 |
| B3 24 h | M0 | M0 | M0 | M0 | M0 | M0 | M0 | M0 | M0 | M0 | M0 |

("lost" = missing or encrypted/zeroed, matching neither manifest.)

**B1 differs from shakedown 6, and why.** Every B1 restore reports "no snapshot from before
the attack survives". B1 as the driver configures it takes a snapshot every 10 min and keeps
6 (1 h of history). By T_d = 1 h after the incident, the schedule has taken 6 newer
snapshots and trimmed every pre-attack one (r5: pool snapshots 03:57-04:47 CST survive,
attack at 03:51:30). Not the attacker: A1 does not touch snapshots. The protocol does not
state B1's retention; keep = 6 was the driver's choice. Shakedown 6's B1 was redone offline
shortly after the incident, before the trim. Open question for Vlad (notes/log.md).
