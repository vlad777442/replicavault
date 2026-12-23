# ReplicaVault dynamic windows (opt-in): report

- Date: 2026-12-23. Build: Ceph `3992907` on branch `replicavault-dyn` (v19.2.3 + `ceph-patch/rc/` + `ceph-patch/eval/` + `ceph-patch/dyn/`), compared with `8fa1b44`.
- Pre-registered criteria: `DYN_CRITERIA.md` (frozen 2026-12-19). Design: `notes/dyn/design.md`. Log: `notes/dyn/LOG.md`.
- Node: one CloudLab c220g2 in its own experiment, vstart, 6 OSDs on HDD partitions with their DBs on SSD (`notes/dyn/environment.md`). The evaluation cluster was not touched.
- Citations are `path:line` in the Ceph tree `/data/ceph` at `3992907` unless a workspace path is given, marked **verified** (read in the code or the result) or **inferred**.

## 1. Summary

**Every gate condition of `DYN_CRITERIA.md` is met on the dyn build, with two deviations from the approved design**, both decided by Vlad or reported before the runs (§3):
- eligibility after one full L per group, with L = 3 d by default, instead of after 3/7 of L per pool;
- the cap can be overshot by the trigger that reaches it (§4.8).

- **Fixed mode is unchanged.**
  - The 45 unit tests of 8fa1b44 pass unmodified.
  - The rc regression passes, first with every pool fixed and then with a dynamic pool present.
  - With every pool fixed, the stores hold exactly what 8fa1b44's do.
  - A clean rebuild from the patches reproduces `3992907` exactly.
- **Lengthen-only holds in every scenario,** by the disk scans and the client-side checker: 0 entries released before their fixed-mode expiry.
- **Triggers:**
  - encrypting one image among 12, and deleting one, triggered that image on every OSD holding it, within 17 s, and no other image;
  - deleting a dynamic pool triggered pool-wide;
  - each attacked image restored exactly from the vault after its fixed windows had passed, which fixed mode cannot do.
- **Report only:**
  - false triggers on replayed Alibaba volumes: 1 of 8 young images with eligibility at L, 8 of 8 at 0;
  - slow drip and a long enough baseline ramp go unseen, as the simulator predicts;
  - a guest discard of half an image triggers.

**Recommendation (§8): keep dynamic mode, opt-in and off by default, and describe it in the paper as a never-weaker addition for pools of one image per group (RBD).** Do not present it as detection of slow or diluted destruction.

## 2. Gate conditions and evidence

Result directories are under `results/dyn/`.

| Condition (`DYN_CRITERIA.md`) | Result | Evidence |
|---|---|---|
| **Fixed mode: 45 unit tests of 8fa1b44, unmodified** | pass | `regression-fixed/unit-tests.txt`: 66 of 66. The 45 names equal `unit-tests-8fa1b44.txt`, plus 21 `RVDyn*`. |
| **Fixed mode: the regression** | pass | `regression-fixed/`: units, smoke, r01, r04, r05, r06 ×3, o04 ×3, g01 ×3 (§2.1). |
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
| **Cap [d07]** | pass | `small-…/d07`: every OSD reached the 200 MB cap; granting stopped 0.1 to 9.0 s later; the later attack triggered `capped=1` and its entries left with the fixed windows; one cap warning per OSD. Overshoot in §4.8. |
| **Fail closed** | pass, unit tests only | `RVDynTest.PolicyDynamic` (malformed and out-of-range keys reject the file, `src/test/objectstore/store_test.cc:9822`), `RVDynTest.TriggersDurable` (garbage records, `:10222-10227`), `RVDynWindowTest.ReleaseHonorsTriggers` (an unreadable trigger record holds its pool, and only it, `:10571-10578`) (**verified**). No cluster scenario corrupts a dynamic section or a trigger record. r04's broken files on the cluster fail closed as on 8fa1b44. |
| **Alert** | pass | `reports-…/reports/result.json` `cluster_log`: 43 (OSD, group) pairs triggered, exactly one warning each. After a restart, one summary line lists the active triggers (`RVDynWindowTest.Alerts`, `store_test.cc:10876-10880`, **verified**). The rate limit is unit-tested only. |
| **Unit tests `RVDynTest.*`, each with a deep fsck** | pass | 21 of 21 (`RVDynTest` 14, `RVDynWindowTest` 7) in every unit run since step 5. |
| **Regression with a dynamic pool present** | pass | `regression-dynpool/` (§2.1). |
| **Every fsck clean; no on-disk format change** | pass | every batch deep fsck and every scenario fsck clean. The new state is two control objects in the vault namespace (`os/RVGroups.cc:304`, `os/RVTriggers.cc:78`, **verified**), as the ground rules allow. |

### 2.1 The regression

