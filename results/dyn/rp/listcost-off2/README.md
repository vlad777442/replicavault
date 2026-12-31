# What the reclaimer's scan costs clients with rv_reclaim_names_first off

For the evaluation: with the option off the reclaimer behaves as in `3b5dd4b`, whose scan is `8fa1b44`'s. Data: `../listcost-off/` (09:00) and this directory (10:10), 2026-12-31.

**Setting.** Phase 5 cluster (c220g2, four SSD OSDs, release build `ed3af82`, option off, `rv_reclaim_interval` 60 s, 600 s epochs), roughly 0.9 to 1.3 M held entries per OSD (estimated from what was released before), all frozen: nothing is released, the passes only scan. RBD 4 KiB at 70 % of the highest rate, 5-min runs.

| p99, ms | write | 70/30 mix |
|---|---|---|
| no pass (`../listcost/`, two runs) | 9.6, 9.0 | 10.0, 9.5 |
| option off, a pass a minute | 35.4, 36.4 | 16.3, 16.3 |

Operations/s with the option off: 0.98 to 0.99 of the target on writes, 1.00 on the mix.

**A scan reads every entry's attributes and took 49 to 289 s here,** so with a pass every minute an OSD scans most of the time. `scanning` in `run.json` is a **lower bound**: a scan is recorded when it ends, and those still running shortly after a run are missing. Where it says 0 for an OSD, a scan was most likely running throughout.

**What this does and doesn't show.** The cost grows with the number of entries held; a small vault costs little. It was measured only at this size, so it says nothing exact about the evaluation's legs. A run is affected if its OSDs hold many entries, whether or not anything is released.
