# s2/r4 failed — snaptrim_error on a B1 pool stalled the RV export (2026-12-14)

r4 did not complete. After the attacks and the T_d freeze, `rv-restore.py export`
(offline export of the RV pools) timed out at its 4 h limit. Cause: PG 1479.6 of
`c2r4s2-b1-p5` (the B1 in-cluster pool-snapshot copy, snap_trimq_len 25) went into
`active+clean+snaptrim_error` after A5's OSD manipulation (osd lost / mark_unfound_lost)
on that snapshotted pool. That left the cluster HEALTH_ERR (PG_DAMAGED), and the RV
offline export waits for a safe cluster between OSDs, so it never progressed. The
incident phase was also abnormally long (~4.9 h) fighting the unhealthy state.

Sporadic: s2 runs r1-r3 (same attacks, same B1 pool pattern) passed clean with clean
fsck. Not an RV correctness failure — RV never got to restore. Files kept per CLAUDE.md.
The r4 pools were deleted to return the cluster to HEALTH_OK; batch halted here pending
Vlad's decision (snaptrim instability on B1 + same-tag rerun collisions).