| step | fixed, dyn | fixed, 8fa1b44 | dynamic pool present, dyn |
|---|---|---|---|
| units | 66 of 66 | 45 of 45 | 66 of 66 |
| smoke | pass | — | pass |
| r01 | pass | pass | pass |
| r04 | pass | — | pass |
| r05 | pass | — | pass |
| r06 ×3 | 3 of 3 | — | 3 of 3 |
| o04 ×3 | 3 of 3 | 3 of 3 | 3 of 3 |
| g01 ×3 | 3 of 3 | — | 3 of 3 |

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
- it gives `8fa1b44`, then `3992907`, exactly (tree `08b78bc868cc`);
- it builds (cmake 18 s, ninja 640 s with ccache) and passes 66 of 66 (`verify-rebuild/`).

## 3. The design as built, and how it differs from `notes/dyn/design.md`

The approved design was built in five steps (`ceph-patch/dyn/0001`–`0005`). The changes are confined to:
- the reclaimer, the counters, the policy parser and the vault's counter hook;
- the small `OSD.cc` and `BlueStore.cc` hooks of design §11.

No option and no Ceph command was added. Differences:

1. **Eligibility after one full L per group, with L = 3 d by default.** This was Vlad's decision of 2026-12-19, recorded in LOG and design §15.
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
   - Entries from before the trigger are extended too (within L), so a fast attack loses nothing.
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
8. **The cap can be overshot by the trigger that reaches it.** When the cap warning fired, the OSDs had granted 213 to 342 MB against the 200 MB cap.
   - A trigger grants every entry of its group from the last L at once, so the trigger that crosses the cap carries its whole backlog past it.
   - After that, no new entry was granted (`granting_stops_in_60s`, `later_attack_gets_fixed_windows`).
   - The cap therefore bounds the vault at about the cap plus one group's destruction over one L, not at the cap. This matches design §6, which never shortens a grant. `DYN_CRITERIA.md` asks only that granting stop, which it does.

## 5. Report-only results, next to the simulator's predictions

The simulator's figures are simulation results with 60-min epochs on Alibaba (`sim/SIM_REPORT.md` §6.2, branch `sim`). It was not rerun at 10-min epochs; decision 7 stays open (LOG 2026-12-19). The scenarios here use 8 volumes and scaled time, so every comparison below is rough.

### 5.1 False triggers on a normal workload (d03)

Eight Alibaba volumes were chosen before any run (LOG 2026-12-19) and replayed at ×10 for about 4 trace days. With the scaling, L is one trace day, not three.

| images | eligibility at L | eligibility at 0 |
|---|---|---|
| young (created during the run: install write, then replay) | **1 of 8** | **8 of 8**, 7 within 0.9 to 20 min of creation |
| old (aged L while idle, then replay) | 8 of 8 (scenario artifact) | 8 of 8 (scenario artifact) |

- **Young images are the fair measure.** Each one's history is its own install and replay for one L before it became eligible.
  - The one trigger at L, volume 652 at about trace hour 57, is a real burst in the trace: 40 to 90 times its median per OSD. It is the kind of false trigger the simulator counts.
  - 1 of 8 (12 %) compares with the simulator's **8.9 % / 7.5 %** of never-attacked volumes extended.
- **Eligibility is what keeps new images quiet.** At 0, every young image triggered on its first ordinary hour after the install, against a median of 0 (design §15, `notes/dyn/design.md:417`).
- **The old images' 8 of 8 is my fault, not the rule's.** They were aged idle, so their history was all zeros, and the first trace hour above 3 % triggered. I did not rerun them with a warm history (about 10 h); the young images answer the question.

### 5.2 Slow drip (d04)

- 1.5 % and 2.7 % of the image per w, for one L: **no trigger**, as expected.
- Under fixed windows, nothing they destroyed was recoverable after T1.
- The simulator: drip caught **9 % / 4 %**, and only through the base window.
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

- **Client latency and throughput are the same in all three, within run-to-run noise.** The HDDs dominate here at about 60 ms per write. So this bounds the counters' cost per destructive operation at well under 1 % of a write, and does not resolve it further.
  - The code adds one name cut, one hash lookup and one addition under an existing mutex, in the commit callback (design §3.3, estimate under 1 µs, **inferred**). It adds no I/O on the client's path.
  - Pools in fixed mode pay one map lookup.
- **The reclaimer loop takes about half a second per pass** over about 10,000 items, in every configuration.
  - The dyn build in fixed mode is 0.05 s slower than 8fa1b44: 0.53 against 0.48 s, about 10 %.
  - Dynamic mode adds 0.01 s more.
  - Its maximum, 3.8 s, is a loop with a census of the pool's three images. The census reads each head object's extent map (design §4.3).
  - At 100,000 objects per OSD, design §4.3 estimates about 50 s per census, once per L/7 (about 10 h at L = 3 d). That was not measured here.
