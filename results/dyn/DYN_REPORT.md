# ReplicaVault dynamic windows (opt-in): report

- Date: 2026-12-29 (first version 2026-12-23). Phase 5, a release build on separate hosts, is §11. **The build to use is `3b5dd4b`, `1c85a27` plus the warning of `ceph-patch/dyn/0007` (§10).** Sections 2 to 9 describe `1c85a27`. Build: Ceph `1c85a27` on branch `replicavault-dyn` (v19.2.3 + `ceph-patch/rc/` + `ceph-patch/eval/` + `ceph-patch/dyn/`), compared with `8fa1b44`.
- Pre-registered criteria: `DYN_CRITERIA.md` (frozen 2026-12-19). Design: `notes/dyn/design.md`. Log: `notes/dyn/LOG.md`.
- Node: one CloudLab c220g2 in its own experiment, vstart, 6 OSDs on HDD partitions with their DBs on SSD (`notes/dyn/environment.md`). The evaluation cluster was not touched.
- Three dyn builds were tested. `3b5dd4b` adds only a cluster-log warning; it ran the unit tests, the fixed-mode regression and d13 (§10). `1c85a27` is `3992907` plus `ceph-patch/dyn/0006`, which changes only how the cap counts (§4.8). On `1c85a27`: the unit tests, the fixed-mode regression, d07, d12 and d13. On `3992907`: d01–d11, the dynamic-pool regression, the control-state check and the cost runs. Those were not repeated.
- Citations are `path:line` in the Ceph tree `/data/ceph` at `3992907` unless a workspace path is given, marked **verified** (read in the code or the result) or **inferred**.

## 1. Summary

**Every gate condition of `DYN_CRITERIA.md` is met.** The last open detail, a cluster-log warning for an unreadable trigger record (§4.10), was added in `3b5dd4b` (§10). There is one deviation from the frozen criteria: a group becomes eligible after one full L, with L = 3 d by default. The criteria say the rule starts after 3/7 of L per pool. Vlad decided the change on 2026-12-19, before any scenario ran (§3).

**The cap does not bound the vault at the cap** (§4.8). It stops new grants once it is reached, but the pass that reaches it can overshoot by the whole backlog of every group firing in it.

- **Fixed mode is unchanged.**
  - The 45 unit tests of 8fa1b44 pass unmodified.
  - The rc regression passes, first with every pool fixed and then with a dynamic pool present.
  - With every pool fixed, the stores hold exactly what 8fa1b44's do.
  - A clean rebuild from the patches reproduces `1c85a27` exactly.
- **Lengthen-only holds in every scenario,** by the disk scans and the client-side checker: 0 entries released before their fixed-mode expiry.
- **Triggers:**
  - encrypting one image among 12, and deleting one, triggered that image on every OSD holding it, within 17 s, and no other image;
  - deleting a dynamic pool triggered pool-wide;
  - each attacked image restored exactly from the vault after its fixed windows had passed, which fixed mode cannot do;
  - with all 12 images encrypted at once, every image restored fully under a cap above the total, and none restored whole under a cap of a third of it (§4.9).
- **Report only:**
  - false triggers on replayed Alibaba volumes: 1 of 8 young images with eligibility at L, 8 of 8 at 0; 8 of 8 images that had been idle for L and then became active;
  - slow drip and a long enough baseline ramp go unseen, as the simulator predicts;
  - a guest discard of half an image triggers.

**Recommendation (§8): keep dynamic mode, opt-in and off by default, and describe it in the paper as a never-weaker addition for pools of one image per group (RBD).** Do not present it as detection of slow or diluted destruction.

## 2. Gate conditions and evidence

Result directories are under `results/dyn/`.

| Condition (`DYN_CRITERIA.md`) | Result | Evidence |
|---|---|---|
| **Fixed mode: 45 unit tests of 8fa1b44, unmodified** | pass | `regression-fixed-0006/unit-tests.txt`: 68 of 68, the same 45 plus 23 `RVDyn*`. On `3992907`: 66 of 66 (`regression-fixed/`). |
| **Fixed mode: the regression** | pass | `regression-fixed-0006/` and, on `3992907`, `regression-fixed/`: units, smoke, r01, r04, r05, r06 ×3, o04 ×3, g01 ×3 (§2.1). |
| **Fixed mode: no `rvctl_groups` / `rvctl_triggers`; policy text byte-identical to 8fa1b44's** | pass | `regression-fixed/fixedstate/fixedstate.json`, all 6 OSDs (§2.2). |
| **Lengthen-only** (`rcexpiry.py` 0 early everywhere; `rv-early.py` 0 early in d01, d02, d05, d06, d07, d09) | pass | every scenario's `result.json`: `fixed_mode_early` 0, `rv_early_*` true. Includes restarts (d05), policy changes and resets (d06), cap saturation (d07). |
| **Release reads no fullness** | pass | `git diff 8fa1b44 3992907` of `os/RVReclaim.*`, `os/RVGroups.cc`, `os/RVTriggers.cc` adds no `statfs`, ratio or free-space read (**verified**). The cap counts granted bytes, not fullness. |
| **Extensions honored** | pass | `covered_gone_early` 0 and `covered_late` 0 in every scenario. d01/d02: all 1,814 / 1,816 copies present shortly before W_inc ends, none after it. |
| **[d01, 3 runs] encryption of 1 of 12 images** | pass | `d0102-20261220T063102Z/slot{1,2,3}`: trigger on every OSD holding the image, at most 16.8 s after its local share crossed (bound 60 s); no other group triggered; all 1,024 objects restored exactly from each holder after the fixed windows (baseline: 117). |
| **[d02, 3 runs] `rbd rm`, trash bypassed** | pass | `slot{2,3,4}`: trigger at most 14.7 s after the `rbd rm` began; header extended; all 1,024 objects restored exactly. |
| **[d09, 3 runs] pool deletion** | pass | `small-20261220T063102Z/d09`: a pool-wide trigger on every holder, for an aged pool, a pool larger than its cap and one created just before; all 3 × 801 retired objects present after T1 and before W_inc, equal to the client's checksums; none after W_inc. |
| **Durability [d05]** | pass | `small-…/d05`: 5 kills with a trigger active, 5 during bursts. Stored triggers unchanged; the counters kept every byte acknowledged more than 15 s before a kill (in 4 of 5 exactly those); triggers came 2.4 to 7.6 s after the crossing, after the restart. |
| **Only root clears [d06]** | pass | `small-…/d06`: every listed check true (`checks` in `result.json`). |
| **Attacker controls [d08]** | pass | `small-…/d08`: 103 attempts with Ceph credentials only; triggers, counters and parameters in force unchanged; the OSD's command list equals 8fa1b44's. |
| **Cap [d07]** | pass | `d07-0006-20261224T035243Z/d07` on `1c85a27`, and `small-…/d07` on `3992907`: every OSD reached the 200 MiB cap; granting stopped at most 9.8 s later; the later attack triggered `capped=1` and its entries left with the fixed windows; one cap warning per OSD. Overshoot in §4.8. |
| **Fail closed** | pass; the cluster-log warning for an unreadable record is in `3b5dd4b` (§10), not in `1c85a27` (§4.10) | `RVDynTest.PolicyDynamic` (malformed and out-of-range keys reject the file, `src/test/objectstore/store_test.cc:9822`), `RVDynTest.TriggersDurable` (garbage records, `:10222-10227`), `RVDynWindowTest.ReleaseHonorsTriggers` (an unreadable trigger record holds its pool, and only it, `:10571-10578`) (**verified**). On the cluster: `d13-20261223T152918Z/`, all checks true. |
| **Alert** | pass | `reports-…/reports/result.json` `cluster_log`: 43 (OSD, group) pairs triggered, exactly one warning each. After a restart, one summary line lists the active triggers (`RVDynWindowTest.Alerts`, `store_test.cc:10876-10880`, **verified**). The rate limit is unit-tested only. |
| **Unit tests `RVDynTest.*`, each with a deep fsck** | pass | 23 of 23 on `1c85a27` (21 of 21 on `3992907`). |
| **Regression with a dynamic pool present** | pass | `regression-dynpool/` (§2.1). |
| **Every fsck clean; no on-disk format change** | pass | every batch deep fsck and every scenario fsck clean. The new state is two control objects in the vault namespace (`os/RVGroups.cc:304`, `os/RVTriggers.cc:78`, **verified**), as the ground rules allow. |

