# Stage T1m again: about 1 million retired objects per OSD

2026-12-29, 21:56 to 23:13, `scripts/dyn/p5/passcost_t1m.py`, same cluster and build as `../passcost/` (fsid `0dac68ee-a1df-4998-8b61-4db96d635084`, `3b5dd4b`).

In the first run (`../passcost/`, stage T1m) only some collections of the deleted pool were marked retired, 100,000 to 325,000 objects per OSD. The OSD walks a collection's objects at 30 per second before it writes the marker, and starts over at every restart; the stage's own restarts delayed it. Here the stage waited until all 96 collections, 3,600,000 objects, were marked. All other stages are in `../passcost/`.

All reads clean, final deep fsck clean. `tables.md` is made from `run.json` by `scripts/dyn/p5/passcost_report.py`.
