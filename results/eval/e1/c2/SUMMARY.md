# E1 campaign 2 (A4, A5 on librados pools), config A: summary

Counted set **s4** (harness amendments 5-8, `notes/eval/e1-protocol.md`), rc-eval `8fa1b44`,
profile `rv-full-wallep`, windows 2 h, fsid 93d06126-dd6a-45ae-8bf8-f17c0091e5e3.
Runs r1-r5 at T_d = 1 h (inside the window, vault time), r6-r10 at T_d = 3 h (outside), plus one
vanilla run (`v/r1`, B0 only). s2 and s3 are superseded (`SUPERSEDED.md` in each).
Outcomes are each copy's restored state, matched against the client's manifests: M0 (epoch
start / first checkpoint), M1 (after the legitimate write), M2 (M1 plus A5's acknowledged v2
overwrites, the state just before the destruction). "lost" = destroyed objects not restorable.

| Copy / target | T_d 1 h (r1-r5) | T_d 3 h (r6-r10) |
|---|---|---|
| RV, A4 (p4) | **M1 5/5**, recovery point 0 s | lost 5/5 (window expired) |
| RV, A5 (p5) | **M2 5/5**, recovery point 0 s | lost 5/5 (window expired) |
| B0 (on RV's pools, vanilla readback) | lost 5/5, 5/5 | lost 5/5, 5/5 |
| B1 (pool snapshots) | lost 5/5, 5/5 | lost 5/5, 5/5 |
| B3q (15 min) p4 / p5 | M1 4, M0 1 / M1 5; RP 130-780 s / 46-605 s | M0 4, M1 1 / M1 4, M0 1; RP 321-880 s / 102-825 s |
| B3h (1 h) p4 / p5 | M0 5 / M0 5; RP 1372-3281 s / 1545-3453 s | M0 3, M1 2 / M0 3, M1 2; RP 277-3035 s / 443-3202 s |
| B3d (24 h, scaled) p4 / p5 | M0 5 / M0 5; RP 1704-3610 s / 1871-3784 s | M0 5 / M0 5; RP 2416-4917 s / 2571-5075 s |
| vanilla (v/r1) | B0 lost p4, p5 | - |

Pass/fail (RV, T_d inside the window): **pass in 5 of 5 runs**; every RV fsck and final fsck clean
in all 10 runs; the early-release check passed in every run where a window passed (r6-r10);
freeze latency (slowest OSD) 12.8-30.6 s. RV at T_d = 3 h loses both targets: detection after
the window, as the plan states (report only). B3 survives at both T_d and loses the work since
its last completed checkpoint; B1 and B0 lose at both (same authority).

Failed and redone runs, all kept with a WHY file: `s4/r1-failed-a4-check` (A4 check counted
clones), `s4/r1b-failed-a5-unfound` and `s4/r8-failed-a5-b3export` (B3q's export raced A5;
amendment 8), `s4/r6-failed-disk-full` (node0's root volume full). After amendment 8 no A5
needed its retry (r8-r10, v/r1: attempt 1 every time).
Restore times and steps per copy: each run's `run.json` (`restore`).