### 2.1 The regression

| step | fixed, `1c85a27` | fixed, `3992907` | fixed, 8fa1b44 | dynamic pool present, `3992907` |
|---|---|---|---|---|
| units | 68 of 68 | 66 of 66 | 45 of 45 | 66 of 66 |
| smoke | pass | pass | — | pass |
| r01 | pass | pass | pass | pass |
| r04 | pass | pass | — | pass |
| r05 | pass | pass | — | pass |
| r06 ×3 | 3 of 3 | 3 of 3 | — | 3 of 3 |
| o04 ×3 | 3 of 3 | 3 of 3 | 3 of 3 | 3 of 3 |
| g01 ×3 | 3 of 3 | 3 of 3 | — | 3 of 3 |

The cluster ran the evaluation's profile: `rv_epoch_seconds = 600`, `rv_epoch_clock = wall`.
- **The first attempts' failures were all harness faults** (LOG 2026-12-22):
  - the unit runs read the cluster's `ceph.conf`;
  - r01 was missing two tool links;
  - r01's restore and o04's q3 assumed that epochs start on the vault clock, so 8fa1b44 failed them in the same way;
  - my own fix then broke o04's epoch-fit check.
- r01 and o04 were rerun on both builds after each fix, and every attempt is listed in `steps.txt`.
- **In the second pass, pool `dynbg` (id 54) was dynamic throughout,** with three RBD images under steady overwrites. Every OSD counted its three groups, and its history start did not move, even through r04's broken policy files. As expected with L = 3 d, nothing triggered.

### 2.2 Fixed mode leaves no trace

Each OSD was stopped and its meta collection listed offline. Then 8fa1b44 started on the same stores with the same policy file, and the scan was repeated.
- Both builds hold the same three control objects: `rvctl_clock`, `rvctl_counters` and `rvctl_policy`.
- The stored policy text is identical, 179 bytes.
- 8fa1b44 read the last valid policy that the dyn build had stored, compared it, and logged no change.
- The code does the same: in fixed mode the build creates neither object (`RVDynTest.FixedModeLeavesNoTrace`).

### 2.3 Rebuild from the patches

A fresh clone of v19.2.3 from GitHub, with `rc/*`, `eval/*` and `dyn/*` applied by `git am --committer-date-is-author-date`:
- it gives `8fa1b44`, then `1c85a27`, exactly (30 patches, tree `da3236687412`);
- it builds (cmake 17 s, ninja 638 s with ccache) and passes 68 of 68 (`verify-rebuild/verify-1c85a27.log`). The same was done for `3992907` before patch 0006.

## 3. The design as built, and how it differs from `notes/dyn/design.md`

The approved design was built in five steps (`ceph-patch/dyn/0001`–`0005`), then corrected in the cap's accounting (`0006`, §4.8). The changes are confined to:
- the reclaimer, the counters, the policy parser and the vault's counter hook;
- the small `OSD.cc` and `BlueStore.cc` hooks of design §11.

No option and no Ceph command was added. Differences:

1. **Eligibility after one full L per group, with L = 3 d by default. This is a deviation from the frozen criteria,** not only from the design. Vlad decided it on 2026-12-19, after `DYN_CRITERIA.md` was committed and before any scenario ran (LOG, design §15). The criteria file was not edited.
   - The approved design and `DYN_CRITERIA.md` say "the rule starts after 3/7 of L per pool", with L = 7 d.
   - Now a group can trigger only once it has been known for a full L on that OSD. The median and the live-bytes minimum use the same L. This is the simulator's own condition ("a trigger needs h ≥ L", `sim/MODEL.md` §10.8), and SIM_REPORT §6.2 found L = 3 d equal to 7 d.
   - A pool deletion still triggers at any age.
   - No pass condition was relaxed. The scenarios aged their images past the scaled L: 3.1 to 7.4 h in d01/d02, 9.6 to 13.4 h in d05–d09, against 2.4 h. d03 measured the effect (§5.1).
2. **A group's clock starts at its first counted destruction or the first census that finds it.** Without the census, an image that nobody overwrites would never become eligible, and the attack on it would go unseen.
3. **The census counts head objects only** (step 3). Clones are outside the signal, so counting them in the floor would hide attacks on images with many snapshots.
4. **Changing a pool's `w` or `group`, or leaving dynamic mode, starts its history afresh.** Leaving dynamic mode closes its triggers and keeps what was granted (d06).
5. **A reset marks the current and the previous bucket's counted destruction as seen.** That destruction stays in the median, so the same burst does not fire again (d06).
6. **Expired trigger records are dropped 2 days after their last extension ends.** Pool-deletion triggers are kept, because they mark which retired collections were judged.
7. **Counters are flushed every 10 s, during long reclaimer passes too.** A crash loses up to about 15 s of counted bytes (d05).
8. **`eligible_after` is a policy key** (default L), so that d03 could run at 0. It is root-owned like every other key.

