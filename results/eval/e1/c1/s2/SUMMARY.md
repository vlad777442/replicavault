# E1 c1 (config A), counted set s2: runs 1-10

Protocol: notes/eval/e1-protocol.md, including the amendments of 2026-12-09 (B1 keeps 12 snapshots;
incident phase drawn per run, attack at setup + 300 s + U[0, 3600 s), legitimate writes 180 s before it).
Runs 1-5 at T_d = 1 h (inside the 2 h window: pass/fail), runs 6-10 at T_d = 3 h (outside: report-only).
Run 6 is the redo (tag c1r6s2b) of an attempt that crashed in the harness, kept in r6-failed-early-manifest/.
Generated from each run's judge.json. Systems: b3q/b3h/b3d = B3 at 15 min, 1 h, 24 h.

## Per run

| run | T_d | seed | phase in RV epoch / B3 15m / B3 1h (s) | RV | freeze latency (s) | early release | final fsck |
|---|---|---|---|---|---|---|---|
| r1 | 1 h | 3936426691 | 463 / 463 / 463 | 11/11 pass | 4.6-25.1 | n/a (T_d 1 h) | clean |
| r2 | 1 h | 218233692 | 430 / 130 / 2830 | 11/11 pass | 6.5-29.2 | n/a (T_d 1 h) | clean |
| r3 | 1 h | 1700895739 | 257 / 257 / 257 | 11/11 pass | 8.9-30.1 | n/a (T_d 1 h) | clean |
| r4 | 1 h | 2070299897 | 181 / 481 / 1381 | 11/11 pass | 5.7-27.3 | n/a (T_d 1 h) | clean |
| r5 | 1 h | 3666212980 | 416 / 716 / 1616 | 11/11 pass | 14.4-25.6 | n/a (T_d 1 h) | clean |
| r6 | 3 h | 3003988685 | 283 / 883 / 2683 | 0/11 pass (outside window, report-only) | 11.6-18.4 | no early release | clean |
| r7 | 3 h | 1061985779 | 58 / 658 / 658 | 0/11 pass (outside window, report-only) | 1.2-29.9 | no early release | clean |
| r8 | 3 h | 425905385 | 377 / 77 / 977 | 0/11 pass (outside window, report-only) | 4.9-29.0 | no early release | clean |
| r9 | 3 h | 3156946984 | 32 / 632 / 632 | 0/11 pass (outside window, report-only) | 0.4-29.3 | no early release | clean |
| r10 | 3 h | 2411861047 | 32 / 632 / 632 | 0/11 pass (outside window, report-only) | 0.5-27.8 | no early release | clean |

T_d = 1h (5 runs), per system, all targets pooled:

| system | cells | outcomes | kept legit write | recovery point s: median [min-max] |
|---|---|---|---|---|
| b0 | 55 | lost 40, lost (destroyed state) 15 | 0 | - |
| b1 | 50 | lost 20, M0 20, attack refused by Ceph 5, M1 5 | 5 | 311 [18-589] (n=25) |
| b2 | 5 | lost 5 | 0 | - |
| b3d | 55 | M0 55 | 0 | 2351 [1099-3709] (n=55) |
| b3h | 55 | M0 55 | 0 | 1985 [272-3311] (n=55) |
| b3q | 55 | M0 51, M1 4 | 4 | 594 [141-861] (n=55) |
| rv | 55 | M1 40, M0 15 | 40 | 0 [0-467] (n=55) |

T_d = 3h (5 runs), per system, all targets pooled:

| system | cells | outcomes | kept legit write | recovery point s: median [min-max] |
|---|---|---|---|---|
| b0 | 55 | lost 40, lost (destroyed state) 15 | 0 | - |
| b1 | 50 | lost 30, lost (destroyed state) 15, attack refused by Ceph 5 | 0 | - |
| b2 | 5 | lost 5 | 0 | - |
| b3d | 55 | M0 55 | 0 | 2622 [518-4285] (n=55) |
| b3h | 55 | M0 47, M1 8 | 8 | 715 [49-2768] (n=55) |
| b3q | 55 | M0 44, M1 11 | 11 | 461 [87-951] (n=55) |
| rv | 55 | lost 40, lost (destroyed state) 15 | 0 | - |

## Notes

- **RV, T_d = 1 h:** 55/55 cells pass. Deletes and PG-level destruction come back at M1, which keeps the legitimate write, with a recovery point of 0. Overwrites come back at the epoch start, M0, with recovery points of 181-467 s, equal to the drawn phase in the epoch.
- **RV, T_d = 3 h:** every entry was released: 0/55 cells, report-only.
  - The early-release check passed in all five runs: no early release, nothing never seen. Every entry was observed present within about 300 s before its deadline: r 80, s 40, o 60, d 24 per run.
  - Every final fsck was clean.
- **B1, 12 snapshots, T_d = 1 h:**
  - Restored 5 of its 10 targets in every run. M0 or M1 depends on whether the last snapshot came after the legitimate write.
  - Lost the 4 targets whose attack removes the snapshots (a2, d, fa2, s).
  - a1 is recorded as attack refused by Ceph.
- **B1 at T_d = 3 h:** lost everything, because the 2 h of snapshots no longer reach back before the attack.
- **B3:** kept the legitimate write only when a sync completed between the write and the attack. That happened in 4 of 55 cells at 15 min and T_d = 1 h, and in 19 of 165 cells at T_d = 3 h. B3 is unaffected by T_d.
- **B3 at 24 h:** its recovery point is bounded by the checkpoint taken at setup (b3_first_checkpoints), not by a 24 h schedule. This is a scaling artifact of these runs; the designated 24 h run is still to do.
- **Runs 9 and 10:** their phases differ by 0.5 s by coincidence. The seeds, the u values (3182 s and 3241 s) and the setup times all differ.
- **Freeze latency:** 0.4-30.1 s across all OSDs and runs.
