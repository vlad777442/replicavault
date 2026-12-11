# E1 protocol (2026-12-08; committed before the first counted run)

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

## The driver (`scripts/eval/e1.py`), as of the shakedowns (2026-12-08)

- **Naming.** Run tag `c1r<run>`; every copy's targets are `<tag>-<copy>-<what>` (copies `rv`,
  `b1`, `b3q`, `b3h`, `b3d`; B2 has one RGW bucket), CephFS directories `/<tag>/<copy>/<t>`.
  RV's restore covers RV's copy only; B0 is judged on RV's copy as Ceph still serves it.
- **Targets per copy:** librados deletes (`r`), a pool's objects deleted (`s`), a deleted pool
  (`d`, A3), a RADOS overwrite pool (`o`, A7); RBD images `a1` (A1), `a2` (A2), `a6f` (A6 full),
  `a6p` (A6 10 %); CephFS `fa1` (A1), `fa2` (A2); RGW bucket `g` (A1). Pools have 8 PGs
  (`mon_max_pg_per_osd` = 250 with 30+ pools).
- **A2's snapshots:** operator snapshots `snap-op` on the A2 targets, so A2 has something to
  purge in every copy.
- **B1** has one copy: RBD snapshots aligned with RV's epochs, pool snapshots every 600 s,
  CephFS `snap_schedule` every 10 min. A target whose attack Ceph refused (A1 `rbd rm` on an
  image with snapshots) is read live, not restored from a snapshot.
- **B3 initial sync.** After enabling mirroring, the driver waits for node5's rbd-mirror to
  register as the pool's peer and takes one manual mirror snapshot per image. The enable-time
  snapshot predates the peer and is never synced; without this, the 24 h copy's first
  checkpoint would wait until midnight UTC. Until a copy's first scheduled sync, its newest
  checkpoint is this initial sync; its age is reported as measured.
- **Early-release check:** only in T_d = 3 h runs. In T_d = 1 h runs the freeze at 1 h comes
  before every 2 h deadline, so no entry reaches its deadline unfrozen.
- **Judging.** Per destroyed item: M0, M1, M0+M1 (unchanged between them: matches either),
  neither, missing. RV passes a target when every item matches the expected manifest (M1 for
  deletes and PG-level destruction, M0 for A6/A7). A run whose RV export was incomplete
  (`rv_scan_all_ok` or `rv_ow_all_ok` false) is a tool failure: logged, kept, redone; never
  counted as an RV result either way.
- **`e1.py restore-rv`** (development only): redoes RV's restore on a finished run's cluster
  state, inside the window, moving the earlier attempt's files to `rv-attemptN/`.

## Added before the first counted run (2026-12-08)

- **Early-release check (T_d = 3 h runs).** `rv-early.py stamp` just before the first
  destructive step (S0) and just after the incident (S1); `expect` from the client side for
  RV's librados targets: `r` and `s` (deletes, the destroyed objects), `o` (records, the 30
  overwritten objects), `d` (the deleted pool: one retired collection per PG on every acting
  member). The probes (`rv-early.py run --margin 300`) run in the background from the incident
  and finish before T_d (the latest post-probe is about 2 h 35 min after E); `judge` before the
  freeze. RBD, CephFS and RGW targets create the same kinds of entries (deletes, records) and
  are not in the manifest; their coverage is RV's restore result. In T_d = 1 h runs no entry
  reaches its deadline before the freeze, so there is nothing to check early.
- **Final fsck.** After every restore, a deep BlueStore fsck of every OSD, one at a time under
  noout (`final_fsck` in `run.json`), before the next run redeploys. RV's export also runs one
  per OSD at restore time.
- **Layout.** Counted runs: `results/eval/e1/c1/r<N>/`, tag `c1r<N>`, full scale. Runs 1-5:
  T_d = 1 h; runs 6-10: T_d = 3 h. Run by `scripts/eval/e1-batch.sh`, which stops at the first
  run where (T_d = 1 h) any RV target fails, or (any run) the export was incomplete, a fsck was
  not clean, or an entry was released early: those are reported to Vlad before anything else.
- **Not yet in the driver:** B3's designated 24 h run (the attack at a drawn phase after the
  daily checkpoint), the vanilla B0 confirmation run, and the later campaigns.

## Amendments before counted runs 1-10 (Vlad, 2026-12-09)

Made after the first counted set at T_d = 1 h (`results/eval/e1/c1/r1`-`r5`, now superseded)
and before any T_d = 3 h run. No pass/fail criterion changes.