**Scaling of the scenarios** (`DYN_CRITERIA.md`, scaled parameters):
- epoch 60 s, w 6 min, L 2.4 h, T1 = T2 = 10 min, W_inc 60 min;
- eligibility at the scaled L (2.4 h), not 62 min;
- the regression ran at the evaluation's real epoch length.

## 4. What each scenario showed beyond the gate

1. **d01, the threshold on a busy image.** Under a background that destroys 0.5 % of the image per w, k = 30 puts the threshold at 16 to 18 % of the image within one w.
   - A full encryption crosses it easily.
   - An encryption spread out so that it stays below that in every w would not trigger.
   - Entries from before the trigger are extended too, back to L, but only those still in the vault. An attack that triggers within the first window loses nothing. Whatever the fixed windows had already released is gone.
2. **d01/d02, holders.** Every attacked object was extended on both of its holders (`objects_by_holders_extended`: 907 and 908 objects, all with 2 holders).
3. **d05, crash loss.** The counters keep what was flushed. Up to about 15 s of destruction acknowledged before a kill can be lost, and that can delay a trigger. It cannot cause an early release.
4. **d06.** When root lowers `incident`, that image's entries go as root asked. This is logged, and nothing goes before its fixed-mode expiry.
5. **d08.**
   - `ceph config set` returns 0 but only stores a value in the MON. The locked options ignore it.
   - `ceph daemon` exits 0 even when the OSD refuses.
   - `rados setomapval` writes ordinary client objects that only share the control objects' names.
   - Nothing changed.
6. **d11, moving data before destroying it.**
   - A deep copy, or a migration with commit, of an eligible image, followed by encryption of the copy and removal of the source: the source's group triggered when the source was removed (0.7 and 1.4 min).
   - The young copies triggered nothing: an ineligible group gets only its fixed windows.
   - The source confirms that `rbd rename` and trash move and restore keep the image ID, so they cannot reset an image's age (design §15.2).
7. **Normal operations that trigger:**
   - **A guest discard of half an image triggers** (`trimmed`). Discards are destruction of pre-existing bytes, so a real `fstrim` after a large deletion would do the same. The cost is a longer hold on the discarded data and one warning.
   - **`rotated` triggered because of the compressed schedule.** Ten snapshots in 10 minutes, each followed by an overwrite of 0.8 % of the image, put about 4.8 % of the image per w into overwrites, which are recorded by reference and counted as `ow`. The threshold is 3 %.
     - Trims themselves never count: the signal is del + ow (`os/RVGroups.h:66`, **verified**).
     - At real scale (w = 1 h), hourly snapshots with 0.8 % change per hour stay under the threshold. My first log entry gave trims as the cause; LOG has the correction.
8. **The cap stops new grants; it does not bound the vault at the cap.**
   - **The overshoot.** `evaluate()` checks the cap once per pass, then grants every group that fires in that pass, each with its backlog: what it destroyed within L and the vault still holds. The bound on granted bytes is therefore **the cap plus the backlog of all groups firing in one pass**, not of one group.
   - **After the cap closes,** the running epoch's records stay covered, so up to one more epoch of destruction by the triggered groups is held.
   - **A pool deletion is exempt.** Its trigger is granted whatever the cap says.
   - **Measured in d07 on `3992907`:** 213 to 342 MB granted at the cap warning, against a cap of 210 MB (200 MiB); granting stopped 0.1 to 9.0 s later.
   - `DYN_CRITERIA.md` asks only that granting stop and that no entry be shortened. Both hold, and the behavior was left as it is.
   - **An accounting bug, found by Vlad and fixed in `dyn/0006`.** `granted_bytes` summed the counters back to trigger − L, including entries already released at their fixed windows, so the cap closed too early. A unit test showed it: the old code counted 11.5 MB where at most about 8.9 MB could still be held (`cap-accounting/unit-test-before-fix.txt`). Each trigger now records the oldest time from which the vault still held something, and counts from there. Which entries are extended did not change. After a restart, a trigger that fires before the first complete pass still counts its whole history, which is too much, never too little.
   - **d07 on `1c85a27`, first run** (`d07-0006-20261223T152918Z`): the cap warning came at 210 to 319 MB granted, and granting stopped 0.3 to 9.4 s after the cap was crossed. The later attack got only its fixed windows on five OSDs. On osd.5 the placement of the pool's PGs gave the first four images only 206 MB, under the cap, so the later attack itself reached it there and 8 of its entries were kept. The scenario needs every OSD to reach the cap first, so its check `every_osd_reached_the_cap` failed. No behavior check failed.
   - **d07 on `1c85a27`, second run: pass on every check** (`d07-0006-20261224T035243Z`), on a pool chosen before the run so that every OSD holds at least 1.1 times the cap. The warning came at 218 to 285 MB granted, granting stopped 3.7 to 9.8 s after the cap was crossed, and the later attack got only its fixed windows on all six OSDs.
9. **d12, every image encrypted at once** (`d12-20261223T152918Z`, 3 runs of each; expectation committed first, `notes/dyn/d12-expectation.md`). All 12 images of a pool are overwritten in parallel over 10 min: 12 GiB in all, 4 GiB per OSD on average. After the fixed windows, every object was restored from each holder alone and compared with the client's checksums.

   | | images fully / partly / not restorable | objects restorable per image |
   |---|---|---|
   | 8fa1b44, fixed windows | 0 / 0 / 12 | 0 % |
   | (a) cap 8 GiB, above the total, 3 runs | **12 / 0 / 0** in each | 100 %, from both holders |
   | (b) cap 1,365 MiB, about a third, 3 runs | **0 / 12 / 0** in each | 42 to 48 %, from the start of the image |

   - **The cap does not choose.** It stops every triggered image at the same moment, so a cap that is too small saves part of every image and none whole.
   - **As expected,** apart from the trigger times: 43 to 254 s after the start, against the 90 to 200 s predicted.
   - **Each OSD held more than its cap.** Granting closed at 1.45 to 1.51 GB against 1.43 GB. With the rest of the running epoch, up to 1.93 GB stayed covered, 35 % over the cap.
   - Nothing went before its fixed-mode expiry, and every extension was kept and ended within the bound.

   **Sizing the cap.** For an attack on the whole pool to stay fully restorable, no OSD may reach its cap before the last block is destroyed. Per OSD:

       cap ≥ (2 × live bytes of the pool ÷ number of OSDs) × imbalance
             + the triggered images' normal destruction, from what is still held at the trigger until W_inc has passed

   - The factor 2 is the two holders of each entry. "Imbalance" is the largest OSD share over the mean: up to 1.49 in these pools of 32 PGs on 6 OSDs.
   - The runs lie on both sides of the rule. The first term gives at most 6.4 GB per OSD here; 8.6 GB saved everything and 1.4 GB did not. The runs do not test values close to the rule.
   - The rule covers one pass over the data. It does not cover decoys: overwriting an image again in a later epoch adds its full size again.
