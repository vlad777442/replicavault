# c2/s4/r1 (tag c2r1s4b), second attempt: stopped by A5's precondition (2026-12-15), not counted

A5 on b3q's copy (T 1610.6, A=osd.2, B=osd.6, C=osd.3): T on A, v2 written (10 objects), B and C
back, T on [6,3,2] with B primary `active+degraded m=10` (B knew it lacked v2). A marked down
7.7 s after noup was unset (the 15 A5 runs that worked: 4.4-10.4 s). From then T stayed
`active+undersized+degraded+wait` for 5 min, PG_DEGRADED cleared at once (the 10 objects were
no longer counted), num_objects_unfound stayed 0, and the hard precondition ("unfound", 300 s)
stopped the attack: A was never marked lost. A, still running ("wrongly marked me down"),
rejoined when the cleanup unset noup; all 10 v2 objects read back as v2 afterwards. Nothing was
destroyed, and the run stopped instead of counting a vacuous cell, as designed.
Not explained further: a peering corner case (the read-lease wait with the prior acting set's
OSD alive but marked down?), 1 of 16 A5 runs so far. Copies attacked before it (rv, A4 and A5) are
in this directory; no restore ran. Files kept.
