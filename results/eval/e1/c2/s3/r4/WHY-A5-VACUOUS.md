# c2/s3/r4: A5 vacuous on rv and b3q (found 2026-12-14)

The batch judged r4 OK (`rv_all_pass` true), but A5 destroyed nothing on two copies:

| copy | A5 waits that timed out | `mark_unfound_lost delete` | B0 / system read |
|---|---|---|---|
| rv  | `T on A`, `unfound` | "pg has no unfound objects" | B0: M2 (10/10) |
| b3q | `T on A`, `T on ABC`, `unfound` | "pg has no unfound objects" | |

`attack.py a5` records a wait's timeout as a note and goes on, so the cells look like results.

**Cause (rv, from osd.2's log, pg 1521.6):** with B, C (osd.0, osd.1) down and `noup`, the up set
became `[2]` (A), but from epoch 40587 the acting set was `[2]/[2,6]`: osd.6 still held a complete
copy from an earlier interval (`pi=[40571,...)`; A4 on the same copy had just remapped PGs), and
Ceph's acting-set choice adds such a stray to an undersized PG. The v2 overwrites went to osd.2 and
osd.6, so downing and losing A left nothing unfound. Intermittent: it depends on whether a stray
copy is still there. b3q: up set itself moved (`[3,1]` -> `[5,3,1]` -> `[2,3,1]`) in that minute;
cause not confirmed, effect the same.

**Earlier counted runs:** the same timeouts appear in s2: r1 b1 and b3q, r2 b1, r3 b1 and b3d
(baseline cells, read as survived although nothing was destroyed). s2's RV cells had no timeouts.

Files kept. The p5 cells named above are not valid results.