10. **d13, failing closed on the cluster** (`d13-20261223T152918Z`; baseline `d13-base-20261223T144339Z`).
   - **A malformed dynamic section** (k = 0, incident below the first window, an unknown group, an unknown key): each file was rejected by all 6 OSDs within 15 s and logged to the cluster log. Nothing was released in any pool, fixed or dynamic, until the valid file was back.
   - **An unreadable trigger record on a stopped OSD.** With a garbage value, that OSD held every entry of the record's pool, triggered or not, past the incident window, and released the other pools normally. With a garbage key, it held every pool. The other four OSDs were unaffected. Once the records were repaired, everything was released.
   - **The error for an unreadable record appears only in that OSD's own log** (`os/RVTriggers.cc:202,214` at `1c85a27`, **verified**), not in the cluster log. An operator watching the cluster would not see it. **Fixed in `3b5dd4b` (§10).**
   - The first judge run reported one failure: it required osd.1 to hold entries of an image that has no object there (0 of 0). The check was corrected and the scans judged again; the first verdict is kept as `result-first-judge.json`.
   - A policy change takes effect only once the running reclaim pass has ended. In d13's first baseline that took up to 4 minutes, probably because of a backlog. 8fa1b44 behaves the same.

## 5. Report-only results, next to the simulator's predictions

The simulator's figures in this section are **simulation results** on 997 Alibaba volumes, with the rule as this build runs it: 10-min epochs, each OSD judging only its own share of an image (`sim/SIM_REPORT.md` §6.4, branch `sim`, `8ce1540b`). This closes decision 7 (LOG 2026-12-19). Pairs are the simulator's two bounds, `warm` / `upper`: images as small as the trace shows, or completely full. The scenarios here use 8 volumes, six OSDs and scaled time, so every comparison below is rough.

Earlier versions of this report quoted 60-min epochs and one judgment per whole image (§6.2 there). Those figures were too good for this build: splitting an image over OSDs lowers the catch rate and extends far more images that were never attacked. The dilution figures in §6 still come from there; they were not rerun.

### 5.1 False triggers on a normal workload (d03)

Eight Alibaba volumes were chosen before any run (LOG 2026-12-19) and replayed at ×10 for about 4 trace days. With the scaling, L is one trace day, not three.

| images | eligibility at L | eligibility at 0 |
|---|---|---|
| young (created during the run: install write, then replay) | **1 of 8** | **8 of 8**, 7 within 0.9 to 20 min of creation |
| idle, then active (aged L while idle, then replay) | **8 of 8** | **8 of 8** |

- **The young images measure the rule on images in steady use.** Each one's history is its own install and replay for one L before it became eligible.
  - The one trigger at L, volume 652 at about trace hour 57, is a real burst in the trace: 40 to 90 times its median per OSD. It is the kind of false trigger the simulator counts.
  - 1 of 8 (12 %) compares with the simulator's **28 % / 8.6 %** of never-attacked images extended on at least one of 8 OSDs. On 100 OSDs it is **72 % / 21 %**: the smaller an OSD's share, the more often an ordinary burst crosses the floor.
- **Eligibility is what keeps new images quiet.** At 0, every young image triggered on its first ordinary hour after the install, against a median of 0 (design §15, `notes/dyn/design.md:417`).
- **The idle images' 8 of 8 is a real limit.** An image that was idle for L has a median of 0, so only the floor applies: the first hour that destroys more than 3 % of it triggers. An image that returns to use after 3 idle days can do the same. The scenario made all eight idle, so 8 of 8 says nothing about how often this happens in a fleet.

### 5.2 Slow drip (d04)

- 1.5 % and 2.7 % of the image per w, for one L: **no trigger**, as expected.
- Under fixed windows, nothing they destroyed was recoverable after T1.
- The simulator, 10 % of the image per day, found after 14 days: every object saved in **5 % / 2 %** of cases on 8 OSDs and **5 % / 1 %** on 100. Some objects, but not all, are saved in a further 28 % / 1 % and 87 % / 41 %.
- The rule runs per OSD on that OSD's share, so the effective threshold for an image with no history is a little under 3 %: 2.5 % crossed on one OSD of six in `ramp`.

### 5.3 Baseline poisoning and floor inflation (d10)

1. **Poisoning at 2.5 % per w for one L,** then a full overwrite: the median rose until the threshold was about 75 % of the image. **The burst still triggered,** on all 6 OSDs.
2. **A ramp to 10 % per w** raised the threshold to about 300 %. **The final burst was hidden.**
   - To hide an attack, poisoning must destroy more than 1/k of the attack's per-w rate, for more than half of L.
   - At real scale that is 10 % of the image per hour for 1.5 days. All of it is held by the fixed windows, and none of it is extended.
3. **Inflation.** The image was inflated 8× and held there for one L (3 days at real scale), which means writing 7× the image in new data. That moved the floor to about 24 % of the original data per w.
   - Overwriting the original at 20 % per w went unseen.
   - At 30 % per w, it triggered within one w; all at once, within 0.8 min.
   - The simulator has no inflation result to compare with.

### 5.4 Cost

`results/dyn/cost-20261223T010259Z/` (`scripts/dyn/cost.sh`). Each configuration ran once, with the same pool `dynbg`, the same vault and the same load:
- load: 600 s of fio (rbd engine), 64 KiB random overwrites on three images, iodepth 4 each. Every write is a destructive operation, counted in dynamic mode.
- vault: about 10,000 items per OSD.
- pass time: the gap between consecutive end-of-pass lines (`os/RVReclaim.cc:681`), less the 60 s interval after a pass (`osd/OSD.cc:5770`) (**verified**). A loop is census when due, rule evaluation and pass together.

