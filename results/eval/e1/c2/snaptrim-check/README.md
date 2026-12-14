# A5 on a pool-snapshot pool: headless clones (2026-12-14)

Why: c2/s2/r4 failed when PG 1479.6 of the B1 copy `c2r4s2-b1-p5` logged
`scan_snaps no head for ...o000029:4`, went `inconsistent`, then
`active+clean+snaptrim_error`, and the RV export's exact-`active+clean` waits stalled
until its 4 h limit. ReplicaVault retention had been active on that PG seconds before,
so we checked whether ReplicaVault causes it.

Test (`scripts/eval/snaptrim-check.sh <label>`), identical on both builds: pool of
300 x 64 KiB, pool snapshot S1, overwrite all objects (so each has an S1 clone on all
replicas), snapshot S2, A5 (`attack.py a5`, with `osd lost A` unconditional), deep scrub
of the target PG, remove S1 and S2, read PG state, scrub reports and OSD logs.

| build | after deep scrub | after trim | `no head` log lines | headless objects |
|---|---|---|---|---|
| rc-eval (8fa1b44) | active+clean+inconsistent | active+clean+inconsistent+snaptrim_error | 56 | exactly A5's 10 destroyed objects |
| vanilla (c92aebb) | active+clean+inconsistent | active+clean+inconsistent+snaptrim_error | 58 | exactly A5's 10 destroyed objects |

Both builds: 10 scrub errors, `list-inconsistent-snapset` error `headless` on each of the
10 objects. **This is vanilla Ceph's behaviour, not ReplicaVault's**: `mark_unfound_lost
delete` removes the head but leaves its snapshot clones, which scrub then reports as
headless and snapshot trimming cannot trim.

Consequence for E1 c2: on the B1 copy (pool snapshots every 10 min), A5 leaves the
destroyed objects' clones headless. B1 still restores p5 to M1 from its snapshot
(s2 r1-r3), but the PG turns inconsistent / snaptrim_error once a scrub or a trim of
that snapshot reaches it (r4). Reported as a B1 observation. The harness now treats
`active+clean+<flags>` as settled and records such PGs in run.json `pg_flags` (323916c).
The rc-eval run's script stopped silently after its log scan; its result.json and the
pool cleanup were completed by hand with the same code (vanilla's run completed itself).
