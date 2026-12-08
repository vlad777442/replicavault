# RV restore development tests (not counted), 2026-12-08

Scripts `rr*.sh` and logs `rr*.log` are copies of the drivers run from node0.

| Dir | What | Result |
|---|---|---|
| rvrestore-1 | 40 objects (20 deleted) + a deleted pool of 20 | attempt1: export waited 30 min per OSD (`wait_clean` read `pg stat` at the wrong level); the entries passed their 2 h deadline mid-test and were released, so the re-run found nothing (as designed: the T_d = 3 h case). Partial attempt (osd.0-4): 20/20 deletes and 16/20 pool objects restored exactly |
| rvrestore-2 | the same, redone | deletes 20/20 exact (vault, 2 holders each); deleted pool 20/20 exact (retired PGs, 3 holders each) |
| rvrestore-3-rbd | 1 GiB ext4 image, 32 files, `rbd rm` | rebuilt from vaulted rbd_id/rbd_header (30 objects): opens, e2fsck clean, 36/36 manifest items and 30/30 image objects exact |
| rvrestore-4-rgw | 10 × 16 KiB + 10 × 6 MiB keys deleted, `gc process --include-all` | 30 rados objects (20 heads) written back, `object reindex`: 20/20 keys exact through S3 |
| rvrestore-5-cephfs | 20 files deleted ~1 min after writing | 0/20 by name: no backtraces yet (the MDS writes them when journal segments expire); files only in lost+found by inode number |
| rvrestore-5b-cephfs | same, MDS journal flushed after writing | 20/20 names, contents wrong: the `layout` xattr still named the original data pool |
| rvrestore-5c-cephfs | same, layout pool rewritten to the restore pool | 20/20 files exact, by name (V6: yes, from backtraces) |
| rvrestore-6-xattr | one object with a user xattr, deleted | the vault entry keeps the xattr |
| rvrestore-7-ow | A7 on a librados pool (30 × 64 KiB) and A6 full on a 1 GiB image, each after a legitimate write 5 s after E | one offline pass (`export --ow-jobs`): pool 30/30 exact at M0 (the 9 objects written after E match M0 only); image exact at M0, opens, e2fsck clean. First run stopped at `mon_max_pg_per_osd` (dev pools); the re-run's ow-write failed on a dispatch bug (fixed) and was finished by hand on the same export |

## e1.py shakedowns (small scale, T_d = 5 min; not counted)

| Dir | Tag | Result |
|---|---|---|
| shake-1-failed-redeploy | c1r0d | redeploy EBUSY: CephFS still held its pools. Fix: fail and remove every filesystem first |
| shake-1-failed-b3-first-sync | c1r0d2 | B3 24 h copy had no first RBD checkpoint after 1 h: the enable-time mirror snapshot predates node5's peer registration and is never synced. Fix: wait for the peer, one manual mirror snapshot per image (initial sync); node5 cleanup of earlier runs |
| shake-2-failed-b0-flags | c1r0d3 | redeploy EPERM: B0's `nodelete` on the previous run's pools (`b0-safeguards.sh remove` called with no pools). Fix: pass every pool |
| shake-3-failed-freeze-stamp | c1r0d4 | everything up to the freeze ran; the freeze-latency parser failed on a local-offset log stamp. Fix: timezone-aware parsing; that measurement no longer aborts a run |
| shake-4 | c1r0d5 | **first end to end.** RV attempt 1 (`rv-attempt1/`): `vault-scan --export-vault` aborted on an entry name over NAME_MAX (RGW tail), hiding the rest of that OSD's entries (scan_rc=1). Attempt 2 (`rv-attempt2/`, `restore-rv`, same cluster state, inside the window): 10/11 targets; a6f empty because `export --ow-jobs` kept only the last image job per pool. Attempt 3: **11/11 RV targets pass**, every scan ok, every fsck clean, RBD images open and pass e2fsck; freeze latency 4-25 s. Baselines as expected (B0 loses all; B1 loses A2 targets and librados; B2 loses to the bypass; B3 15m/1h/1d restore M0, losing M1). Also fixed: the judge counted unchanged items (M0+M1) as failures; B1 restored A1-on-RBD from a snapshot though `rbd rm` was refused (now reads the live image) |