| configuration | write IOPS (3 images) | client p50 / p99 (ms, per image) | reclaimer loop, median / max (s) | loops |
|---|---|---|---|---|
| dyn build, pool dynamic | 185.7 | 60.0–60.6 / 124–128 | 0.54 / 3.80 | 62 |
| dyn build, pool fixed | 185.4 | 60.0–60.6 / 125–127 | 0.53 / 0.90 | 61 |
| 8fa1b44, pool fixed | 185.8 | 60.0–60.6 / 123–129 | 0.48 / 0.84 | 58 |

- **Client latency and throughput are the same in all three, within run-to-run noise.** The HDDs dominate here at about 60 ms per write. So the test shows no difference larger than its noise, about 1 %, and does not resolve the counters' cost further.
  - The code adds one name cut, one hash lookup and one addition under an existing mutex, in the commit callback (design §3.3, estimate under 1 µs, **inferred**). It adds no I/O on the client's path.
  - Pools in fixed mode pay one map lookup.
- **The reclaimer loop takes about half a second per pass** over about 10,000 items, in every configuration.
  - The dyn build in fixed mode is 0.05 s slower than 8fa1b44: 0.53 against 0.48 s, about 10 %.
  - Dynamic mode adds 0.01 s more.
  - Its maximum, 3.8 s, was probably a loop with a census of the pool's three images (**inferred**). The census reads each head object's extent map (design §4.3).
  - At 100,000 objects per OSD, design §4.3 estimates about 50 s per census, once per L/7 (about 10 h at L = 3 d). That was not measured here.
- **Counter state** is one omap row per (group, w-bucket) with destruction, kept for L (design §3.3). At the end of the report run, osd.0 held 833 rows for all the dynamic pools on the cluster then (`reports-20261220T063102Z/reports/probe-end-0.jsonl`).

### 5.5 Vault bytes, dynamic against fixed

- **Untriggered groups hold exactly what fixed mode holds.** Their entries were released at their fixed windows, within the bound, in every scenario (`others_released_in_bound`).
- In the dynamic-pool pass nothing triggered, so `dynbg` held what fixed mode holds.
- **A triggered group holds what the vault still had of its destruction within L before the trigger, plus everything after, for W_inc instead of T1/T2.**
  - In d01 that is one image's 1,814 copies (4 MiB each, 7.1 GiB across its holders) for 60 min instead of 10 (scaled).
  - At the defaults, 14 days instead of hours.
- A false trigger costs the same for the share of the image on the OSD that raised it. Over the fleet, the simulator puts the vault at **11.6 % / 9.8 % of a fixed 14-day window's** on 8 OSDs and **14.4 % / 10.1 %** on 100. Many more images are extended than with one judgment per image, but each time only one small share.
- The cap stops further grants per OSD and pool. It does not bound the total (§4.8).

## 6. Limits

- **Only pools of one image per group.** The rule judges each RBD image (or bucket, or pool) against its own history. The simulator's dilution result applies to `group = pool` on pools of many images: 16 % / 64 % caught at 10 images, 2 % / 7 % at 50.
- **Slow destruction is never caught.** It needs a fixed window as long as the detection delay.
- **A busy image raises its own threshold.** At 0.5 % background per w, it is 16 to 18 % per w (d01).
- **New images are unprotected beyond their fixed windows for L (3 d).** So are images whose data moved by backfill to OSDs that never held them.
- **Only what is still in the vault can be extended.** A trigger reaches back L, but an entry whose fixed windows have passed is already gone. With a first window of 1 h, a trigger saves about the last hour's destruction and what follows, not the last 3 days'.
- **Decoys can exhaust the cap.** An attacker who triggers other images first can fill the cap. The real target then gets only its fixed windows (d07, `later_attack_gets_fixed_windows`). That is never worse than fixed mode, but the extension is lost.
- **The cap does not bound the vault** (§4.8).
- **A cap that is too small saves no image whole.** When many images are attacked together, the cap stops all of them at once, and each keeps only its first part (d12: 42 to 48 % at a third of the total).
- **Images that were idle for L and become active can trigger** (§5.1).
- **Discards trigger.** Large `fstrim`s give false extensions, at the cost of space only.
- **Up to about 15 s of counted destruction is lost in a crash.**
- **Each OSD decides alone.** The retainer's window is not extended along with the primary's (out of scope: a replication-message change). d01/d02 show both holders triggering on their own.
- **Unit-tested only:** the alert rate limit.
- **Measured on one node, with scaled time** (Phase 5 adds d01 on four hosts, time still scaled, §11.4). Every scenario, d01–d03 included, used 60 s epochs, w = 6 min and L = 2.4 h instead of 1 h and 3 days; d03 replayed its traces at ×10. Nothing here has run for a real 3-day history.

## 7. Text the paper can use

> **Dynamic windows.** An opt-in mode lengthens an image's retention when its destruction jumps relative to its own recent history. Each OSD counts, per RBD image, the pre-existing bytes destroyed by deletes and overwrites. When the last hour's destruction exceeds 30 times the image's median hour over the last 3 days (with a floor of 0.1 % of its live bytes), the OSD stores a trigger durably and retains that image's entries for an incident window (14 days by default) instead of the pool's fixed windows. This covers new entries and those of the last 3 days that are still in the vault; entries already released at their fixed windows are not recovered. The trigger and every parameter live only on the OSD and in a root-owned policy file. No Ceph command sets, clears or alters them, and only root clears a trigger. The mode only adds terms to the maximum that computes an entry's expiry, so it is never weaker than fixed windows: nothing expires earlier than it would under fixed mode, after crashes, policy changes or a saturated cap. A per-OSD, per-pool cap stops further extensions once the bytes granted reach it. It is checked once per pass, so the images that trigger together can exceed it by their combined backlog, and the deletion of a whole pool is exempt. An attacker who triggers decoy images first can exhaust the cap; later targets then get the fixed windows, as they would without the mode.
>
> On a six-OSD prototype with time scaled down (a 6-minute rate window and a 2.4-hour history), encrypting or deleting one image among twelve triggered that image on every OSD holding it within 17 s, and no other image. The attacked image restored exactly after its fixed windows had passed. On replayed Alibaba volumes, one of eight new images triggered, on a real burst in its trace, once it had a full history; all eight images that had been idle for a full history window triggered when they became active. When all twelve images were encrypted at once, a cap above the total kept all of them fully restorable; a cap of a third of it kept 42–48 % of every image and none whole. In simulation over the Alibaba traces, with 10-minute epochs, no cap, and each OSD judging only its own share of an image, the rule saves every object of a fully encrypted image in 66–99 % of attacks on 8 OSDs and 45–98 % on 100, and of a deleted image in 65–99 % and 44–98 %. The ranges reflect how full the images are assumed to be. The vault stays at 10–14 % of a fixed 14-day window's. Of the images that are never attacked, 9–28 % are extended on at least one of 8 OSDs, and 21–72 % on at least one of 100: the smaller an OSD's share of an image, the more often an ordinary burst triggers it. The rule does not catch slow destruction, destruction diluted across many images in one group, or an attack preceded by days of comparable destruction. Those need a fixed window as long as the detection delay. It gives no protection beyond the fixed windows to images younger than its history window.

