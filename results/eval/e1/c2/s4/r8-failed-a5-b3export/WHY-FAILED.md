# c2/s4/r8: stopped by A5's unfound precondition (2026-12-17), not counted. Cause found.

A5 on b3q's copy (T 1833.6, A=osd.3, B=osd.0, C=osd.2). T on ABC passed at 19:58:00 CST; A was
marked down at 19:58:04; no unfound appeared, the one `pg repeer` (amendment 7) at 19:59:06 changed
nothing, and the precondition stopped the attack at 20:03:08. Nothing destroyed.

Cause: B3q's 15-minute `rados export` of the pool started at 19:58:02 (node5
/root/b3-rados-checkpoints.jsonl), between those two steps. A client read of an object missing on
the primary triggers its recovery at once, whatever `norecover` says, so B pulled the 10 v2 objects
from A before A went down. osd.0's log shows `lc 48822'57` (10 missing) at 19:57:59 and no `lc`
(none missing) at 19:58:05. With nothing missing there is nothing to become unfound.
The earlier stall (r1b-failed-a5-unfound) is the same: that export started at 12:15:45, between
T on ABC (12:15:43) and A down (12:15:47). The "+wait" state was incidental.
Files kept.
