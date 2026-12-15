# A4+A5 re-validation 2 (2026-12-14): stopped after trial 3

- Trials 1, 2: A4 and A5 pass the independent client checks (A4: exactly T's 44 objects gone;
  A5: 10 unfound, 0 of 10 v2 objects readable as v2). No extra OSD needed downing in either.
- **osd.5 aborted at 21:37:15 (node1, rc-eval 8fa1b44), during trial 2**:
  `FAILED ceph_assert(head_obc)` in `PrimaryLogPG::recover_missing`, from `recover_primary`,
  on pg 1523.6 = pool `c2r4s3-b1-p5`, s3 r4's B1 copy, left on the cluster. That PG was already
  `active+clean+inconsistent`: A5's `mark_unfound_lost delete` left its snapshot clones
  headless. The trials' A4 remaps started recovery of a clone whose head is gone. Just before,
  RV's recovery hook logged `skip ... o000007 ... path=recovery: stat (2) No such file`.
  `recover_missing` is byte-identical in vanilla and rc-eval (the assert is vanilla code);
  whether vanilla aborts on the same state is NOT yet shown. Excerpt: `osd5-crash-excerpt.log`.
  osd.5 was left down (unit failed, `Restart=no`) and was marked out by the MON after 10 min.
- Trial 3: A5 stopped on its new precondition ("A (osd.2) left T's acting set: [7]"): A4's
  last wait returned after one clean `pg stat` read right after `osd in 7`, before that remap
  showed; osd.5's out-marking moved PGs too. Fixed in attack.py (newer map + 3 clean reads).
  The driver script then exited 1 without a message; trials 4-10 did not run.
Files: `a4-N.json`, `a5-N.json`, `trial-N.json`, `run.log`, the script `a45-revalidate.sh`.