- **Counter state** is one omap row per (group, w-bucket) with destruction, kept for L (design §3.3). At the end of the report run, osd.0 held 833 rows for all the dynamic pools on the cluster then (`reports-20261220T063102Z/reports/probe-end-0.jsonl`).

### 5.5 Vault bytes, dynamic against fixed

- **Untriggered groups hold exactly what fixed mode holds.** Their entries were released at their fixed windows, within the bound, in every scenario (`others_released_in_bound`).
- In the dynamic-pool pass nothing triggered, so `dynbg` held what fixed mode holds.
- **A triggered group holds the destruction it had within L before the trigger, plus everything after, for W_inc instead of T1/T2.**
  - In d01 that is one image's 1,814 copies (4 MiB each, 7.1 GiB across its holders) for 60 min instead of 10 (scaled).
  - At the defaults, 14 days instead of hours.
- Every false trigger costs the same for its image. Over the fleet, the simulator puts rule (b) per image at **10–12 % of a fixed 14-day window**.
- The cap bounds the total per OSD and pool, apart from the overshoot of §4.8.

## 6. Limits

- **Only pools of one image per group.** The rule judges each RBD image (or bucket, or pool) against its own history. The simulator's dilution result applies to `group = pool` on pools of many images: 16 % / 64 % caught at 10 images, 2 % / 7 % at 50.
- **Slow destruction is never caught.** It needs a fixed window as long as the detection delay.
- **A busy image raises its own threshold.** At 0.5 % background per w, it is 16 to 18 % per w (d01).
- **New images are unprotected beyond their fixed windows for L (3 d).** So are images whose data moved by backfill to OSDs that never held them.
- **Discards trigger.** Large `fstrim`s give false extensions, at the cost of space only.
- **Up to about 15 s of counted destruction is lost in a crash.**
- **Each OSD decides alone.** The retainer's window is not extended along with the primary's (out of scope: a replication-message change). d01/d02 show both holders triggering on their own.
- **Unit-tested only:** failing closed on a malformed dynamic section or an unreadable trigger record, and the alert rate limit.
- **Measured on one node with scaled time.** Phase 5 (the evaluation cluster) has not run.

## 7. Text the paper can use

> **Dynamic windows.** An opt-in mode lengthens an image's retention when its destruction jumps relative to its own recent history. Each OSD counts, per RBD image, the pre-existing bytes destroyed by deletes and overwrites. When the last hour's destruction exceeds 30 times the image's median hour over the last 3 days (with a floor of 0.1 % of its live bytes), the OSD stores a trigger durably and retains that image's entries, from the last 3 days onward, for an incident window (14 days by default) instead of the pool's fixed windows. The trigger and every parameter live only on the OSD and in a root-owned policy file. No Ceph command sets, clears or alters them, and only root clears a trigger. The mode only adds terms to the maximum that computes an entry's expiry, so it is never weaker than fixed windows: nothing expires earlier than it would under fixed mode, after crashes, policy changes or a saturated cap. A per-pool cap bounds what an attacker can make the vault hold by triggering on purpose.
>
> On a six-OSD prototype, encrypting or deleting one image among twelve triggered that image on every OSD holding it within 17 s, and no other image. The attacked image restored exactly after its fixed windows had passed. On replayed Alibaba volumes, one of eight new images triggered, on a real burst in its trace, once it had a full history. In simulation over the Alibaba traces, the rule catches 82–98 % of full encryptions and 80–99 % of image deletions, at 10–12 % of the capacity of a fixed 14-day window, while extending 8–9 % of volumes that are never attacked (simulation, 60-minute epochs). It does not catch slow destruction, destruction diluted across many images in one group, or an attack preceded by days of comparable destruction. Those need a fixed window as long as the detection delay. It gives no protection beyond the fixed windows to images younger than its history window.

## 8. Recommendation

**Keep dynamic mode as built: opt-in, off by default, documented with the limits of §6.** It meets every gate condition. It cannot make any entry expire earlier than fixed mode, and when unused it leaves no state on disk (§2.2). It costs about 0.05 s more per reclaimer pass over 10,000 items, and no measurable client latency (§5.4). It catches the two attacks it was built for, a fast encryption and an image deletion, on the images it can judge, and it extends the copies that matter on both holders.

For the paper, present it as a **never-weaker addition for RBD pools**, with the simulator's catch rates labelled as simulation results. Do not present it as detection of slow or diluted destruction: fixed windows remain the guarantee, and dynamic mode only shortens the fixed window an operator needs for fast attacks.

Two open items, before the paper relies on the numbers:
1. The simulator rerun at 10-min epochs (decision 7). It is not done, so the catch rates stay at 60-min epochs.
2. Phase 5, d01 and d03 at scale on the evaluation cluster, only when Vlad schedules it.

**Optional, not recommended:** a d03 rerun of the old images with a warm history (about 10 h). The young images already give the fair measure.

Vlad makes the call.
