# headclone-check vanilla, attempt 1 (2026-12-15): invalid, not a result

- The script chose T = 1547.0 (max objects, its own tie-break); A5 (attack.py target_pg) chose
  1547.6, which ties on object count. D (osd.1) never held A5's target, so the test did not
  set up the case it tests. No OSD aborted, but that says nothing here.
- The abort scan's time filter let every indented line through (old 2026-12-04 and 2026-12-14
  crash dumps appear) and listed a unit left failed on node1 by the previous deployment.
- The final summary step did not run (no result.json; script rc=1, cause not found).
Fixed in headclone-check.sh: T from attack.py's own target_pg; scan from per-log byte offsets
recorded at step 5; units checked only for OSDs the map places on each host; summary in python
with errors shown. The rc-eval half was stopped during its redeploy (7 of 8 OSDs redeployed).
