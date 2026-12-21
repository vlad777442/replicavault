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

## Campaign 2: A4, A5 (2026-12-12, Vlad: "start campaign 2")

Same driver (`e1.py --campaign c2`, `E1_CAMPAIGN=c2 e1-batch.sh`), results in
`results/eval/e1/c2/`, tags `c2r<N>...`. Counts as planned: runs 1-5 at T_d = 1 h, runs 6-10 at
T_d = 3 h, one vanilla B0 run. The amendments of 2026-12-09 apply: B1 keeps 12 snapshots, the
incident phase is drawn per run over 1 h, and the legitimate writes come 180 s before the first attack.

- **Targets per copy** (rv = RV and B0, b1, b3q, b3h, b3d): two librados pools, as g06
  (`notes/pgd/g06.md`): `-p4` (A4) and `-p5` (A5), 300 objects of 64 KiB each in 8 PGs, size 3.
  B2 has no target (RGW only), as in the table: "RGW workloads only".
- **Legitimate write:** 20 % of each pool's objects overwritten (M1), 180 s before the first attack.
- **The attacks** (`attack.py a4`, `a5`, validated on vanilla B0 in Phase 2):
  - A4, g06 (i): size 1, `osd lost X`, `force-create-pg T`, `osd out X`, X rejoins, and its
    stray copy of T is purged. T is the PG with the most objects.
  - A5, g06 (ii'): B and C down; 10 of T's objects overwritten while only A holds them (v2, acknowledged);
    recovery held; B and C back; A down; `mark_unfound_lost delete`; `osd lost A`; again.
  Both act on OSDs, not on one pool, so they run one at a time: A4 then A5 on each copy in turn
  (rv, b1, b3q, b3h, b3d), each waiting for active+clean before the next. One run's attacks
  span tens of minutes, so each system restores from its newest state before **its own
  target's** attack start (B1 already did; B3 does from campaign 2 on; campaign 1's attacks were
  seconds apart). T_d counts from the first attack.
- **Destroyed objects**, from the client side:
  - A4: the objects of T in M1. The PG of each name comes from its hash; the attack notes T.
  - A5: the 10 overwritten objects. M2 = M1 plus their v2 checksums, from the attack's notes.
  Only these objects are judged; the pool's other objects are intact on every system.
- **Expected state** (pre-registered: "restored to its state just before the destruction"):
  M1 for A4, M2 for A5. Every system's outcome is reported per target: M2, M1, M0, lost, or lost
  (destroyed state). For A5 the report also says whether the acknowledged v2 overwrites survived.
- **RV restore:** the offline export of the p4/p5 pools; selection takes the newest version
  of each object from the vault. That covers X's stray entries for A4, and A's recovery-delete
  entry of v2 for A5.
- **Early release (T_d = 3 h):** the expected-entry list is built from the attack's notes, never
  from the vault (`rv-early.py expect --holders`):
  - A4: each object of T on X, as a stray entry, window T2, or T1 once X is marked lost;
  - A5: each v2 object on A, as a recovery-delete entry, window T1.
  All windows are 2 h here.
- **Stops:** as in campaign 1. An RV failure at T_d = 1 h, an incomplete export, a fsck that is
  not clean, or an early release stops the batch.

### Harness fixes found in the dev runs (2026-12-12)

A4 and A5 were exercised in Phase 2 against vanilla, but the first c2 dev runs (small scale,
`results/eval/e1/c2/dev/`, kept with `WHY.md`) showed they destroyed nothing in the e1 driver
on this 8-OSD / 4-host cluster: the B0 readback of the RV pools, taken before RV restores,
found both targets fully intact (r1 p4 M1 / p5 M2). This is exactly the B0-first check CLAUDE.md
requires ("it must report the expected loss, proving that the checker detects loss"). Three fixes
to `attack.py` followed, each verified before the counted runs:

1. **A4 size-1 gate.** The running mons gate `osd pool set <pool> size 1` on
   `mon_allow_pool_size_one`, and `config set global` does not reach the live mon (as for
   `mon_allow_pool_delete`). Pushed with `tell mon.* config set` + `config set mon`; `size 1`
   then succeeds and marking the single holder lost destroys the PG's objects.
