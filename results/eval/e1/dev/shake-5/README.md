# Shakedown 6, full scale (tag c1r0d6), T_d = 5 min, 2026-12-08 (development, not counted)

End to end in one driver run (`driver.log`): setup, workload (full scale), B0/B1/B2/B3
(15m, 1h, 1d) setup, E = 1796764800, legitimate writes, every attack, freeze (latency
16-27 s), every restore, judge.

- **RV: 11/11 targets pass** (`judge.json`): every export scan ok, every overwrite dump ok,
  every OSD fsck clean; the four restored RBD images open and pass e2fsck. RV restore
  598 s in total; each OSD down at most 48.6 s.
- B0 loses everything; B2 loses the bucket to the RADOS bypass; B3 (all three intervals)
  restores M0, losing the M1 writes made after its last sync.
- **B1, redone twice on the same cluster state** (`redo_b1.py`, earlier files in
  `b1-attempt1/`, `b1-attempt2/`):
  1. restore_b1 took the newest snapshot, which B1 had taken after the attack (destroyed
     state), and misparsed `rados lssnap` (its "N snaps" line). Fixed: the newest snapshot
     taken before the target's own attack.
  2. the pool-snapshot names file was a JSON list; `b1-snapshots.py` reads one name per
     line. Fixed.
  After both: B1 restores M0 for A1 (CephFS, librados), A6 and A7 (aligned snapshots),
  the A1 RBD image is intact (rm refused: it has snapshots), and A2 (snapshots purged),
  the deleted pool and the pool whose snapshots were purged are lost.