## 8. Recommendation

**Keep dynamic mode as built: opt-in, off by default, documented with the limits of §6.** It meets every gate condition on `3b5dd4b`, which adds the one detail that was missing, the cluster-log warning for an unreadable trigger record (§10). Vlad accepted this recommendation on 2026-12-22, with the corrections made in this version. The mode cannot make any entry expire earlier than fixed mode, and when unused it leaves no state on disk (§2.2). It costs about 0.05 s more per reclaimer pass over 10,000 items, and no client latency difference larger than the test's noise (§5.4). It catches the two attacks it was built for, a fast encryption and an image deletion, on the images it can judge, and it extends the copies that matter on both holders. That is what the scenarios here show, on six OSDs. In simulation it saves every object of a fully encrypted image in 66 % / 99 % of attacks on 8 OSDs and 45 % / 98 % on 100, so on a large cluster an image may be saved only in part (§5).

For the paper, present it as a **never-weaker addition for RBD pools**, with the simulator's catch rates labelled as simulation results, and its false extensions next to them: 28 % / 8.6 % of never-attacked images on 8 OSDs, 72 % / 21 % on 100. Do not present it as detection of slow or diluted destruction: fixed windows remain the guarantee, and dynamic mode only shortens the fixed window an operator needs for fast attacks.

Open items, before the paper relies on the numbers:
1. **Closed (2026-12-28):** the simulator rerun at 10-min epochs (decision 7), with each OSD judging its own share (`sim/SIM_REPORT.md` §6.4). Its figures replace the 60-min ones in §5, §7 and here.
2. **Closed (2026-12-29):** Phase 5, on its own cluster instead of the evaluation's (§11).
3. **Open, Vlad's decision:** the reclaimer's periodic passes slow clients in every mode, `8fa1b44` included (§11.2).

## 9. Addendum, 2026-12-24: d05, d06 and d07b on `1c85a27`

Requested through the simulation session, which had prepared its own version of patch 0006 (`304f7d0`). Vlad decided to keep `1c85a27` and run what it still lacked. `304f7d0` was never on this node: not built, not run, not compared. Sections 1 to 8 are unchanged; where they say that d05 and d06 ran only on `3992907`, this section adds the runs on `1c85a27`.

**Result: every check of d05, d06 and d07b passes, and `1c85a27` can replace `3992907` as the dyn build.** d07b first got a FAIL from a fault in its script (below).

### 9.1 Checks

| Check | d05 | d06 | d07 (24 Dec, §4.8) | d07b |
|---|---|---|---|---|
| Nothing before its fixed-mode expiry (`rcexpiry.py`, `rv-early.py`) | pass | pass | pass | pass |
| Covered entries stay for W_inc, then go within the bound | pass | pass | pass | pass |
| Everything else released within the bound | pass | pass | pass | pass |
| fsck, 6 OSDs | clean | clean | clean | clean |

- **d05** (`results/dyn/small-20261224T202656Z/d05`): triggers on every OSD; stored triggers unchanged after SIGKILL; counters keep what was acknowledged 15 s before the kill; no trigger before the kill; after the restart, triggers 0.5 to 5.7 s after the crossing. All pass. Each of the 5 killed OSDs had one stored trigger, **each with `held=`, and each identical byte for byte after the restart.**
- **d06** (`results/dyn/small-20261224T202656Z/d06`): all 12 of its own checks pass (`checks` in `result.json`). **`held=` is the same before and after a reset in 6 of 6 records**, after a repeated or lower reset (6 of 6), after leaving dynamic mode (18 of 18), and after root shortened the windows (18 of 18).
- **d07** was not run a third time. Cap 200 MiB; warnings at 208 to 272 MiB on `1c85a27`, 203 to 326 MiB on `3992907`; granting stopped 3.7 to 9.8 s after the crossing, against 0.1 to 9.0 s.

### 9.2 d07b: the case patch 0006 is for

d07 cannot show the change: recomputed from its stored counters, the old and the new count are equal on all six OSDs, and equal the bytes in all six warnings. d07b (`notes/dyn/d07b-expectation.md`, committed before any run) overwrites six images slowly for 170 min, more than L, then attacks four in full, and a fifth a minute later. Cap 420 MiB, chosen from the real placement. Baseline on `8fa1b44`: `results/dyn/d07b-base-20261224T193455Z`, pass. Run: `results/dyn/d07b-20261224T202656Z`.

MiB, from each OSD's stored counters and triggers. "Old" is what `3992907` would have counted.

| OSD | new, before x4 | old, before x4 | new, with x4 | extended records on disk | x4 got W_inc | x4 objects restored |
|---|---|---|---|---|---|---|
| **0** | **385** | **429** | 487 | 483 | **yes** | 25 of 25 |
| 1 | 225 | 251 | 278 | 276 | yes | 13 of 13 |
| 2 | 349 | 389 | 443 | 438 | yes | 23 of 23 |
| 3 | 509 | 567 | 509 | 504 | no, at the cap | 0 of 28 |
| 4 | 106 | 118 | 131 | 130 | yes | 6 of 6 |
| 5 | 524 | 584 | 524 | 521 | no, at the cap | 0 of 33 |

