# Campaign 2 development runs (A4, A5) — 2026-12-12

Small-scale dev runs that validated the c2 driver and, in doing so, surfaced
three harness bugs in `scripts/eval/attack.py`. RV export object dumps
(`*/export/`) were removed from these dev dirs after judging; they are
regenerable and large. All evidence JSONs (run.json, judge.json, the B0
check-/read- files, attack records, manifests, epoch dumps, vault scans) are
kept.

## r1 — FAILED (vacuous): attacks destroyed nothing
B0's readback of the RV pools (taken before RV restores) showed every object
of both targets still present (p4 M1, p5 M2). On vanilla B0 must lose
everything, so the run proved nothing. Root causes:
- **A4**: `ceph config set global mon_allow_pool_size_one true` never reached
  the running mons, so `osd pool set <pool> size 1` was refused; the pool
  stayed size 3 and marking one OSD lost + force-create-pg left the data on
  the two surviving replicas.
- **A5**: `osd pool set <pool> min_size 1` was refused by the `nosizechange`
  safeguard a baseline had set, so the PG never isolated to a single holder
  and `mark_unfound_lost delete` found "no unfound objects".

## r2 — FAILED: A4 fixed, A5 still vacuous, RV export hung
A4 now destroyed (B0 readback: p4 missing 10). A5 still produced no unfound
(p5 still intact): on this 8-OSD / 4-host cluster CRUSH has spare OSDs, so the
degraded target PG backfilled onto them and `acting` never collapsed to the
single holder. A4 also left every `-p4` pool at size 1, so the cluster never
returned to HEALTH_OK and the RV offline export timed out after 4 h (its
per-OSD "wait for a safe cluster" step burned 30 min on each of 8 OSDs).

## r3 — CLEAN: full pipeline validated
After the three fixes (tell-mon for the size-one gate; A4 restores pool size
after the destruction; A5 freezes noout/norecover/nobackfill before downing
B,C). B0 loses both targets (p4 missing 10, p5 missing 10); RV restores M1 for
p4 and M2 for p5 at recovery point 0; B1 and B3 outcomes track their intervals;
RV export completed in ~5 min; final fsck clean; rv_all_pass true.