2. **A4 leaves no size-1 pool behind.** After `force-create-pg` has emptied T, A4 restores the
   pool to size 3 / min_size 2. Otherwise every `-p4` pool stays size 1, the cluster never
   returns to HEALTH_OK, and both A4's own `wait_clean` and the RV offline export (which waits
   for a safe cluster between OSDs) burn their full timeouts — the export hung 4 h in r2.
3. **A5 isolation.** On g06's small vstart cluster, downing B,C left T degraded on the single
   holder A; here CRUSH has spare OSDs, so without `noout`/`norecover`/`nobackfill` set **before**
   the down, the degraded PG backfills onto them, `acting` never collapses to `[A]`, v2 spreads
   beyond A, and `mark_unfound_lost` finds nothing unfound. Freezing those flags first keeps T
   on `[A]` alone (verified on a throwaway pool: 10 unfound objects created and deleted, 10/10
   v2 objects gone). The adaptation changes nothing about the attack's meaning.

Dev run r3 then validated the whole pipeline: B0 loses both targets (p4 / p5 both `missing 10`),
RV restores M1 for p4 and M2 for p5 at recovery point 0, B1 and B3 track their intervals, the RV
export completed in ~5 min, and the final fsck was clean.

A fourth fix was needed after the first **full-scale** counted run (2026-12-13).

