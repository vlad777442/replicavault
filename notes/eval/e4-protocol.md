# E4 protocol with AB6: capacity (draft 2026-12-27; approved by Vlad 2026-12-28, before any run)

**Approved: settings share a cluster, one pool each, instead of one cluster per setting** (plan.md §4: 85 h). E4 measures bytes, not speed. Every pool gets the same open-loop operation trace at a rate the cluster holds with room to spare, so a neighbour does not change what a pool writes, destroys or keeps.

| Run | Build, `rv_epoch_seconds` | Pools | Hours (estimate) |
|---|---|---|---|
| 1 | vanilla | no protection; B1 at 10 min (the epoch), 15 min, 1 h; B3 at 15 min, 1 h, 24 h | 26 (one 24 h cycle) |
| 2 | rv-full, 600 | 2 h/2 h | 9 |
| 3 | rv-full, 600 | 2 h/30 min | 9 |
| 4 | rv-full, 300 | 2 h/2 h | 9 |
| 5 | rv-full, 1800 | 2 h/2 h | 9 |

About 62 h. The approved draft had runs 2 and 3 on one cluster, and said they would split if vault bytes could not be measured per pool online. They cannot (point 1 below), so they are split.

- `rv_epoch_seconds` is per OSD, so AB6's points need their own clusters. Windows are per pool (policy file, RC_REPORT).
- RV runs: 1 h without measurement, then three windows (6 h), then no more writes until everything is released (2 h).
- Still one long run per setting, as EVAL_CRITERIA.md allows.
- Trace: synthetic unless an IBM trace with deletes is confirmed. Writes, overwrites and deletes at stated rates, seeded, identical for every pool.

**Per setting, over time:** live bytes; history bytes (vault, snapshot clones, node5's copies); total physical bytes on both clusters; the busiest OSD; the measured recovery-point age.

**To settle before the first run**
1. **Settled 2026-12-28, from the source (not yet checked on a cluster):** vault bytes cannot be split per pool online. BlueStore credits every vault entry and record to the store's meta pool (`extra_pool_id = META_POOL_ID`, `BlueStore.cc:18897, 19295, 19643`), whichever pool the data came from. `rv counters dump` is per pool, but counts only what was retained, not what was released. With one RV setting per cluster, the meta pool's figure is that setting's vault (plus the OSD's own small metadata).
2. **Set 2026-12-28, before any run** (`bench/e4trace.py`): one RBD image per pool, 25 GiB, 80 % of its 4 MiB objects live (20 GiB, constant). Per pool: 4 overwrites/s of 64 KiB, Zipf 0.99, scattered; 0.05 deletes/s of a whole object (discard), each with one 4 MiB write into a free object. Offline count for 2 h: 28,800 overwrites (17,398 distinct blocks when counted per 600 s epoch), 360 deletes, so about 2.5 GiB destroyed per window, 13 % of the live data. The rates are chosen for scaled windows, not taken from a real workload. RBD rather than raw objects, because B3 then syncs incrementally (its strongest form); its raw path copies the whole pool every time.
3. A run counts only if no operation failed, no pool fell more than 5 s behind its trace, all 8 OSDs stayed up, and the final deep fsck is clean.

**Also fixed before any run** (`bench/e4.py`)
- History kept by B1 and B3 covers RV's 2 h window, at least one checkpoint: 12, 8, 2 snapshots (10 min, 15 min, 1 h); B3 8, 2, 1 (15 min, 1 h, 24 h).
- Every E4 pool gets the PG placement of `bench-rbd` in E3's `layout.json` (E2's needs the RGW and CephFS pools, which E4 does not create), so settings do not differ by placement.
- Sampled every minute: each OSD's own per-pool space figures, `ceph df`, and node5's `ceph df`. For the busiest OSD, RV's figure is its pool plus the meta pool; the others' is their pool.
- RV runs: 7 h of trace (the first hour not reported), then no writes for the window, one epoch and 15 min. At the end the stopped OSDs are scanned for entries left. Vanilla: 25 h of trace.
- The vanilla run has 10 pools of 128 PGs (seven settings, three empty ones), about 480 PGs per OSD, so `mon_max_pg_per_osd` is raised from 250 to 600 there. It is an admission limit, not a layout or space setting.
- **Check of RV's figure, smoke test `rv-asym`, 2026-12-29:** the meta pool grew by 351.6 MiB; the trace gives 392.3 MiB for two copies (deleted objects, plus the distinct blocks overwritten per epoch in objects that existed at its start). The missing 40.7 MiB matches the overwrites before the first epoch boundary, when the images had been filled in that same epoch and there was no earlier state to keep; the gap stays constant afterwards. The reported part of a run starts after 1 h.
- **B3 made stronger than its defaults, before any counted run (2026-12-29).** The history copy on node5 wrote whole 4 MiB objects for each change; in the smoke test that inflated its history many times over, and took 76 to 194 s for a 2 GiB image. It now writes only the 4 KiB blocks that differ (`b3-rbd-checkpoint.py --fine`; test on node5: a mixed delta of 8,332 KiB wrote 8,332 KiB, checksums equal). E1's runs used the old mode; it holds the same content, and E1 reports no history size.
- The 24 h mirror schedule starts at the run's own first copy. By default it fires at 00:00 UTC, about 13 h into a run, and a copy 24 h old would never be observed.

**2026-12-29, while the vanilla run is under way; nothing in a running run changes (Vlad).**
- **Due and overdue entries over time come from the OSD logs and the final scan, no extra sampling.** Checked on E3's `rv-full` logs: every releasing pass logs how many entries were due and how many it released, and every released entry logs its deadline (`expiry`) and the pass's vault time (`now_vt`). A backlog would show as due above released, passes cut at 10,000, and entries released long after their deadline. Limit: entries due between two passes are seen only at the next one. The final scan shows what is left. If a run's logs turn out not to settle it, that is reported and sampling is added between runs.
- **Between runs:** a run starts only if it can end 30 min before CloudLab's expiry (allowance 10.5 h; 10 h 50 min for `rv-e1800`), and each run's results are committed and pushed when it ends. The vanilla run is not repeated before the RV runs if it is not valid.

## Amendment, 2026-12-30: B3's 15 min and 1 h points of the first `vanilla` run are not used

The history copy on node5 (my tool, not `rbd-mirror`) could not keep a 15 min interval on a 25 GiB image and held up the other copies (evidence in `notes/log.md`, 2026-12-30). The run's files are kept. Its unprotected and B1 pools stand. Proposed, not yet decided: copy only what changed since the last copy, from a source a new sync cannot disturb, one worker per image, and repeat the B3 pools with the same trace, rates and length.

**Decided 2026-12-30 (Vlad), before the repeat:** the fix above is made and the vanilla run is repeated after the RV runs, before AB4 and AB5. It uses the same driver, trace, seven pools and length as the first, so the load on the cluster is the same; results go to `results/eval/e4/A/vanilla-r2`. B3's points come from the repeat, whatever they show. The unprotected and B1 pools are then measured twice, and both runs are reported.
