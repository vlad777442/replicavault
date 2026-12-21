# Campaign 6 development runs (none counted)

| Run | Variant | Label |
|---|---|---|
| r1 | t1sym | failed before the wipe: attack.py's ssh as root had no known_hosts; nothing destroyed (notes/log.md 2026-12-20) |
| r2 | t1sym | development pass |
| r3 | t1asym | **vacuous for host loss on t1d:** none of its 300 t1d objects had its primary on node4 (8 PGs per pool), so its t1d pass tested nothing about losing the primary's copy (protocol, campaign 6 amendment 1). t1x lost the 80 with primary on node4 |
| r4 | t2 | failed after the outage: the OSDs were not restarted (systemctl glob); B3's restore during the outage had worked |
| r5 | t2 | development pass |