- **a. `held=`:** on every trigger that granted anything, 611 to 660 s before the trigger, against 8,640 s for the start of its interval.
- **b.** An OSD stopped granting if and only if its count reached the cap: 3 and 5 before x4; 0 and 2 with x4 itself; 1 and 4 never.
- **c. On osd.0 the old count was over the cap before x4, and the OSD kept x4.** All of its x4 objects restore from that OSD alone to the client's checksums. With `3992907` they would have had only the fixed windows.
- **d. Never too little:** the count was 0.5 to 1.0 % above the retained bytes in the extended records on disk, on every OSD, at both probes.
- **e.** As in 9.1. x5, never attacked, did not trigger.

**Off the expectation:**
- **One OSD differed, not two, and by a small margin** (old count 2 % over the cap, new count 13 % under it). The expectation let the old count reach back a full L. It also leaves out what is older than W_inc, here 60 min against an L of 144 min, so the old destruction added about 11 %, not 35 %. The counts are exact, so the margin does not weaken the result. At the defaults W_inc (14 d) is longer than L (3 d), so the old count would reach back the whole L.
- `held=` was 10 to 11 min old, not 11 to 17: the passes left less behind than assumed.

**First verdict FAIL, corrected.** The script took osd.0's stop for one before x4. The OSD's log has x4's trigger, with its grant, and then the stop, both at vault time 1798149476334567575; `evaluate()` checks the cap, fires, and checks again at one vault time (`src/os/RVTriggers.cc`, **verified**). The comparison now takes a stop at x4's own trigger time as earlier only if x4 was granted nothing. First verdict: `d07b/result-first-judge.json`.

### 9.3 Still untested on `1c85a27`

- d01 to d04, d08 to d11, the dynamic-pool regression, the control-state check and the cost runs ran only on `3992907`. Patch 0006 changes the cap's count and the trigger record, and adds a few comparisons per item to a pass (**inferred** to be small, not measured).
- A trigger that fires after a restart and before the first complete pass (it then counts its whole history) is covered by the unit test only.
- Real-scale parameters, and the evaluation cluster (Phase 5).
- An unreadable trigger record is still reported only in the OSD's own log (Vlad's decision; since done, §10).
- **Rolling back:** `3992907` cannot read a record with `held=` and then releases nothing of that pool.

## 10. Addendum, 2026-12-27: the warning for unreadable trigger records, `3b5dd4b`

`ceph-patch/dyn/0007` makes `Triggers::load()` raise one cluster-log warning per load that finds unreadable records (`src/os/RVTriggers.cc:237` at `3b5dd4b`, **verified**). It names the pools that are held, or says "any pool" if a record's key can't be read. An error reading the records at all is also reported, once per run of errors; no test covers that case. What is released does not change.

**Result: every check passes, and `3b5dd4b` is the build to use.**

| check | result | evidence |
|---|---|---|
| Unit tests | 68 of 68 | `regression-fixed-0007-fresh/unit-tests.txt` |
| Fixed-mode regression | smoke, r01, r04, r05 pass; r06, o04, g01 3 of 3 each; every deep fsck clean | `regression-fixed-0007-fresh/` |
| d13 | 14 of 14 checks | `d13-20261225T033306Z/` |
| Rebuild from the patches | the 31st patch, applied to §2.3's clean clone, gives `3b5dd4b` exactly (tree `2e3f911dbd65`), and it builds | — |

- **d13 has two new checks.** The warning came from exactly the two OSDs with a damaged record. osd.0 named the right pool, and osd.1, whose damaged key can't be tied to a pool, said "any pool". Each OSD warned once at each of its three starts.
- **A first regression attempt got stuck in r01 and proves nothing for r01 and later** (`regression-fixed-0007/`; its unit tests and smoke passed). The test setup was at fault. The cluster had run d13 with 60 s epochs and was then set back to 600 s. Epoch numbers never go back (`BlueStore.cc:19515-19521`, **verified**), so they no longer matched the wall clock, as r01's script assumes. The complete run is on a fresh cluster. The scripts now refuse such a cluster.
- **For operators:** after `rv_epoch_seconds` is raised on a cluster that has records, the OSDs' epochs no longer share wall-clock boundaries. This comes with `8fa1b44` and is not specific to dynamic mode.

**Not repeated on `3b5dd4b`:** d01 to d12, the dynamic-pool regression, the control-state check and the cost runs. Patch 0007 changes only what `load()` reports, at an OSD's start. The rest of §9.3 still applies.

## 11. Addendum, 2026-12-29: Phase 5, a release build on separate hosts

**Setup.** CloudLab experiment `vlad777-332410`, not the evaluation cluster. Release builds of `8fa1b44` and `3b5dd4b`; the evaluation's config B: one SSD OSD of 300 GiB on each of four hosts, the client on a fifth, 10 GbE. Plan and every later change: `notes/dyn/phase5-protocol.md`. Results: `results/dyn/phase5/`. Report only: `DYN_CRITERIA.md` has no Phase 5 condition.

**Results in short:**
- **Counting costs the client nothing this test can resolve,** and about 2 % more OSD CPU per delete (§11.1).
- **The reclaimer's periodic passes slow clients considerably, in `8fa1b44` too.** This is not caused by dynamic mode (§11.2).
- **A census reads about 1,800 objects/s per OSD.** Its effect on clients is small in most runs, with two unexplained slow ones (§11.3).
- **d01 passes on three images** (§11.4).

### 11.1 Client overhead of dynamic mode

Ten runs per system and workload, over two legs, each leg on a fresh cluster with the same PG layout. Ratio of medians [bootstrap 95 %]. All ten legs ended with a clean deep fsck. Evidence: `overhead/`, `overhead-stats.txt`.

| `3b5dd4b`, pool dynamic, against `8fa1b44` | operations/s | p99 latency | OSD CPU per operation |
|---|---|---|---|
| **No periodic passes** (`dynDNP` / `rcNP`) | | | |
| RBD 4 KiB random write | 0.99 [0.77, 1.28] | 0.92 [0.68, 1.39] | 1.02 [0.89, 1.16] |
| RBD 4 KiB 70/30 mix | 0.99 [0.91, 1.09] | 1.02 [0.91, 1.12] | 1.01 [0.94, 1.12] |
| RADOS 4 KiB delete | 1.00 [0.97, 1.04] | 0.99 [0.87, 1.22] | 1.017 [1.001, 1.042] |
| **Passes every 60 s, the default** (`dynD` / `rc`) | | | |
| RBD 4 KiB random write | 1.00 [0.78, 1.27] | 1.05 [0.81, 1.30] | 0.97 [0.86, 1.15] |
| RBD 4 KiB 70/30 mix | 1.04 [0.92, 1.15] | 1.03 [0.73, 1.34] | 1.00 [0.89, 1.11] |
| RADOS 4 KiB delete | 1.08 [0.88, 1.36] | 0.90 [0.60, 1.18] | 0.94 [0.84, 1.05] |