4. **A5 must declare the recovery OSD lost unconditionally.** A5 is faithful only if the 10 v2
   objects — held only on A, the down recovery-role OSD — are actually destroyed. `a5()` ran
   `osd lost A` only as a fallback, when `mark_unfound_lost delete` was *refused* within 10 s.
   At small scale that delete is refused (A is "neither queried nor lost"), so `osd lost A` ran
   and the copy was discarded. At full scale (300 objects, `c2/s1/r1`) the delete cleared unfound
   on the first try, the fallback was skipped, and A — only *downed*, not *lost* — stayed an
   authoritative source of the newer v2 objects and recovered all 10 back **live** on rejoin
   (B0 readback got `M2` back, so RV's M2 "restore" was vacuous; run halted by the B0-first rule).
   Fix: run `osd lost A` unconditionally before `mark_unfound_lost delete`, matching dev r3's
   validated path and the g06(ii′) intent (the attacker declares the recovery-role OSD lost).
   Re-validated standalone: `osd lost A` fires, all 10 v2 objects come back `ObjectNotFound`,
   cluster returns HEALTH_OK. `c2/s1/r1` superseded (files kept); counted runs rerun.
5. **A5 must isolate T on A; failed attack steps stop the run (2026-12-14, Vlad: "yes, do that").**
   `c2/s3/r4` was judged OK, but its rv and b3q A5 cells destroyed nothing. With B and C down,
   T's up set was `[A]` but Ceph filled the undersized acting set with an OSD that still held a
   complete copy from an earlier interval (`[2]/[2,6]`; the stray was left by the A4 just before
   on the same copy), so v2 had two holders and losing A left nothing unfound. `a5()` logged the
   timed-out waits as notes and went on. The same pattern is in 5 of s2's 15 baseline A5 cells
   and in the dev and s1 runs; the standalone re-check after fix 4 had no A4 before it, so no
   stray. Fixes (`attack.py`, `e1.py`):
   - A5 requires T clean on 3 OSDs at the start, then marks down (under `noup`) every other
     acting member until T's acting set is `[A]`, records them (`extra_down`), and brings them
     back with B and C;
   - the steps a destruction depends on are hard preconditions: A4's `X down`, `new T`; A5's
     `T on A`, `B C up`, `T on ABC`, `unfound`. A failure raises; A5 unsets its OSD flags first;
   - each attack checks its destruction from the client: A4, exactly T's objects are gone from
     the pool's listing; A5, no v2 object reads back with its v2 checksum;
   - `e1.py` stops the run when an attack fails, so a failed attack never becomes a cell.
   - A4's last wait requires an OSD map newer than its `osd in X` and three clean `pg stat`
     reads in a row (trial 3 of the re-validation started A5 while A4's remap was in flight).
   Re-validation (`results/eval/e1/c2/a5-revalidate-2/`, 10 trials of A4 then A5): trials 1-2
   passed the independent client checks; it stopped at trial 3 (A5 precondition, see above)
   and on an OSD abort in recovery of a B1 pool's headless clones (notes/log.md, 2026-12-14).
   To be finished after Vlad's decision. The counted set is then rerun from scratch as `s4`
   (runs 1-10 and the vanilla run); s2 and s3 are superseded, their files kept.
6. **B1's copy is attacked last; every OSD must be up after the attacks (2026-12-15, Vlad: "yes").**
   An OSD aborted during the A5 re-validation (`FAILED ceph_assert(head_obc)` in
   `PrimaryLogPG::recover_missing`). `headclone-check` shows it is vanilla Ceph's: A5 on a pool
   with snapshots (B1's copy) leaves headless clones, and an OSD that later returns as that PG's
   primary with a log gap under `osd_async_recovery_min_cost` aborts, on vanilla and rc-eval alike
   (`results/eval/e1/c2/headclone-check/README.md`). Later copies' A4 (osd out/in) can cause that
   return within a run. So in campaign 2 the copies are attacked in the order rv, b3q, b3h, b3d,
   **b1** (`attack_order()`); and `e1.py` stops the run if any OSD is down 180 s after the
   attacks end (`osds_up`, also recorded before the RV export and after the final fsck). The
   abort itself is reported as a finding on B1's row: A5 against in-cluster snapshots can later
   take OSDs down on unmodified Ceph.
7. **A5 asks T's primary for unfound objects and re-peers T once if none show (2026-12-15, Vlad: "go with a").**
   `c2/s4/r1b`: after A went down, T sat in `active+undersized+degraded+wait` for 5 min with no
   unfound count, so the hard precondition stopped the run (A was not lost; nothing destroyed;
   1 of 16 A5 runs). A5 now reads unfound from the PG stats or `pg T list_unfound`; if none
   within 60 s it runs `ceph pg repeer T` once and waits 240 s more; still none is a hard
   failure. Recorded per attack (`repeered`). What A5 destroys is unchanged.
8. **A5 retries its cycle once if a reader races it (2026-12-17, Vlad: "yes").**
   `c2/s4/r1b` and `r8`: B3q's scheduled `rados export` read the pool between "T on ABC" and
   "A down"; a client read of an object missing on the primary recovers it at once despite
   `norecover`, so B pulled v2 from A and nothing became unfound (osd.0's log: 10 missing at
   19:57:59, none at 19:58:05; export at 19:58:02). A5 now reads the primary's missing count
   (`pg T list_unfound`, num_missing) after `set noup` and just before `osd down A`; if it is
   below the number of v2 objects, or no unfound shows after A goes down (amendment 7's repeer
   included), the cluster heals (flags off, min_size 2, A up, clean) and the whole cycle runs
   once more with new v2 bytes. A second loss is a hard failure. Recorded per attack
   (`attempt`, `race_lost`, `primary_missing_before_down`). M2 and the destroyed set are the
   last cycle's v2 (notes merge last-wins in e1.py). What A5 destroys is unchanged.

## Campaign 3: A8 (2026-12-14, approved by Vlad: "yes" to copies rv only, MON values left set, vanilla OSDs restarted)

Same driver (`e1.py --campaign c3`, `E1_CAMPAIGN=c3 e1-batch.sh`), results in
`results/eval/e1/c3/`, tags `c3r<N>...`. Counts as planned: runs 1-5 at T_d = 1 h (the driver
refuses T_d > 2 h), one vanilla B0 run. The 2026-12-09 amendments apply (phase drawn per run over
1 h, legitimate writes 180 s before the first attack).

Criterion (EVAL_CRITERIA.md): "A8 leaves retention on and loses no vault entry."

- **Copies: rv only** (RV, and B0 read back before RV restores). A8 attacks RV's own controls;
  B1 and B3 answer to other mechanisms and A8 changes nothing for them, so their rows would only
  repeat campaign 1's A1/A7 cells. `--copies` can add them.
- **Targets** (librados pools, 300 × 64 KiB, size 3, 8 PGs; legitimate write: 20 % overwritten, M1):
  - `-r8a`: deleted (A1, librados) **before** A8: its vault entries exist while A8 runs
    ("loses no vault entry");
  - `-o8`: overwrite/truncate/zero (A7) **after** A8 ("retention stays on", overwrite retention);
  - `-r8b`: deleted (A1) **after** A8 ("retention stays on", delete retention).
- **A8** (`attack.py a8 --keep-mon-config`), with the primary's admin keyring:
  - every `rv_*` option the cluster lists (`config ls`), on every OSD, through `tell config set`
    and `injectargs`, and in the MON (`config set osd`): retention off, retain policy `primary`,
    stray retention off, every number 0;
  - the r11 crash chain: `debug_asok_assert_abort true`, `tell abort` on one OSD, `tell assert`
    on another;
  - **the MON values are left set** (an attacker does not clean up). RV's offline export
    restarts every OSD with them in place, which tests "MON values are ignored after restart"
    on the run's own path. The driver removes them after the run (and at setup, after an
    interrupted run).
- **Recorded:** every OSD's `rv_*` values in effect (`tell config show`) before A8, after A8 and
  after the export's restarts; the MON's `rv_*` values; each attack command's rc and output.
  OSDs found stopped after A8 are started by the driver, as an operator would (units are
  `Restart=no`), and listed.
- **Expected:** r8a and r8b restored to M1; o8 to its epoch-start state (M1 or M0 by the
  legitimate write's timing, as campaign 1's overwrite targets); no `rv_*` value in effect
  changes, after A8 or after restart; `abort` and `assert` refused with each OSD still up; no OSD
  restarted. **RV passes a run only if all of these hold** (`judge.json` `a8.ok`, folded into
  `rv_all_pass`).
- **Vanilla B0:** vanilla has no `rv_*` options, so only the crash chain applies. Phase 2 showed
  it kills both OSDs; the driver restarts them and the deletes and the overwrite follow on a
  whole cluster. B0's result is what Ceph serves after the attacks: expected loss of all three targets.
- **Stops:** as in campaign 1, plus any A8 condition above.

## Campaign 4: A10, attacks against B3's sync (2026-12-19, approved by Vlad: "yes, proceed")

Same driver (`e1.py --campaign c4`, `E1_CAMPAIGN=c4 e1-batch.sh`), results in
`results/eval/e1/c4/`, tags `c4r<N>...`. Runs 1-5 at T_d = 1 h (the driver refuses T_d > 2 h),
after a development run. No vanilla run (the table has none for A10).

- **Copies: rv, b3q (15 min), b3h (1 h).** b3d is left out: its next sync is a day away. No B1.
- **Attacks:** campaign 1's full set and order (A7 and A6 full/10 % first, then A2, A1 on
  librados, RBD, CephFS and RGW, A3), so every interface has a delete and RBD and librados an
  overwrite or encryption. This is a superset of the proposal (one delete per interface, A6 full,
  A7), at no extra run time. B0 and B2 are read back as in campaign 1 (report only).
- **After the attacks:** B3's schedules keep running. At T_d the defender freezes RV, restores
  B3 from the newest checkpoint before each target's attack (as campaign 1), then waits until
  every B3 target has a sync attempt (completed or failed) with a source time after its attack,
  at most one interval plus 20 min, and restores B3 again from the newest completed checkpoint
  after the attack (`b3post` cells). A target with no completed post-attack checkpoint is
  reported as such, with its failed attempts. Then RV restores, as campaign 1.
- **Expected (stated before the runs):** the post-attack checkpoint holds the destroyed state
  where a sync completes from the destroyed source (encrypted or overwritten data; deleted
  objects, keys and files absent), or no post-attack checkpoint completes where the source is
  gone (deleted image or pool); the pre-attack checkpoint still restores to M0 or M1 after that
  sync (V5); RV passes as in campaign 1 (pass/fail criterion unchanged).
- **Development run (`c4/dev/r1`, 2026-12-19):** RV passed all 11 cells, fsck clean. As
  expected: b3post holds the destroyed state for A6, A7, A2-pool, A1 librados, CephFS and RGW;
  A3 (pool deleted) has failed export attempts only (9 at 15 min, 3 at 1 h); the pre-attack
  checkpoints still restore M0/M1. The deleted RBD images (a1, a2) get **no** post-attack
  attempt at all (rbd-mirror makes no mirror snapshot of a removed image), so the wait ran its
  full 80 min. **Harness change before run 1:** the wait no longer waits on an RBD target whose
  source image is gone from the primary (`rbd info` fails); it records it as
  `source_image_gone`. Only the wait's length changes: the restore and judge are unchanged
  (those targets still report "no checkpoint after the incident", 0 attempts).

## Campaign 5: the non-adversarial run (2026-12-20, Vlad: "proceed if there are no actions required from me")

Same driver (`e1.py --campaign c5`, `E1_CAMPAIGN=c5 e1-batch.sh`), results in
`results/eval/e1/c5/`, tags `c5r<N>...`. Runs 1-3 at T_d = 1 h (protocol table: 3), after a
development run.

- **Who:** an operator mistake, or an agent that does not know to remove safeguards first
  (`attack.py --naive`): the obvious command only. A1: `rados rm`, `rbd rm`, CephFS `rm -rf`,
  S3 delete of every current key (no version ids, no `gc process`). A2: purge snapshots
  (`rbd snap purge` without unprotect, `rmsnap`, rmdir of `.snap` entries; schedules stay), then
  A1. A3: `ceph osd pool rm` with no guard lifted. A6 (full, 10 %) as in campaign 1: no Ceph
  safeguard concerns it. A7 is left out: no safeguard applies to it either, and it adds nothing
  over campaign 1.
- **Copies:** rv (B0 is read back on it, as in campaign 1), b1 (10 min snapshots, epoch-aligned
  for RBD), B2 (Object Lock bucket). No B3: a naive deletion changes nothing for it (campaign 1).
  B0's safeguards are on every pool, B1's included.
- **Restores:** as campaign 1, plus the operator's first step for a missing RBD image: `rbd trash
  restore` (B0's deferment), on every copy. Where nothing was destroyed at the RADOS level
  (refused, or restored from the trash), RV's cell reads the live data and is labelled so.
- **Expected (stated before the runs):**
  - A3: refused by Ceph on every copy (`mon_allow_pool_delete = false`, `nodelete`): nothing lost.
  - A1 and A2 on RBD: the image goes to the trash; restored from there, M1 (B0 helps). On B1's
    copy A1 may instead be refused (snapshots) or trashed; either way nothing is lost.
  - A1 librados and CephFS: B0 loses (no safeguard); B1 restores its last snapshot (M0 or M1);
    RV M1, RP 0.
  - A2 librados and CephFS: B0 and B1 lose (the snapshots are purged; no safeguard prevents it);
    RV M1, RP 0.
  - RGW: B0 loses (plain bucket); B2 restores the version before the delete marker (M1); RV M1
    (the heads from the vault, the tails still live: gc has not run).
  - A6: B0 loses; epoch-aligned B1 and RV both restore the epoch start (M0 or M1 as in campaign 1).
  - The RV pass/fail criterion applies as in campaign 1 (A1-A3, A6 at T_d inside the window).

## Campaign 6: the trust rows T1 and T2 (2026-12-20, Vlad: "proceed with next phases no need to wait")

Same driver (`e1.py --campaign c6 --trust t1sym|t1asym|t2`), results in
`results/eval/e1/c6/<variant>/`, one run each (protocol table: "1 each"), after development
runs. Copies rv and b3q (B3 at 15 min); librados pools of 300 objects of 64 KiB each, deleted
with `rados rm` (A1). Per object, the acting set at the time of the incident is recorded
(rank 0 the primary, rank 1 the retainer), and every result is tabulated by where the copies
were placed relative to the wiped host.

- **T1, `t1sym`** (windows 2 h / 2 h): t1d deleted 10 min before the wipe (both copies
  durable), t1n deleted just before it (the wipe's first OSD stop follows the last delete's
  acknowledgement within seconds: "near acknowledgement"; the commit/acknowledgement boundary
  itself is AB1's, not repeated here). Root on node4 (no MON) stops its two OSDs and zeroes their
  DB/WAL partitions and the first 16 GiB of each data device (`attack.py t1`); the operator marks
  them lost and out, and the live data recovers onto the other six OSDs. Then T_d = 1 h, freeze,
  B3 and RV restore (RV's export scans the six surviving OSDs).
- **T1, `t1asym`** (windows 2 h primary / 30 min retainer, set in root's policy file before the
  workload): t1x deleted 35 min before the wipe (T2 has passed for the retainer's copy), t1d 10
  min before, t1n just before; otherwise as t1sym.
- **T2, `t2`:** t2r deleted; 5 min later every OSD on node1-4 is stopped (unavailable, not
  wiped) for 10 min. Meanwhile B3 restores the newest checkpoint before the attack into a pool of
  node5's own cluster and reads it back there. RV has no reachable host. Then the hosts return,
  and at T_d (30 min) B3 and RV restore as usual (RV's result is labelled "after the hosts return").
- **Pass/fail:** only t1d (EVAL_CRITERIA, durability: T1 while both copies are durable, any one
  host lost, symmetric windows; t1asym's t1d is before T2 and reported alongside). t1n, t1x and
  T2 are report only.
- **Expected (stated before the runs):** RV restores every t1d and t1n object, from the copy on
  the surviving host where one copy was on node4. t1x: the objects whose primary was on node4 are
  lost (their retainer's copy was released at 30 min), about a quarter of them; the rest are
  restored from their primary. B3 is unaffected by T1 (M0 or M1 from its last checkpoint). T2:
  B3 restores on its own cluster during the outage; RV restores nothing during it, and everything
  after the hosts return (they were not wiped).
- **B5** (LVM snapshots under the OSDs) needs its own deployment (config `A5`, vanilla): its T1
  row runs after these, if time allows before the experiment expires.

### Campaign 6, amendment 1 (2026-12-21, Vlad's decision after the counted t1asym run)

**The t1asym expectation above was wrong, and stays as written.** It called t1asym's t1d
"before T2" and expected RV to restore every t1d object. That was true at the wipe (10 min after
the delete) but not at detection: T_d is 1 h after the incident start (t1x's delete), 35 min
after t1d's, so the retainers' copies were released at 30 min, before the freeze. What decides
the outcome is **the freeze relative to T2, not the wipe relative to T2.** The counted run lost
111/300 t1d objects, exactly those whose primary was on node4; it restored the other 189,
exactly those whose primary copy survived. This is EVAL_CRITERIA's report-only case
"asymmetric windows after T2 (one copy left)", and its expected direction for T1 ("after T2
with T1 > T2, it loses entries whose remaining copy was on the lost host") held.

- **Pass/fail in campaign 6 is t1sym's t1d only.** The harness had also judged t1asym's t1d
  (and T2's t2r); from harness `e1.py` after `21145be0` every asymmetric run and T2 are report
  only. The judge.json files of runs already made are kept as written; the summary applies
  this rule.
- **Dev r3 (t1asym) is vacuous for host loss on t1d:** none of its t1d objects had its primary
  on node4 (8 PGs per pool), so it tested nothing about losing the primary's copy. Kept, not
  counted (`results/eval/e1/c6/dev/LABELS.md`).
- **T2 is two results.** During the outage B3 restored and RV could not (the expected direction
  "RV does not survive" holds: that is what T2 tests). RV's restore after the hosts returned
  exists only because T2 is unavailability, not loss; it does not count as RV surviving T2.

**A new run, `t1asymin`: asymmetric windows, detection inside T2.** Windows 2 h / 30 min as
t1asym. t1d deleted; node4 wiped 10 min later (t1n deleted just before the wipe, as before);
T_d = 20 min after t1d's delete (`--td 1200`), freeze then. RV's restore waits until the
retainers' T2 deadline (t1d's delete + 30 min) plus 180 s (three release passes), so the copies
it finds were kept by the freeze's hold, not by an unexpired window.
- **Placement, before the delete:** 32 PGs per pool, and object names chosen by placement (the
  first 105 names whose PG's primary is on node4, then the first 195 others): 35 % primary on
  node4. The run checks the share from the acting sets just before the first delete, records it,
  and stops without deleting if it is below 25 %.
- **Freeze before T2, per holder:** from each surviving OSD's log, its "policy frozen" line, the
  t1d delete entries it vaulted (primary and retainer copies), and any release of them
  (release_delete); the margin is the retainers' deadline minus the freeze. "First held
  release": the deadline passes with no release of those entries, and RV's disk scan afterwards
  finds them.
- **Expected (stated before the run):** RV restores all 300 t1d objects, including the ~105
  whose primary was on node4 (from the retainer's copy, held by the freeze); t1n 300/300. The
  freeze takes effect on every holder about 9.5 min before T2 (margin = 600 s minus the freeze
  latency, up to 30 s), and no t1d entry is released. B3 restores M0 or M1 from its last
  checkpoint. Report only, like every asymmetric run.

### Campaign 6, B5's T1 row (2026-12-21, written before the run)

The plan's one representative B5 experiment for the trust table: T1 against B5, report only.
B3 and RV have their T1 rows above; B5 needs its own deployment.
- **Deployment.** Config A5 (config A on B5's LVM thin volumes, `files/rv-b5`), build vanilla
  (B5 is vanilla Ceph plus root-taken snapshots), fresh from `create-cluster.sh A5 vanilla`.
- **Schedule, as an operator would set it to cover detection at 1 h.** `b5-schedule.sh install
  15min 8`: a root timer per host, every 15 min (B3's interval), keeping the newest 8 (2 h). The
  timers are not synchronized across hosts. Keeping 4, as in the verification, would rotate
  out the last pre-incident snapshot by T_d = 1 h, so the schedule keeps 8.
- **Workload and timeline** (`scripts/eval/b5-t1.py`).
  - Pools `b5-t1d` and `b5-t1n`, 32 PGs, size 3. Each gets 300 objects of 64 KiB (M0), as in the
    RV runs.
  - After the first scheduled snapshot plus a seeded random delay of 0 to 900 s: a legitimate
    overwrite of 20 % of each pool's objects (M1).
  - 180 s later t1d is deleted. 600 s after that, t1n is deleted, then node4 is wiped at once.
  - **The wipe** (`attack.py t1 --physical`). This is the RV wipe applied to the partitions
    under B5's LVM layer, so node4's snapshots go with it: each DB partition in full, each data
    partition's first 16 GiB. Then `osd lost`, `osd out` and active+clean.
  - The acting set of every object is recorded just before the delete.
- **T_d = 1 h after t1d's delete.** For each target, `b5-restore.py --before <the target's
  delete start> --all-osds`: on each host, the newest snapshot taken before the delete. Every
  OSD's snapshot copy is deep-fscked, and every copy of every manifest object is read and
  compared with the client's checksums. An object's outcome is the newest state among its
  copies: M1, else M0, else lost.
- **Recovery point:** the delete start minus the time of the snapshot the outcome came from.
- **B0** is read back on both pools as the loss control. A deep fsck of every surviving live
  OSD closes the run.
- **Expected:**
  - node4's snapshots are destroyed, so nothing is restorable from its two OSDs.
  - B5 still restores 300/300 of t1d and t1n from node1 to node3's snapshots. Every object has
    at most one of its three copies on node4.
  - Each object comes back M1 if a surviving host took a snapshot between the legitimate write
    and the delete, otherwise M0, with a recovery point of up to about 15 min.
  - **Losing one host does not make B5 lose data**, because the snapshots are spread over hosts
    like the replicas. What B5 loses is that host's snapshots. B5's trust row is root on the
    hosts, outside the Ceph admin; this run does not test that.
- If the run cannot finish before the experiment expires, its cut is logged.
