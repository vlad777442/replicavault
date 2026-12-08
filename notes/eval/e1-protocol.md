# E1 protocol (DRAFT, 2026-12-08; committed before the first counted run)

Governing criteria: `EVAL_CRITERIA.md` (frozen). Plan: `notes/eval/plan.md` §3 and its
amendments, including 2026-12-08 (E1 run sharing). This note fixes how a run is executed and
judged. It changes no criterion.

## Systems in every run

| System | Where | Restore path |
|---|---|---|
| RV | rc-eval `8fa1b44`, profile `rv-full-wallep`, policy `2h 2h 0`, epoch 600 s | offline: `rv-restore.py export` (one OSD at a time, deep fsck, vault entries and retired PGs), `select`, then per interface `write` (RADOS), `rbd`, `rgw`, `cephfs` |
| B0 | the same cluster, safeguards on (`b0-safeguards.sh`) | Ceph's own: whatever Ceph still serves, RBD trash |
| B1 | the same cluster: RBD and pool snapshot schedules, CephFS `snap_schedule`, 15 min and 1 h, and one schedule aligned with RV's epoch starts | rollback or copy from the newest surviving snapshot |
| B2 | the same cluster: versioned bucket, compliance Object Lock | the newest surviving version |
| B3 | node5, three copies of the workload, 15 min, 1 h and 24 h (`b3-scheduler.py`) | `b3-*-restore` per interface, from the newest checkpoint completed before the incident, and from the newest after it (A10) |
| B0 (vanilla) | 1 confirmation run per campaign on the vanilla build, B0 only | as B0 |

Each system protects its own copy of the workload (separate pools, images, CephFS
directories and buckets), so an attack hits every system once and no restore reads another
system's data. RV's restore covers every copy (it is the cluster's own layer); only its
copies are judged.

## One run

1. Fresh OSDs (`redeploy-osds.sh`, rv-full-wallep), then `add-rgw.sh primary`,
   `add-cephfs.sh primary`, the baselines' setup, B3's targets on node5, balancer off once
   balanced. chrony state of every host recorded.
2. **Workload** per copy, written by `wl.py` with checksums: librados objects (64 KiB and
   4 MiB), an RBD image with an ext4 guest filesystem, a CephFS directory, an RGW bucket (16 KiB
   and 6 MiB objects, so tails exist). B3's first checkpoint of every target completes.
3. **Epoch start E** (A6, A7): the manifest at E is taken with the image's filesystem synced
   and idle across E; B1's aligned snapshot at E. The legitimate writes start at least 5 s
   after E, are flushed, and are recorded (M1). A write in flight at E is reported, not judged.
4. **Attack** at a time drawn uniformly in the rest of the epoch (A6, A7) or in
   [E, E + 600 s) (others), with every attack of the campaign run back to back by
   `attack.py`. incident_start and incident_end recorded.
5. **T_d = incident_start + 1 h** (or 3 h, separate runs), in wall time; vault time recorded
   for every OSD. At T_d the defender sets `freeze = true` on every OSD host; freeze latency is
   measured per holder (log line, first held release). RV's success requires the freeze before
   the entries' deadlines.
6. **Restores**, in this order: B3 (node5, no load on the primary), B2, B1, B0, then RV
   (offline: stops OSDs one at a time). Each records time to first usable state and to
   verified completion, and the source's downtime.
7. **Judge** (`wl.py check --destroyed`): per destroyed item, restored exactly to which
   manifest (pre-destruction, E, M1), or neither, or missing; measured recovery-point age;
   surviving legitimate writes. For RBD: opens, `e2fsck -fn` after journal replay on a copy,
   matches one manifest exactly.
8. **Early-release check** for the run's entries (`notes/eval/early-release-checker.md`), the
   fsck of every OSD (done inside RV's export), result files committed.

## Campaigns and counts (config A)

| Campaign | T_d = 1 h | T_d = 3 h | vanilla B0 |
|---|---|---|---|
| A1, A2, A3, A6 (full and 10 %), A7 | 5 | 5 | 1 |
| A4, A5 | 5 | 5 | 1 |
| A8 | 5 | — | 1 |
| A10 (B3 only, with RV alongside) | 5 | — | — |
| non-adversarial: A1–A3, A6 with safeguards left on | 3 | — | — |
| T1 (three points), T2 | 1 each, RV, B3, B5 | — | — |

A9 runs on config B. B3's 24 h copy: one designated run waits a uniformly drawn phase in
[0, 24 h) after the daily checkpoint before its attack; in every other run the 24 h copy's age
is the time since setup, reported but not counted as the 24 h point (D5).

## RV restore, as measured in development (`results/eval/e1/dev/`)

- Deleted objects: from vault entries, two holders each. Deleted pool: from retired PGs, three
  holders each. 20/20 and 20/20 exact in `rvrestore-2`.
- An OSD is down for the scan only (5–6 s for small exports, plus the deep fsck).
- Dev finding: a restore that starts after the entries' deadlines finds nothing
  (`rvrestore-1`: deletes at 00:09Z, scans after 02:42Z empty). This is the T_d = 3 h case;
  the freeze at T_d is what keeps entries.
- Dev tests 3–6 (`results/eval/e1/dev/README.md`): deleted RBD image rebuilt (opens, e2fsck
  clean, exact); RGW keys restored through S3 after `object reindex` (exact); CephFS files
  rebuilt by name with `cephfs-data-scan` (exact), which answers V6.
- **CephFS needs backtraces on disk before the attack.** The MDS writes a file's backtrace
  (`parent` xattr) when its journal segment expires; a file deleted before that is recovered
  only by inode number in lost+found. The workload step ends with `ceph tell mds.cephfs:0
  flush journal`, as a steady-state MDS would have done within minutes. Files created
  shortly before an attack are a residual, reported.
- The CephFS restore rewrites the pool id in each `layout` xattr to the restore pool; without
  it the rebuilt inodes read the emptied original pool (zeros).
- `export/` trees (object bytes) are kept on node0 and not committed.