- **No difference is resolved, but the random-write test is weak:** its interval would hide a change of up to about 25 %. The delete test is the sharp one, and there every request is counted: at most 3 % fewer operations.
- With the pool fixed (`dynF` / `rc`), the dyn build gives 1.12 [0.84, 1.33], 1.05 [0.94, 1.14] and 1.35 [0.95, 1.68] operations/s: nothing resolved, and very noisy for deletes.
- **No group could trigger in these legs,** since none reached L = 3 d. They measure counting and the census, not extension.

### 11.2 The reclaimer's periodic passes

`8fa1b44` with a pass every 60 s, the evaluation's setting, against `8fa1b44` with none (`rc` / `rcNP`):

| | operations/s | p99, ms | OSD CPU per operation |
|---|---|---|---|
| RBD 4 KiB random write | 3,706 / 5,992 = **0.62** [0.53, 0.86] | 26.4 / 12.0 | 1.33 [1.08, 1.47] |
| RBD 4 KiB 70/30 mix | 10,170 / 12,220 = **0.83** [0.75, 0.91] | 5.9 / 3.8 | 1.15 [1.04, 1.28] |
| RADOS 4 KiB delete | 6,437 / 9,344 = **0.69** [0.59, 0.80] | 50.9 / 15.4 | 1.21 [1.10, 1.34] |

- **Cause.** Every pass lists the whole vault and reads the attributes of every entry, even when nothing is due (`src/os/RVReclaim.cc:135`, `scan_meta`, **verified**). With the vault these loads fill, OSDs spent 40 to 100 % of the time in passes, up to 2 min each.
- **It is not specific to dynamic mode.** Fixed mode in `8fa1b44` has the same cost.
- **It should be in the evaluation's E2 figures as well,** if they were taken with the same 60 s interval and a filled vault (**inferred**). How large it is there is unknown: E2 ran on another OSD layout.
- **How sure:** the legs without passes were added after the first six were seen, and ran after them, not interleaved. Drift between the two groups can't be ruled out, but the SSDs' own benchmark was stable, and no interval includes 1.
- **Nothing was changed.** In these legs nothing fell due, so running no pass at all would avoid it. A vault that is releasing needs more than that. Either changes fixed mode's code, which is out of scope here, and the evaluated build. Proposal: `notes/dyn/reclaimer-pass-design.md`.

### 11.3 The census

Every OSD reads its retaining copies of a dynamic pool of 4 KiB objects. The client writes 4 KiB at random to another, fixed pool. No periodic passes. Evidence: `census-attempt2/`, `census4m/`, `census-control/`.

| objects in the pool | per OSD | duration per OSD | CPU, reclaimer thread | client against its comparison run, each round |
|---|---|---|---|---|
| 1 million | 0.44–0.54 M | 228–283 s | 7–16 s | 0.91, 1.01, 1.02, 0.98, 0.99 |
| 4 million | 1.81–2.19 M | 991–1,229 s | 76–125 s | 1.06, 0.89, **0.52**, 0.99, **0.76** |

- **The throttle sets the time:** 1,800 to 1,900 objects/s, near the design's 2,000 (design §4.3). At the defaults a census runs about every 10 h, so 2 million objects per OSD take about 3 % of the time.
- **The two slow rounds are not explained.** In both, the census load was the third in a row, and no third load had run without a census. A control on the same cluster (not pre-registered; its reading was fixed before it ran) repeated that pattern:

| third load in a row | operations/s | against the first load of its block |
|---|---|---|
| without a census, 3 blocks | 5,613, 6,058, 5,969 | 1.06, 1.03, 1.02 |
| with a census, 2 blocks | 5,307, 5,909 | 1.00, 1.00 |

  - The order alone does not slow the client, and the census did not slow it again. So neither explanation is confirmed.
  - The control is not an exact repeat: its OSDs had been restarted by the deep fsck, and first loads were at 5,300 to 5,900 operations/s, against about 7,700 in rounds 2 to 5.
  - **To say in the paper, if at all:** usually within about 10 %, with two of five runs at 4 million objects much slower and the cause unknown.
- **Discarded:** `census-attempt1/` (a race in the script), and the 4 million part of `census-attempt2/`, which stopped in round 4 when entries fell due. Its first two rounds, undisturbed, gave 0.89 and 0.90.

### 11.4 d01 on separate hosts

Three pools of 12 images of 4 GiB, aged together under background writes, one image in each encrypted in full with the evaluation's A6 tool. w = 10 min, L = 4 h, windows 1 h, W_inc 4 h, 600 s epochs. Evidence: `d01/`.

| check | result, each of the three images |
|---|---|
| Attack | 42 to 43 s |
| Trigger | on all four OSDs, 0.4 to 9.5 s after the client's writes crossed the threshold (bound 60 s) |
| Other images | none of the other 33 triggered |
| After the fixed windows | all 1,814 copies present; all 1,024 objects restore to the client's checksums from each holder alone |
| After W_inc | none left |
| Early or late releases, all pools | 0 |
| Deep fsck | clean on all four OSDs |

**A first trial failed, by its own settings** (`d01-trial/`). Its history was 12 w; the parser requires at least 24 (`src/os/RVPolicy.cc:472`, **verified**). Every OSD refused the policy, said so in the cluster log and released nothing. That is the designed fail-closed behavior.

### 11.5 Limits

- Four OSDs, one SSD model, 4 KiB operations. The SSDs and the OSD layout are not E2's: **compare only systems measured here, never these absolute numbers with E2's.**
- d01's time is scaled, and its three images shared one cluster: not three independent runs.
- No overhead was measured while a trigger was active.
- Not repeated on `3b5dd4b`: d02 to d12, the dynamic-pool regression.

### 11.6 Text the paper can use

> On a four-host SSD cluster with a release build, the per-image counters added no measurable client overhead: 4 KiB deletes, each of which is counted, ran at 1.00 times the throughput of the same system without them (95 % interval 0.97 to 1.04), at 2 % more OSD CPU. Random writes showed no difference either, but with a wide interval (0.77 to 1.28). In three attacks with time scaled down, the encrypted image triggered on every OSD within 10 s, no other image did, and every object was restored exactly after its fixed window had passed.

**Recommendation unchanged (§8).**
