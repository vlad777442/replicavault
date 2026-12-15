# headclone-check vanilla, attempt 2 (2026-12-15): invalid, not a result

T was chosen with attack.py's target_pg at step 1 (1549.0), but A5 chose again after step 3,
when snapshot clones count as objects, and took 1549.6. D (osd.4) never held A5's target. No
OSD aborted; that says nothing. Fix: `attack.py a5 --pg T` (default unchanged). The rc-eval
half was stopped during its redeploy.
