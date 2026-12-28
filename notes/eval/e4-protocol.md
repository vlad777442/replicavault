# E4 protocol with AB6: capacity (DRAFT, 2026-12-27, not approved, nothing run)

**Proposal: settings share a cluster, one pool each, instead of one cluster per setting** (plan.md §4: 85 h). E4 measures bytes, not speed. Every pool gets the same open-loop operation trace at a rate the cluster holds with room to spare, so a neighbour does not change what a pool writes, destroys or keeps.

| Run | Build, `rv_epoch_seconds` | Pools | Hours (estimate) |
|---|---|---|---|
| 1 | vanilla | no protection; B1 at 10 min (the epoch), 15 min, 1 h; B3 at 15 min, 1 h, 24 h | 26 (one 24 h cycle) |
| 2 | rv-full, 600 | windows 2 h/2 h; windows 2 h/30 min | 9 |
| 3 | rv-full, 300 | 2 h/2 h | 9 |
| 4 | rv-full, 1800 | 2 h/2 h | 9 |

- `rv_epoch_seconds` is per OSD, so AB6's points need their own clusters. Windows are per pool (policy file, RC_REPORT).
- RV runs: 1 h without measurement, then three windows (6 h), then no more writes until everything is released (2 h).
- Still one long run per setting, as EVAL_CRITERIA.md allows.
- Trace: synthetic unless an IBM trace with deletes is confirmed. Writes, overwrites and deletes at stated rates, seeded, identical for every pool.

**Per setting, over time:** live bytes; history bytes (vault, snapshot clones, node5's copies); total physical bytes on both clusters; the busiest OSD; the measured recovery-point age.

**To settle before the first run**
1. Vault bytes per pool while the OSDs run. An offline scan gives them, but only at the end. If they cannot be split online, the two window settings need separate clusters (one more run, 9 h).
2. Rates and dataset size. node5 has about 295 GiB usable until the E2 exports' locks expire (from 2027-01-02); three B3 pools must fit.
3. Rates must hold in every pool: a run counts only if no pool fell behind its trace.
