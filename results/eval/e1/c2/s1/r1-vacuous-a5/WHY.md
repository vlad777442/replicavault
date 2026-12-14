# s1/r1 superseded — A5 vacuous at full scale (2026-12-13)

This was the first **full-scale** (300-object) counted run of campaign 2. It judged
`rv_all_pass=True` with a clean final fsck, but the B0-first readback caught that **A5
destroyed nothing**: `b0 rv/p5 -> M2` (all 10 v2 objects read back intact,
`kept_acked_overwrites: true`), so RV's M2 "restore" was vacuous. A4 was genuine
(`b0 rv/p4 -> lost`, 44 objects destroyed; RV recovers them).

Cause: `attack.py` `a5()` ran `osd lost A` only as a fallback (when `mark_unfound_lost
delete` was refused within 10 s). At small scale (dev) it was refused, so `osd lost A`
ran and A's only copies of the v2 objects were discarded. At full scale the delete cleared
unfound on the first try, the fallback was skipped, and A — only *downed*, not *lost* —
stayed an authoritative source and recovered all 10 v2 objects back live on rejoin.

Fix: `a5()` now runs `osd lost A` unconditionally before `mark_unfound_lost delete`
(re-validated standalone: 10/10 v2 objects `ObjectNotFound` after the attack, cluster
HEALTH_OK). The counted set was rerun into `s1/rN`. Files here are kept per CLAUDE.md
("keep failed runs' files"); A4 data in this run is valid, A5 is vacuous.
