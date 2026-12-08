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