1. **B1 retention: matched horizon.** B1 keeps at least RV's window of history: 2 h at the
   10-min interval, 12 snapshots (RBD aligned, pool snapshots, CephFS `snap_schedule`). Reason:
   rule 7. With 6 snapshots (1 h), B1 lost every target to its own schedule, not to the
   attacker: every pre-attack snapshot was trimmed before T_d = 1 h. Runs 1-5 are rerun with
   it, so all ten runs are uniform. The superseded runs 1-5 are reported as a sensitivity
   result: "B1 with 1 h of history loses to detection at 1 h through its own schedule".
2. **Incident phase drawn per run.** The attack starts `t_ref + 300 s + U[0, 3600 s)` after
   setup (seed and draw recorded in `run.json` `phase`). 3600 s is a multiple of RV's 600 s
   epoch and of B3's 15 min and 1 h intervals, so the attack's phase is uniform over each (not
   over B3's 24 h interval). Every legitimate write starts a fixed 180 s before the attack;
   the overwrite attacks come first, then the delete/PG attacks, as before. Reported as
   distributions across runs: each system's measured recovery point (the target's attack
   start minus the restored state's source time) and whether it kept the legitimate write.
   Reason: runs 1-5 used a fixed phase (attack 24 s after an epoch start), so they were one
   sample repeated, and the legitimate write always came after B3's last checkpoint by
   construction. This change favors B3, not RV.
   RV's expected state for an overwrite target is the state at the start of the epoch that
   holds the overwrite incident's start (E): M1 if that target's legitimate write ended before
   E, M0 if it began after E; if E falls inside the write, either, per item (reported). This
   is the pre-registered criterion ("restored to its state at the epoch start") applied to a
   phase that is no longer fixed.
3. **A target whose attack Ceph refused** (B1's a1: `rbd rm` of an image with snapshots) is
   recorded as "attack refused by Ceph", not as a B1 restore.
4. Counted runs 1-10 go to `results/eval/e1/c1/s2/` with tags `c1r<N>s2`.

## B3's designated 24 h run (2026-12-11, Vlad: "run the B3 24 h designated run next")

One run (D5), `results/eval/e1/c1/d24/r1`, tag `c1r1d24`, T_d = 1 h, every copy as in the
counted runs (`E1_SET=d24 E1_PHASE_SPAN=86400 e1-batch.sh 3600 1`). The only change is the
incident phase: the attack starts `t_ref + 300 s + U[0, 86400 s)` (`--phase-span 86400`), where
`t_ref` follows the first checkpoint of every B3 target (the setup sync, B3 24 h's daily
checkpoint). So the attack's phase is uniform over B3's 24 h interval. For RGW, RADOS and
CephFS the next 24 h checkpoint comes 24 h after the setup sync (`b3-scheduler.py`); RBD's
`rbd mirror snapshot schedule 1d` fires at 00:00 UTC, so an RBD target may hold a midnight
checkpoint newer than the setup sync. Either way the measured recovery point (the attack
start minus the restored checkpoint's source time) is what is reported. Only the b3d row of
this run is the 24 h point; the other rows are one extra run at a 24 h-wide phase, reported
separately, not added to the counted runs. RV's pass/fail criterion applies (T_d = 1 h), and
the batch stops on an RV failure as before.

## The vanilla B0 confirmation run (2026-12-11)

One run for campaign 1 (`results/eval/e1/c1/v/r1`, tag `c1r1v`, T_d = 1 h, phase drawn over 1 h
as in the counted runs): `E1_SET=v E1_VANILLA_B0=1 e1-batch.sh 3600 1` (`e1.py --vanilla-b0`).
- The run's redeploy switches the primary to the vanilla build (v19.2.3, c92aebb) and profile
  `vanilla`: `redeploy-osds.sh --build vanilla --profile vanilla` purges and wipes the old OSDs
  first, then switches `/opt/ceph` on every primary node, restarts the MONs one at a time, and
  starts the MGRs and the new OSDs on it. No OSD store is ever opened by a build other than the
  one that created it (RC_REPORT §8 rules 3-4). The rc patches change no MON or MGR code. Every
  later run's redeploy returns to rc-eval and `rv-full-wallep` the same way, and checks it.
- Copy `rv` only. Its targets carry B0's safeguards, as in every run; B0's result is what Ceph
  still serves after the attack. B2's bucket and its RADOS bypass run as usual, an extra
  build-independence check. No B1, B3, freeze or RV restore. RV's criterion does not apply.
- The final deep fsck runs as in every run.
- Expected: B0 loses every target, as on rc-eval; B2 loses its bucket.
