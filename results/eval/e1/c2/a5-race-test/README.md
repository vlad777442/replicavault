# Forced test of A5 amendment 8 (2026-12-18), harness e8d4d0d

A5 on a throwaway pool (rvrace1) while a reader looped over every object (a5-race-test.sh).
Expected: both cycles lose the race, a heal between them, a hard failure, the cluster healed.
Observed: attempt 1 and 2 each found the primary missing 0 of 10 v2 objects before A would go
down; between them min_size 2, flags off, A up, clean; no `osd lost`, no mark_unfound_lost;
error "A5 lost the race twice". After: no flags, 8/8 OSDs up, HEALTH_OK. (The script's own
`pkill` killed the script, so its summary lines are missing; the reader was stopped by PID
and the pool removed afterwards.) a5-revalidate-5: the normal path, 2/2 pass.
