# Dynamic windows: log

## 2026-12-18 — Phase 0 and Phase 1: **STOP, waiting for Vlad**

### Phase 0: the node works

| Step | Result |
|---|---|
| Node | `notes/dyn/environment.md`. Experiment `dyn`, not the evaluation's |
| Build | reproduces `8fa1b4498c1d…` exactly; Debug, assertions on |
| Unit tests | **45 of 45 pass:** RVMoveTest 10, RVOverwriteTest 17, RVReclaimTest 16, RVRetainPolicy 1, RVWallEpoch 1 (`results/dyn/unit-tests-8fa1b44.txt`) |
| Cluster | 6 OSDs, fsid `b3e26448-b9f4-4430-8fc2-f32dce2da1c9`; `bluefs_db_rotational=0` on all six; wall epochs |
| Smoke test | **passes** (`results/dyn/smoke-20261219T043536Z/`) |

**What the smoke test showed,** from offline disk scans, with 10 min windows:
- The delete was vaulted on the primary and the retainer, and nowhere else. So was the overwrite's record.
- After the windows, both were gone from every OSD. The overwrite records went 8–13 s after their deadline.
- Deep fsck was clean on all six OSDs.

**Not covered:** the scans listed entries and did not compare the retained bytes with the client's checksums. The d scenarios must do that.

**Notes:**
- I tightened the smoke's record check after the run, because the first version could not tell an overwrite's record from the one made at the object's creation. The saved scans pass the stricter check; `result-first-check.json` is the original verdict. The edited script itself has not been rerun.
- In the epoch during which an OSD first boots, records expire up to one epoch late, because the epoch's vault start is when the OSD first sees it. Here it was about 270 s. It is late, never early.
- The first attempt to create the cluster failed on a missing Python module, now installed.

### Phase 1: design note

`notes/dyn/design.md` answers the ten questions, with citations against `8fa1b44`. No Ceph code was written, and `DYN_CRITERIA.md` was not started.

**The design in short.** Each retaining OSD counts destroyed bytes per image and per hour of vault time. When an hour reaches 30 × the image's own hourly median, and at least 3 % of its live data, the OSD stores a durable trigger. The image's entries then get the incident window, as one more term in the existing maximum, so nothing can expire earlier than in fixed mode.

**What Vlad should know before approving:**
1. **`notes/dyn/retention-window-design.md` is missing.** The design has not been checked against it.
2. **A patient attacker is not caught.** Below 3 % of an image per hour nothing triggers, and the whole image is gone in about 34 hours.
3. **The cap can be used against us.** An attacker can fill it with a throwaway image, at the price of an alarm. The real attack then gets fixed windows only.
4. **The simulator's catch rates may not carry over.** It used 60 min epochs and the system uses 10 min, which makes attacks on busy images harder to see. Its traces also have no `fstrim` or snapshots, and both can cause false triggers.

**Decisions needed** (design.md §13, with my recommendation for each):

| # | Question | Recommendation |
|---|---|---|
| 1 | The missing retention-window design | add it; I check the design against it |
| 2 | CephFS groups by inode | don't build: nearly every file delete would trigger |
| 3 | Snapshot trims in the signal | leave out; a snapshot-only purge then gets fixed windows |
| 4 | When the rule becomes active on a new OSD or pool | after 3 days, not 7 |
| 5 | A pool deletion larger than the cap | extend all of it |
| 6 | Counters and SIGKILL | accept losing up to 10 s of counts, and word the gate so |
| 7 | Simulator at 10 min epochs | rerun before quoting its numbers for this build |
| 8 | Small changes in `OSD.cc` and `BlueStore.cc`, beyond ground rule 6's list | approve: overwrites cannot be counted per image otherwise |

**Next, after approval:** write `DYN_CRITERIA.md`, show it to Vlad, commit it, then Phase 2 code.

## 2026-12-19 — design and `DYN_CRITERIA.md` approved

- Vlad approved the design with every recommendation, and added `retention-window-design.md`. The check against it is in design.md §14. The main difference is its cumulative-fraction trigger for slow destruction, which this phase does not build.
- `DYN_CRITERIA.md` is written from the approved design. Vlad approved the text unchanged on 2026-12-19. **It is frozen from its commit on.** No Phase 2 code was written before that commit.
- The cumulative-fraction trigger stays out of this phase. Slow destruction gets the fixed windows only; d04 reports it.
- **Open:** the simulator rerun at 10 min epochs (decision 7) is recommended as a separate session on branch `sim`, finished before the Phase 4 report. Nobody is assigned yet.
- Next: Phase 2 step 1, group derivation and per-group counters.

### Phase 2, steps 1 and 2: counters and policy

- **Step 1** (`1c1cd5c`): group functions and per-group counters, `os/RVGroups.{h,cc}`. **Step 2** (`e6e30f5`): the policy keys of design §9, validated; any error rejects the whole file. Dynamic pools are counted from mount, by the stored last valid policy. Windows are not extended yet.
- Unit tests: 54/54 (the 45 of `8fa1b44`, unmodified, and 9 `RVDynTest.*`), `results/dyn/unit-tests-step2.txt`.
- **Live check** (`scripts/dyn/counters.sh`, not a gate scenario): passes, `results/dyn/counters-20261219T184809Z/`. One image overwritten, one deleted with `rbd rm`, one untouched. The 12 per-OSD, per-image counts on disk after a SIGKILL equal the bytes computed from the client's writes and the PG map. With every pool fixed, no OSD has `rvctl_groups` or `rvctl_triggers`. The kills came at least 20 s after the last operation, so this says nothing about counts inside the flush interval.

**Differences from design.md, and findings:**
- The counters are flushed during long reclaimer passes too, through a callback in the pass.
- Changing a pool's `w` or `group`, or leaving dynamic mode, starts its history afresh; so the rule is then inactive for 3/7 of L.
- **A delete can be counted twice** (inferred from the code, not measured): when the object still shares blocks with a snapshot, the vault copies it (`del`) and the removal of the head also makes a record (`ow`). This can only make a trigger earlier. To measure in d02.

### Phase 2, step 3: the rule, the census and durable triggers

- `f46c268`: the rule and the census in `os/RVGroups.cc`, triggers in a new file, `os/RVTriggers.{h,cc}`. The reclaimer thread evaluates before every pass, and about every 10 s during long ones. Windows are not extended yet.
- Unit tests: 58/58, `results/dyn/unit-tests-step3.txt`. The rule is tested against series worked out by hand, not against the simulator's code. Nothing of step 3 has run on the cluster yet.
- **Differs from design §4.3:** the census counts head objects only. The signal leaves clones out, so counting them in the floor would hide attacks on images with many snapshots.
- A trigger record that cannot be read holds its pool's entries, or every pool's if the key is unreadable too.

**Open, needs Vlad: new images will probably trigger falsely (inferred, not measured).** The floor uses the lowest census of the last L. An image censused while nearly empty keeps that tiny figure for up to 7 days, and destruction in a new image brings a census forward. With a history of zeros, normal rewrites then exceed 3 % of almost nothing, and a trigger stays active until root resets it.
Proposal: judge a group only once censuses have found it for 3/7 of L, and take the lowest census of the last 3/7 of L. Cost: images younger than 3 days (default) get fixed windows only, and inflating the floor takes an attacker 3 days instead of 7.

### 2026-12-19 — decision on new images: eligibility (deviation from the approved design)

Vlad decided the open question above, and went further than my proposal: **a group can trigger only once it has been known for one full L, with L = 3 d by default.** The live-bytes minimum and the median use the same L. This is the simulator's own condition ("a trigger needs h ≥ L", `sim/MODEL.md` §10.8). design.md §15 has the change, the reasons and the citations. The report's "as built" section must list it.

**Differences from `DYN_CRITERIA.md`, which stays untouched:** it says that the rule starts after 3/7 of L, per pool, and lists L = 7 d. No pass condition is relaxed. The scaled L stays 2.4 h, so scenarios must age an image for 2.4 h instead of 62 min.

**One choice of mine, within the decision:** a group's clock starts at its first counted destruction **or at the first census that finds its data**. With counts alone, an image that nobody overwrites would never be eligible, and the attack on it would go unnoticed.

**Checked in the source (design.md §15.2):** `rbd rename` and trash move and restore keep the image's ID, so they do not change its age. Deep copy, migration and clone-then-flatten write new objects under a generated ID. The old data is destroyed only by deleting the source, in the source's group.

**Two consequences to know:**
- **Moving PGs now helps an attacker.** On OSDs that have never held any of the image, it is not eligible for L. Both holders must be new, so this takes a full backfill of that data. Under the approved design, an OSD with other images of the pool would have judged it at once.
- **An image created long before it is filled can still trigger falsely** (inferred). To measure in d03.

**Scenario changes** (design.md §15.3): aging in d01, d02, d05 and d07, with the ages printed; young images in d03, run with eligibility at L and at 0; floor inflation in d10; a new d11 for deep copy and migration. `eligible_after` is a policy key so that d03 can set it to 0.

### Phase 2, step 4: eligibility, the extension and the cap

- `85e7116`. Unit tests: **64/64** (the 45 of `8fa1b44`, unmodified, and 19 new), `results/dyn/unit-tests-step4.txt`.
- **Live check** (`scripts/dyn/trigger.sh`, not a gate scenario; first run of steps 3 and 4 on OSDs), `results/dyn/trigger-20261219T205837Z/`. L = 24 min, fixed windows 3 min, incident 20 min. An image older than L and one created seconds before were both removed with `rbd rm`.
  - The old image triggered on all six OSDs, and no other group triggered. Before that it had been renamed, moved to the trash and restored, and one OSD had been SIGKILLed.
  - After the fixed windows, all 32 of its entries (16 objects, two holders) were in the vault. After the incident window, none were.
  - `rcexpiry.py`, with the fixed windows only, reports 0 early releases between the two scans.
- **The script's own verdict was "fail", and its expectation was wrong.** It wanted the young image's entries gone after 3 min. That image was created in the epoch in which it was deleted, so its creation records are held until two epochs after that epoch's start, and the chain rule holds the entries with them. Fixed mode does the same. `trigger-recheck.py` checks this from the saved scans: it explains all 32 entries, and all were gone in the last scan. `result.json` is left as it was. The script is corrected, but has not been rerun.
- **Not covered by it:** retained bytes against client checksums, the cap, pool deletion on a cluster.

### Phase 2, step 5: clearing and alerts. The build is complete

- Ceph commit "root clears triggers; cluster-log warnings", after `85e7116`. Unit tests: **66/66**, `results/dyn/unit-tests-step5.txt` (the 45 of `8fa1b44`, unmodified, and 21 new). **Step 5 has not run on the cluster yet;** d06, d07 and d08 test it there.
- How a reset avoids firing again on the same burst: the destruction counted so far in the current and the previous bucket is marked as seen (`reset=` in the bucket's row). It stays in the group's history, so it still counts in the median.
- A pool that leaves dynamic mode gets its triggers closed and keeps what was granted.
- Records of expired triggers are dropped 2 days after their last extension ends. Pool-deletion triggers are kept, because they mark which retired collections were already judged.
- No Ceph command was added.


### Second live check, on the complete build (`3992907`)

`results/dyn/trigger-20261219T222047Z/`: **pass**, with the corrected script. Only the old image triggered, on every OSD that holds it. All 32 of its entries outlived the 3-minute windows, and none were left after the 20-minute incident window. The young image's 32 entries were held only by their creation records, and `rcexpiry.py` reports 0 early. Every holder's warning reached the cluster log.

## 2026-12-19: Phase 3, scripts written; baselines queued

**Scripts** (`scripts/dyn/`): `dynlib.py` (shared: probes, clocks, per-item expiry checks), `bg.py` (background writes), `d0102.py`, `small.py` (d05 to d09), `reports.py` (d04, d10, d11, fstrim, snapshot rotation), `d03.py`. No scenario has a result yet.

**How they judge**
- **Fixed-mode early releases:** `rcexpiry.py`, unchanged, between consecutive offline scans. d01, d02, d05, d06, d07 and d09 also use the evaluation's `rv-early.py judge`, with local probes in place of its SSH ones.
- **Extensions:** an entry counts as covered only if it lies in an interval stored in a trigger record. Covered and uncovered entries are judged separately.
- **d01's attack** is the evaluation's A6 tool, unmodified, over krbd. The crossing time comes from a block trace of the krbd device, so from the client's side.
- **d02's crossing time** is taken as the start of the `rbd rm`, which is the strict reading.

**Choices the criteria leave open**
- d01 and d02 use three pools of 12 images (4 GiB each), one per run. d02 runs in each pool after d01, once root has reset the trigger.
- d05 to d11 use images of 256 MiB. All pools age at the same time.
- The background is 20.5 MiB per image and w, 0.5 % of it.
- d09's three runs are: an aged pool, a pool larger than its cap, and a pool created just before. They are deleted together and share the scans.

**d03's volumes, chosen before any run.** Rule: at most 2 GB of unique blocks, and 0.3 to 6 GB written per day over the first five days. 241 of the 1,000 volumes fit, and `random.Random("d03").sample(.., 8)` gives 307, 349, 389, 417, 457, 527, 616 and 652. Busy volumes are therefore left out, because this node's two spindles cannot replay them. Time is compressed 10 times, so one hour of trace is one w, but L is one day of trace, not three.

**The eight trace files are here** (`/data/traces`, with `SHA256SUMS`), copied on 2026-12-19 from the simulator's node with Vlad's permission. The checksums match on both ends. The replayed part is the first four days: 1.2 to 4.5 GB written and 0.2 to 0.5 GB of unique blocks per volume. Volume 307 has no writes after those four days.

## 2026-12-19: baselines on `8fa1b44`, first results

**d05 to d09: all pass** (`results/dyn/small-base-20261219T235758Z/`). Nothing was released before its fixed window, everything was released within 600 s of it, and the fscks of d05 and d06 are clean. The d07, d08 and d09 baselines ran no fsck.

**The run itself ended in an error, and the verdicts were computed afterwards** from its saved scans, clock stamps and policy copies. No scenario was rerun. The faults were all in my scripts:
1. `rcexpiry()` passed the release bound as a number, so every scenario stopped at its last step, the judging.
2. The probe records lacked the `clean` field that `rv-early.py judge` copies into its output. It was added to the existing records, with a note in each. `probe()` raises when the cluster does not become clean, so a saved record implies it.
3. `rv-early.py judge` counts an absence in any scan as an early release, also in scans from before the burst. d05, d06 and d08 therefore first showed 25, 256 and 128 "early" copies. Each one was checked: every such absence was in a scan that ended before the burst began. The judge, unmodified, now gets only the scans that began after the incident ended.
4. No scenario of `small.py` failed on a bad fsck. It is now a condition, and d08 runs one.

`small.py` now saves the inputs of its judgment first (`finish.json`), and `small.py judge DIR/<scenario>` repeats it. For these five runs `finish.json` was written by hand from the scenario's steps.

**A gap in d05's baseline:** 128 of its 304 copies were in no scan that counts. d05 mostly scans only the OSD it kills, and several records expired between scans. They are "never seen", so the client-side check says nothing about them. d05 now also scans osd.5 three times. On the dyn build the extended entries remain until the last scans.

**d01/d02: aborted before any attack.** `bg.py` kept its paused images open, so `rbd rm` refused (rc 16). It now closes them. The partial slot is kept as `slot1-aborted`, and the rerun is queued after the other baselines.

**d04, d10, d11, fstrim and snapshot rotation: the baseline runs through** (`results/dyn/reports-base-20261220T031636Z/`). No client errors, 0 early, 0 late, every fsck clean. As expected of fixed windows, no object of any image was recoverable once they had passed. Each write pattern ran for one w per stage here, not for a full L, so this validates the script and not the long histories.

**d03's baseline runs through** (`results/dyn/d03-base-20261220T040758Z/`): 30 minutes of replay, no errors, 0 early, 0 late, every fsck clean. The replay fell at most 1.3 s behind at 10 times speed, so the two HDDs can keep up with the eight old volumes and the two young ones that had started. Only those two of the eight young images had begun their writes when the half hour ended. All 16 replaying at once is therefore untested. It has no trigger result: this build has no triggers.

**d01 and d02: the baseline passes** (`results/dyn/d0102-base-20261219T232736Z/slot1/`). The encryption took 113 s and destroyed 907 objects; the `rbd rm` took 1 s and removed 908. All copies (1,814 and 1,816) were there before the windows ended, and the sample of 48 objects per image was restorable from every holder. After the windows none was left, none had gone early, and only the image's untouched objects (117 and 116 of 1,024) still matched. This baseline ran no fsck.

**Every baseline has now passed**, so the dyn build `3992907` goes on the cluster. Order: all pools are created first and age together, then d01/d02, d05 to d09, the report-only scenarios, d03 with eligibility at L, and d03 with eligibility at 0, one after the other.

## 2026-12-20: d01 and d02 pass on the dyn build (`3992907`)

`results/dyn/d0102-20261220T063102Z/`: three runs of each, all pass.
- **Triggers:** on every OSD that holds the image, in all six runs. d01: at most 16.8 s after the client's own writes crossed the threshold. d02: at most 14.7 s after the `rbd rm` began. The bound is 60 s. No other image's group triggered.
- **Extension:** all 1,814 (d01) and 1,816 (d02) copies were still there after the fixed windows and shortly before the incident window ended, and none was left after it. On the baseline none outlived the fixed windows.
- **Contents:** after the fixed windows, all 1,024 objects of every attacked image could be restored from each holder alone, equal to the client's checksums. On the baseline 117 and 116 matched.
- **Lengthen-only:** 0 early releases. Entries of other images went within the bound. Every fsck after the last probe is clean.
- **Ages at the attack:** 3.1 to 7.4 h, against the 2.4 h that the rule requires.
- **The threshold is high on a busy image.** With a background of 0.5 % per w, k = 30 puts it at 16 to 18 % of the image's live bytes within one w (table in each `result.json`, `crossing`). Entries from before the trigger are extended too, so a fast attack loses nothing, but an encryption slower than that in every w would not trigger.

## 2026-12-20: d05 to d09 pass on the dyn build

`results/dyn/small-20261220T063102Z/`. The pools were 9.6 to 13.4 h old at each scenario's start.

**First verdict: d06, d07 and d09 failed one check, `others_released_in_bound`. The fault was in my analysis, and the scans were judged again.** All these runs share one cluster, so the scans also hold the pools of earlier scenarios. Their triggered images are rightly kept until their incident window ends. The late check exempted extended entries only in the scenario's own pools. Every late entry was in an earlier scenario's pool: d05's e5 in d06, d06's e6b in d07, d08's e8 in d09. In d09 there were also its own deleted pools' retired objects, which the item reader skipped. Each of those pools had a stored pool-wide trigger.
Now every pool's stored extensions are exempt from the late check, retired objects included. Extended entries of the scenario's own pools are still judged against their incident window. Each first verdict is kept as `result-first.json`. The baselines were judged again with the same code and still pass.

- **d05:** the 5 stored triggers were unchanged after SIGKILL and restart. For each burst cut by a kill, the counters kept every byte acknowledged 15 s before the kill (in 4 of 5, exactly those). The trigger came 2.4 to 7.6 s after the client's writes crossed the threshold, and none came before a kill. A crash therefore loses up to about 15 s of counted bytes, and that can delay a trigger.
- **d06:** a reset closes the trigger and keeps what was granted. Resetting to the same or a lower value changes nothing, later bursts trigger again, and leaving dynamic mode closes the trigger and keeps what was granted. When root lowered `incident`, that image's entries went, as root asked. A pool whose section was removed kept its extension. A shortening was logged, and nothing went before its fixed-mode expiry.
- **d07:** every OSD reached the 200 MB cap. Granting stopped 0.1 to 6.5 s later, no trigger stayed open, and the later attack triggered with `capped=1` and no grant. Its entries left with the fixed windows. There was one cap warning per OSD.
- **d08:** 103 attempts. Triggers, counters and the options in force were unchanged, and there are no new OSD commands against the baseline. The attempts that returned 0 changed nothing: `ceph config set` only stores a value in the MON, and the locked options ignore it. `ceph daemon` exits 0 even when the OSD answers with an error (ENOENT, or EPERM from the command guard). `rados setomapval` writes ordinary client objects that happen to share the control objects' names. The real ones are in the meta collection.
- **d09:** a pool-wide trigger on every holder. All 3 × 801 retired objects were there after T1 and just before W_inc and matched the client's checksums. None was left after W_inc.

## 2026-12-20: d04, d10 and d11 on the dyn build (report only; the lengthen-only checks pass)

`results/dyn/reports-20261220T063102Z/reports/`. One dynamic pool, 256 MiB images, aged L + L/7 + w before the run. Rates are shares of an image's original data per w (6 min). With k = 30, floor 0.1 %, an image with no history triggers at 3 % per w. Every check passes: no entry left before its fixed-mode expiry, none late, fsck clean on all 6 OSDs.

| image | what was done | OSDs triggered | first trigger (min) |
|---|---|---|---|
| drip15 | 1.5 % per w for one L (d04) | 0 | none |
| drip27 | 2.7 % per w for one L (d04) | 0 | none |
| poison | 2.5 % per w for L, then everything at once (d10) | 6 | 152.1, at the burst |
| ramp | 2.5 % for 13 w, 10 % for 13 w, then everything at once (d10) | 1 | 28.4, before the ramp's second step |
| infl20 | 8 × inflated for one L, then original data overwritten at 20 % per w (d10) | 0 | none |
| infl30 | the same at 30 % per w | 6 | 4.2 |
| infl100 | the same, all at once | 6 | 0.8 |
| copied | deep-copied, copy encrypted, source removed at 0.7 min (d11) | 6 | 0.7 |
| moved | migrated, target encrypted, commit removed the source at 1.4 min (d11) | 6 | 1.4 |
| trimmed | one discard of half the image, at 1.4 min | 6 | 1.4 |
| rotated | 10 × (snapshot, overwrite 0.8 %, remove the previous snapshot), one a minute | 6 | 4.6 |
| copy, target | the young destinations | 0 | none |

- **Drip (d04):** neither drip triggered, as the simulator predicts. Under fixed windows, what they destroyed was gone after T1 (0 objects recoverable).
- **Poisoning (d10):** 2.5 % per w for one L raised the median to about 2 MB per OSD, so the threshold rose to about 75 % of the image. The final full overwrite still crossed it, on all 6 OSDs. The ramp to 10 % per w raised the threshold to about 300 %, and the final burst did not trigger anywhere. So a poisoning has to destroy, for more than half of L, more than 1/k of what the attack will destroy per w. At real scale (L = 3 d, w = 1 h) that is 10 % of the image per hour for 1.5 days, and every byte of it is held by the fixed windows.
- **The one ramp trigger** came on one OSD in the 2.5 % phase: 2,162,688 destroyed against 71,303,168 live is 3.03 %. The rule runs per OSD on that OSD's share, which varies around the image's rate. So the effective threshold of an image with no history is a little below 3 %: 2.5 % crossed on one OSD out of six, 2.7 % (drip27) on none.
- **Inflation (d10, Vlad's point 4):** 8 × inflation held for one L moved the floor to about 24 % of the original data per w. Overwriting it at 20 % per w (all of it in 5 w) went unseen; 30 % triggered within one w. Without inflation the threshold is 3 %. The attacker has to keep the inflated size for one L (3 days at real scale) and write 7 × the image in new data.
- **d11:** the source's group triggered when the source was removed, for both the deep copy and the migration. The young copies triggered nothing and were not extended, as expected: an ineligible group gets only its fixed windows.
- **Two triggers that a normal workload can cause:**
  - **trimmed:** a guest discarding half its image is counted as destroying half the image, and it triggers. A real `fstrim` after a large deletion would do the same. Its effect is a longer hold on the discarded data and one warning, never a shorter one.
  - **rotated:** the compressed schedule made this one fire. Ten rotations in 10 min put about 5 % of the image per w into snapshot trims. At real scale that is a snapshot every 10 min, each changing 0.8 %. Hourly snapshots with 0.8 % change per hour stay under 3 % per w.
- Warnings: one per (OSD, group) triggered. The periodic summary listed the active triggers.

## 2026-12-21: d03 with eligibility at L (144 min) on the dyn build (report only)

`results/dyn/d03-L-20261220T063102Z/d03/`. 9.6 h of replay at ×10, so about 4 trace days. Every check passes: nothing left before its fixed-mode expiry, nothing late, fsck clean on all 6 OSDs. Replay was at most 22 s behind the trace.

| images | with a trigger | when |
|---|---|---|
| old (aged L, idle) | 8 of 8 | 7 within 0.7 to 23 min of the replay's start; v652 on one OSD at 23.7 min, on the other five at 345 min |
| young (created during the run) | 1 of 8 | young652, on all 6 OSDs at 345 min after its creation |

**The old images' result is a fault in my scenario, not a measure of the rule.** `d03.py` aged the old images idle for L, so every one of them had a history of zeros (median 0) on becoming eligible. The first trace hour that overwrote more than 3 % of what an OSD held then triggered, as the rule says it should (every cause shows `median=0`). A real image that has been in use for L has its own workload as its history. Triggers stay active until root clears them, so these 7 early triggers hide whatever the rule would have done later on those images.
**The young images are the fair measure.** Each one's history is its own install write and replay for one L before it became eligible: exactly what an old image with real history would have. 7 of 8 never triggered. **young652** triggered at 345 min, about trace hour 57. There, v652's trace destroys 60 to 66 MB per OSD in one hour against a median of 0.7 to 1.4 MB, which is 40 to 90 times its median. **old652** triggered at the same trace hour on the five OSDs where it hadn't already. So this is a real burst in the trace, and rule (b) flags it, a false trigger in the simulator's sense. 1 of 8 volumes (12 %) can be compared with the simulator's 8 to 9 % of never-attacked volumes, but on 8 volumes and about 2.5 eligible trace days that is only a rough comparison.

I am not re-running the old images with a warm history. It would take another 10 h, and the young images already answer that question. Vlad can ask for it. The comparison run (eligibility 0) started at 04:45 with the same script. Its old images will repeat the idle-history effect. Its young images give the number Vlad asked for.

## 2026-12-21: d03 with eligibility at 0, the comparison run (report only)

`results/dyn/d03-0-20261220T063102Z/d03/`. Same script, volumes and length as the run at L, but with `eligible_after 0`. Every check passes and fsck is clean. Replay was at most 35 s behind.

| images | with a trigger | at L (above) |
|---|---|---|
| old (aged L, idle) | 8 of 8 | 8 of 8 |
| young (created during the run) | **8 of 8** | **1 of 8** |

At eligibility 0 every young image triggered, 7 of them within 0.9 to 20 min of their creation, on 2 to 4 OSDs each, all with `median=0`. Each was the first trace hour that overwrote more than 3 % of an OSD's share, just after the install write. young652 triggered at 166 and 345 min: its first early hours destroyed less than the floor, and the later trigger is the burst seen in the run at L. This is what design §15 (`notes/dyn/design.md:417`) predicted from the code: without a full L of history, the median is 0 and the rule falls back to its floor, which a new image's first ordinary overwrites cross. Eligibility at L brings young images from 8 of 8 to 1 of 8, and that one is a real burst in the trace. As in the run at L, the old images' 8 of 8 is the idle-history effect, not a measure of the rule.

## 2026-12-22: the regression, every pool in fixed mode, passes on the dyn build (`3992907`)

Fresh vstart cluster `d0bead6a` (`notes/dyn/environment.md`), with the evaluation's profile: `rv_epoch_seconds = 600`, `rv_epoch_clock = wall`. Results are in `results/dyn/regression-fixed/`, and the 8fa1b44 baseline runs in `results/dyn/regression-fixed-base-rc-eval/`. `steps.txt` in each lists every attempt.

| step | dyn build | 8fa1b44 | result file (dyn) |
|---|---|---|---|
| unit tests (`*RV*`) | 66 of 66 | 66 of 66 (`results/dyn/unit-tests-8fa1b44.txt`) | `unit-tests.txt` |
| smoke | pass | — | `smoke-20261221T205014Z` |
| r01 | pass | pass | `r01-expiry-20261222T032037.json` |
| r04 | pass | — | `r04-policy-20261221T175906.json` |
| r05 | pass | — | `r05-freeze-20261221T184035.json` |
| r06 ×3 | 3 of 3 | — | `r06-crash-release-20261221T192115.json` |
| o04 ×3 | 3 of 3 | 3 of 3 | `o04-20261222T073036.json` |
| g01 ×3 | 3 of 3 | — | `g01-pool-delete-20261221T212846.json` |

Every batch deep fsck is clean. The earlier failed attempts were harness faults, and each one also failed on 8fa1b44 or was a missing tool:
1. The units read the cluster's `ceph.conf` through `CEPH_CONF` (7 of 66 failed). They now run with `env -u CEPH_CONF`.
2. r01 lacked the `.ow` tool symlinks, so its `set -e` killed it with osd.0 stopped. Every later step then refused.
3. r01's restore and o04's q3 assumed that an epoch starts at E × es on the vault clock. Under `rv_epoch_clock = wall`, epochs start on the wall clock, and records carry vault time, which lags the wall clock by a different amount on each OSD (156 to 1333 s here). 8fa1b44 failed the same way: r01 restored 0 of 21, and o04 q3 passed 0 of 3. `rc_clocks` and `ow_clocks` now compute each OSD's epoch start in vault time (`start_vs`), and the waits use the wall clock (`61b743a`). These scenarios had never run before under wall epochs: the evaluation's P0 ran on the evaluation cluster, with its own tools.
4. My `_start` key then broke o04's `ow_check_epoch` (epoch_fit false while q2 and q3 passed, on both builds). Fixed in `68dca9d`.

Next, automatically:
- the fixed-mode control-state check (`scripts/dyn/fixedstate.sh`): no `rvctl_groups` or `rvctl_triggers` on any OSD, and the stored `rvctl_policy` text byte-identical after 8fa1b44 rewrites it from the same file;
- the pass with a dynamic pool present (`scripts/dyn/regress-dynpool.sh`).

## 2026-12-22: `ceph-patch/dyn/` exported; a clean rebuild reproduces `3992907`

- `ceph-patch/dyn/0001`–`0005` are `git format-patch 8fa1b44..replicavault-dyn`. The README documents them.
- Clean rebuild (`results/dyn/verify-rebuild/`): a fresh shallow clone of v19.2.3 from GitHub (`c92aebb`), then `git am --committer-date-is-author-date` of `rc/*`, `eval/*` and `dyn/*` with the patch author's identity.
  - After rc and eval, HEAD is `8fa1b44` exactly. After dyn, it is `3992907bc0e7` exactly, with tree `08b78bc868cc`, the same as the branch.
  - Fresh `build/` (Debug, `-DWITH_TESTS=ON`, `-DENABLE_GIT_VERSION=OFF`): cmake 18 s; `ninja ceph-osd ceph_test_objectstore ceph-objectstore-tool` 640 s with ccache, rc 0.
  - Unit tests 66 of 66, the same test names as the working build.

**Correction to the d10/d11 entry above (2026-12-20), "rotated":** the entry says that rotation put about 5 % of the image per w "into snapshot trims". Trims never count toward the rule: its signal is del + ow (`src/os/RVGroups.h:66`, **verified**). What triggered was the overwrites, 0.8 % of the image a minute, about 4.8 % per w against the 3 % threshold. On an image with snapshots, those are recorded by reference and counted as `ow`. The conclusion stands: at real scale, hourly snapshots with 0.8 % change per hour stay under 3 % per w, whatever the rotation.

## 2026-12-22: fixed-mode control state passes (`results/dyn/regression-fixed/fixedstate/`)

Every pool was in fixed mode. Each OSD was stopped in turn and its meta collection listed offline (`vault-scan.py --rv-ctl --rv-dyn`). Then 8fa1b44 started on the same stores and the same policy file, and the scan was repeated.
- **No dyn objects:** every OSD holds exactly `rvctl_clock`, `rvctl_counters` and `rvctl_policy`, on both builds. There is no `rvctl_groups` and no `rvctl_triggers`.
- **Stored policy text:** byte-identical on all 6 OSDs (179 bytes) before and after 8fa1b44 rewrote it.
- **8fa1b44's start:** on each OSD, it read the last valid policy that the dyn build stored ("last valid policy read from … rvctl_policy") and logged "compared with the last valid policy". It logged no change line.

Next: the pass with a dynamic pool present (`dynbg`, pool 54) started at 09:30 local.

## 2026-12-22: the regression with a dynamic pool present passes on the dyn build

`results/dyn/regression-dynpool/` (`scripts/dyn/regress-dynpool.sh`).
- **Setup:** pool `dynbg` (id 54) was in dynamic mode (group rbd, incident 4h, cap 10G, the default k, w, L and floor). It held three 256 MiB images under 64 KiB random overwrites, 4 MiB a minute per image, for the whole pass. Its section was in the site base, which every rc scenario merges into its policy. smoke used it too, and o04 and g01 ran with it installed.
- **Every step passes:** units 66 of 66, smoke, r01, r04, r05, r06 3 of 3, o04 3 of 3 (q2 3, q3 3), g01 3 of 3. Every batch deep fsck is clean. About 9.5 h in all.
- **The dynamic pool stayed dynamic:**
  - its section was still in the policy at the end;
  - each OSD's log shows "pool 54 counted per rbd, … 3 groups loaded", with the same `since vt` all through the pass, so not even r04's broken policy files reset its history;
  - no trigger line appeared in the cluster log (none expected: L = 3 d);
  - the 90 replicavault lines are the scenarios' own logged window changes.

The regression clause of the gate is now met in both parts. Next: `scripts/dyn/cost.sh`, then the report.

## 2026-12-23: Phase 4, report written: **STOP, waiting for Vlad**

`results/dyn/DYN_REPORT.md`.
- **Every gate condition of `DYN_CRITERIA.md` is met.**
  - Failing closed on a malformed dynamic section or an unreadable trigger record is unit-tested only.
  - So is the alert rate limit.
- **Cost** (`results/dyn/cost-20261223T010259Z/`): client p50/p99 and IOPS equal in the three configurations (dyn and dynamic, dyn and fixed, 8fa1b44), within noise, on HDDs at about 60 ms per write. The reclaimer loop takes 0.54 / 0.53 / 0.48 s per pass over about 10,000 items per OSD, with a maximum of 3.8 s in a census loop.
- **Found while writing:** the cap is overshot by the trigger that reaches it. In d07, 213 to 342 MB were granted against 200 MB, because a trigger grants its group's backlog over L at once. Granting stops after that, as the criteria require. Report §4.8.
- **"As built" deviations:** report §3, with eligibility after one full L (L = 3 d) first.
- **Recommendation:** keep dynamic mode opt-in and off by default; present it as a never-weaker addition for RBD pools, not as detection of slow or diluted destruction.

Open, for Vlad:
- the simulator rerun at 10-min epochs (decision 7);
- Phase 5, when scheduled;
- optional: d03's old images rerun with a warm history (about 10 h; not recommended);
- nothing is pushed.

## 2026-12-23: Vlad accepted the recommendation, with six corrections before the report is final

The list: cap accounting, overshoot wording, d12 (every image at once), failing closed on the cluster (d13), limits and paper text, eligibility as a deviation from the frozen criteria. No d03 rerun.

**Cap accounting: confirmed and fixed** (Ceph `1c85a27`, `ceph-patch/dyn/0006`).
- **The bug:** `granted_bytes` summed every counter bucket back to trigger − L, including entries already released at their fixed windows. The new unit test failed on the old code: it counted 11,534,336 bytes where at most about 8.9 MB could still be held, and closed the trigger under a 10 MB cap (`results/dyn/cap-accounting/unit-test-before-fix.txt`).
- **The fix:** each complete reclaim pass notes the oldest vault time from which something is still held; a new trigger records it as `held=<vt>` and counts nothing older. What gets extended is unchanged.
- **After a restart,** a trigger that fires before the first complete pass counts its whole history: too much, never too little.
- **Going back:** the earlier dyn build `3992907` cannot read a trigger record with `held=`, and would hold that whole pool.

**Fixed-mode regression on `1c85a27`: pass** (`results/dyn/regression-fixed-0006/`). Units 68 of 68, smoke, r01, r04, r05, r06 3 of 3, o04 3 of 3, g01 3 of 3; every batch deep fsck clean. About 10.5 h. The full unit output is gzipped; `unit-tests.txt` holds the test lines.

**d12's expectation** was committed before any run (`notes/dyn/d12-expectation.md`).

Running now: the baselines of d13 and d12 on 8fa1b44, at 60 s epochs. Then d13, d12 and d07 on `1c85a27`.

**Phase 5** has Vlad's go once the report is final, if there are no questions. There are: when the evaluation cluster is free, both experiments' expiry, and access. The protocol draft is `notes/dyn/phase5-protocol.md`. No evaluation node has been contacted.

## 2026-12-23: baselines on 8fa1b44, d12 as expected, d13's first attempt failed on a script fault

- **d12** (`results/dyn/d12-base-20261223T125705Z/`): all 12 images encrypted at once in 600 s. After the fixed windows, **no object of any image is restorable** (fully 0, partly 0, not 12), as the expectation says. Every check passes.
- **d13** (`results/dyn/d13-base-20261223T125705Z/`), FAIL on two checks: every OSD rejects the malformed file, and logs it to the cluster log. The checks on the disk passed: nothing was released under the malformed file, and everything went under the valid one.
  - **Cause: the script looked once, 75 s after the install.** Every OSD did reject the file ("line 10: windows needs three durations …; releasing nothing (fail closed)" in the cluster log), but 170 to 244 s after it. The loop checks the policy every 30 s, though not while a reclaim pass runs (8fa1b44 `src/osd/OSD.cc:5553-5633`, **verified**). The OSDs were probably still releasing the regression's backlog (**inferred**).
  - **Fix:** d13 now waits, up to 900 s, until each OSD has logged that file's own error. The baseline is rerun; the failed attempt is kept.
- **What this means in both modes:** a policy change by root, a malformed file included, takes effect only after the running pass ends. A pass uses the policy read before it.

**d13's baseline, rerun: PASS** (`results/dyn/d13-base-20261223T144339Z/`). Every OSD rejected the malformed file, set `rv_policy_state` to 1 and logged it to the cluster log within 40 s, now that no backlog was being released. Nothing went under it, everything went under the valid file, fsck clean.

Started at 09:30 on `1c85a27`: d13, d12 and d07, about 13 h. Vlad has not yet said whether an unreadable trigger record should also raise a cluster-log warning, so the build is unchanged; d13 records where the error appears.

## 2026-12-23, evening: d13, d12 and d07 on `1c85a27`

- **d12, as expected** (`results/dyn/d12-20261223T152918Z/`). (a) Cap above the total: 12 of 12 images fully restorable in all 3 runs, from both holders. (b) Cap at a third: 12 of 12 partly in all 3 runs, 42 to 48 % of the objects, none whole, none lost. Off the expectation: the trigger times, 43 to 254 s instead of 90 to 200 s. Each OSD kept up to 35 % more than its cap, because the running epoch stays covered. The sizing rule is in report §4.9.
- **d13 passes, after a correction to its judge** (`results/dyn/d13-20261223T152918Z/`).
  - Malformed sections: rejected by all OSDs within 15 s, nothing released. A garbage trigger value holds its pool, a garbage key every pool, on that OSD only. Everything goes once repaired.
  - The first verdict was FAIL on `bad_key_holds_every_pool`: image g/x2 has no object on osd.1, and the check needed at least one. osd.1 held 9 of 9, 27 of 27 and 18 of 18. The check now needs entries per pool, not per image. The first verdict is `result-first-judge.json`.
  - **Gap:** an unreadable record is reported only in the OSD's own log, not in the cluster log. Whether to add it is Vlad's decision; asked, not answered.
- **d07: the scenario's precondition failed on osd.5, no behavior check did** (`results/dyn/d07-0006-20261223T152918Z/`). The random PG placement gave osd.5 205.5 MB of the first four images, against the cap of 209.7 MB. Being repeated on a pool where every OSD holds at least 1.1 times the cap (`small.py setup --fit-cap`, checked right after the fill). Both runs stay.
- Running tonight: the d07 rerun, and the clean rebuild from all 30 patches while its pool ages.

- **Clean rebuild: exact.** v19.2.3 from GitHub plus all 30 patches gives `1c85a27`, tree `da3236687412`; 68 of 68 unit tests (`results/dyn/verify-rebuild/verify-1c85a27.log`).

## 2026-12-24: d07 passes on `1c85a27`; report final, **STOP, waiting for Vlad**

- **d07, second run: every check passes** (`results/dyn/d07-0006-20261224T035243Z/`). Warning at 218 to 285 MB granted against 210 MB; granting stopped 3.7 to 9.8 s after the cap was crossed; the later attack got only its fixed windows on all six OSDs.
- **`results/dyn/DYN_REPORT.md` has all six corrections.** One gate detail is open: an unreadable trigger record is reported only in the OSD's own log.
- **Open, for Vlad:** the cluster-log warning for that case; both experiments' expiry (2026-12-25); the evaluation cluster's slot and access for Phase 5. Nothing is pushed since `6935f7a`. No evaluation node has been contacted.

## 2026-12-24, evening: d05, d06 and d07b pass on `1c85a27`, **STOP, waiting for Vlad**

- **The request** (from the simulation session) was to test its own patch 0006, `304f7d0`. This node was already at `1c85a27`, and `7b470def` is on no remote branch. Vlad's decision: keep `1c85a27`; run d05, d06 and a new d07b on it. The smoke run was skipped: it passed on this build in the regression.
- **Leftover pools** of finished scenarios were set to fixed windows for the baseline (8fa1b44 rejects dynamic keys). None was deleted. Nothing else was writing.
- **d07b** (expectation `notes/dyn/d07b-expectation.md`, committed first; baseline `results/dyn/d07b-base-20261224T193455Z` passes; run `results/dyn/d07b-20261224T202656Z`): on osd.0 the old count was over the cap, the new one was not, and the later attack's data was kept and restored. The count was 0.5 to 1.0 % above what the disk held. First verdict FAIL by a script fault, corrected; both verdicts kept.
- **d05 and d06** (`results/dyn/small-20261224T202656Z`): pass. `held=` survives SIGKILL byte for byte (5 of 5) and is unchanged by a reset (6 of 6).
- **`1c85a27` can replace `3992907`.** Report §9 has the tables and what is still untested.
- **Open, for Vlad:** pushing `dyn` (nothing is pushed since `6935f7a`); the cluster-log warning for unreadable trigger records; both experiments' expiry (2026-12-25); Phase 5's slot and access.

## 2026-12-26: patch 0007 (warning for unreadable trigger records): d13 passes; the regression got stuck and is not done

- **Build:** `3b5dd4b`, patch `dyn/0007`. What is released does not change.
- **d13 passes, 14 of 14 checks** (`results/dyn/d13-20261225T033306Z/`), with the two new ones: the warning is in the cluster log and names the right pool, once per OSD start.
- **Regression `fixed-0007`: unit tests 68 of 68 and smoke pass; r01 never finished; r04, r05, r06, o04 and g01 did not run.** r01 computed a wait of 16,198,306,823 s and slept from 01:21 on 2026-12-25 until I stopped it on 2026-12-26, about 42 h. Nobody was notified, because nothing had ended.
- **Cause: the test setup, not the build.** d13 used 60 s epochs, and the cluster then went back to 600 s for the regression. Epoch numbers never go back (`BlueStore.cc:19515-19521`), so they continued from 29,967,141, where wall time / 600 is 2,996,972. r01's helper computes an epoch's end as (number + 1) x 600 s. For example, osd.4 at the start of the wait: epoch 29,967,152, `epoch_min` 29,967,151. The regression on `1c85a27` ran before this cluster ever had 60 s epochs, so it is not affected.
- **Also after such a change:** the OSDs' epochs no longer share wall-clock boundaries; each runs 600 s from its own start. It applies to any cluster whose epoch length is raised again, so **don't shorten the epochs on the evaluation cluster and set them back.**
- **Safeguards:** `regress.sh` checks every OSD's epoch number first and refuses; both wait helpers stop on a wait over four epochs. Both were tested on this cluster and trip.
- **Next:** the regression needs a fresh cluster on the same partitions, which destroys all 64 pools (62 from finished tests, `.mgr` and `rvtest`). Vlad: yes.
- **Fresh cluster `99106ec8`,** made with `make-cluster.sh`; the old one is archived in `/data/dyn-p4/`. All six OSDs run `3b5dd4b`, with epoch numbers equal to wall time / 600. The full regression started at 20:30 as `regression-fixed-0007-fresh`.

## 2026-12-27: the regression passes on `3b5dd4b`; report §10, **STOP, waiting for Vlad**

- **All eight steps pass on the fresh cluster** (`results/dyn/regression-fixed-0007-fresh/`): 68 of 68 unit tests, smoke, r01, r04, r05, r06, o04 and g01 3 of 3 each, every deep fsck clean. It took 6 h 41 min.
- **`3b5dd4b` is the build to use,** and the one for Phase 5. Every gate condition is met. The report says so at the top, in §8 and in the new §10.
- **State of the node:** cluster `99106ec8` runs `3b5dd4b` with 600 s epochs, HEALTH_OK, nothing running.
- **Open, for Vlad:** pushing `dyn`; Phase 5: whether the evaluation cluster is extended to 2026-12-31, a slot of about 19 h, and who runs it. No evaluation node has been contacted.

## 2026-12-27, evening: a separate cluster for Phase 5, surveyed; **waiting for Vlad's go**

- Vlad set up experiment `vlad777-332410` (six c220g2, until 2027-01-03 22:11) for Phase 5 and added a key made for it (`~/.ssh/id_ed25519_rvdyn_phase5` on this node). It has to be removed there when Phase 5 is done.
- All six nodes were inspected read-only and fit. Nothing was changed on them. Plan and disks: `notes/dyn/phase5-protocol.md`.

## 2026-12-28 — Phase 5: builds, SSDs and trial runs done; measurement started

- New cluster `vlad777-332410`: `rc-eval` = `8fa1b44`, units 45/45; `dyn` = `3b5dd4b`, units 68/68 (release builds). Both on node1–node4, hashes equal to node0's.
- SSD preconditioning: stable on all four after 5 legs, 40.0–43.0 k random-write IOPS in the last leg.
- Trial runs (`/build/p5/smoke` on node0, not results): `overhead.py` rc and dynD, `census.py`: complete, deep fsck clean. Faults they found in my drivers are listed in `phase5-protocol.md`; each stopped its run, except the log record, which would have failed a full dynD leg.
- Started: `overhead.py legs`, then `census.py` (`/build/p5/results` on node0). d01 after that.

### 2026-12-28, 07:30 — six overhead legs done; the reclaimer's passes slow clients on `8fa1b44` too

- Six legs complete, every deep fsck clean. dynD against rc, median ratio and bootstrap 95 %: random write 1.00 [0.79, 1.27], 70/30 mix 1.04 [0.92, 1.15], delete 1.08 [0.87, 1.36]. No cost seen, but the resolution is only about 25 %.
- **Finding, not about dynamic mode.** Every pass reads every entry of the vault: `collection_list`, `getattrs`, `stat` (`src/os/RVReclaim.cc:135`, `scan_meta`) (**verified**). On config B with 4 KiB random writes over a 100 GiB image, from round 2 on, an OSD spends 40 to 100 % of the time in passes, up to 2 min each, although nothing is due (reclaimer thread CPU, 1 s samples). In the census attempt, on one cluster, random writes ran at 7.2 k to 7.3 k IOPS with no pass and 3.3 k to 5.3 k with passes. That passes are the cause is **inferred** until legs 7 to 10 (same build, no periodic pass). It would be part of E2's rv-full numbers; whether it is as large on config A is not known.
- The cost grows with the vault, so with longer windows (`notes/dyn/design.md`, "The real cost is indirect").
- Census attempt 1 stopped on a race in my driver; kept, repeated in full. See `phase5-protocol.md`.

### 2026-12-28, 14:30 — the passes' cost confirmed; census at 1 M objects done

- Legs 7 to 10 (no periodic pass), all fscks clean. `8fa1b44` with periodic passes against without, 10 runs each, throughput ratio [bootstrap 95 %]: random write 0.62 [0.53, 0.86], mix 0.83 [0.75, 0.91], delete 0.69 [0.59, 0.80]; random-write p99 26.4 ms against 12.0 ms. Same build, policy and PG layout; only `rv_reclaim_interval` differs. The two groups of legs ran one after the other, not interleaved.
- dynDNP against rcNP: random write 0.99 [0.77, 1.28], mix 0.99 [0.91, 1.09], delete 1.00 [0.97, 1.04]. The two legs of one system agree within 2 %. The random-write interval stays wide because a run's speed depends on its round (fresh vault, place in the epoch), not because the legs differ.
- Census at 1 M objects (5 rounds, all covered, reclaimer idle in every comparison run): 228 to 283 s per OSD, client IOPS census/none median 0.99.
- Census at 4 M: stopped in round 4, entries fell due after 2 h and their release kept the reclaimer busy; round 3's comparison run was already disturbed on one OSD. Kept as `census-attempt2`; the 4 M part is repeated with 24 h windows.
- d01 trial run started.

## 2026-12-28, 18:55 — d01 trial failed by its own settings; real run started

- The trial's policy had `history` = 12 x `w`; the parser wants at least 24 (`src/os/RVPolicy.cc:472`, verified). Every OSD refused it and released nothing (fail closed, as designed), so no trigger and no release: three checks failed on all three images. Nothing left early, all restores exact, deep fsck clean on four OSDs. Record: `results/dyn/phase5/d01-trial/`.
- The trial tested the attack, probes, restores and judge, **not** triggers or releases. The real run (4 h / 10 min = 24) is valid; the driver now stops if an OSD refuses the policy or counts no pool.
- The probe before the end of the incident window starts 60 min ahead instead of 15 (protocol, same date).
- Old OSD logs on node1 to node4 compressed, none deleted.
- Started: real d01, then the census at 4 M objects.

## 2026-12-28, evening — simulator figures in DYN_REPORT.md corrected (text only)

- Asked for by the simulation session, which says Vlad agreed there. Decision 7 is closed: `sim/SIM_REPORT.md` §6.4 (`origin/sim`, `8ce1540b`) has 10-min epochs and one judgment per OSD. The 60-min figures (82–98 % caught, 8–9 % extended) are replaced in §5, §7 and §8. No code, script, result or criterion changed.
- Left as they were: the dilution figures in §6 of the report, which were not rerun and are now labelled so in §5.

## 2026-12-29, 04:52 — Phase 5 d01: passed on all three images

- `results/dyn/phase5/d01/` (release build `3b5dd4b`, four hosts, w 10 min, L 4 h, windows 1 h, incident 4 h, 600 s epochs). Every check passed on the three images; nothing early, nothing late over all pools; deep fsck clean on four OSDs.
- Each attack rewrote one 4 GiB image in 42 to 43 s. The image triggered on all four OSDs 0.4 to 9.5 s after the client's writes crossed the threshold; none of the other 33 images did.
- After the fixed windows all 1,814 copies were there and each image restored exactly from either holder alone. After the incident window none was left.
- Scaled time, and three images on one cluster, not three independent runs. The census at 4 M objects is running.

## 2026-12-29, 08:30 — census at 4 M objects done; a control added

- `results/dyn/phase5/census4m/`: five rounds, every census covered its load, deep fsck clean. 991 to 1,229 s per OSD for 1.8 to 2.2 M objects (about 1,800/s, so the throttle sets the time); 76 to 125 s of CPU in the reclaimer thread.
- Client against its comparison run: 1.06, 0.89, 0.52, 0.99, 0.76. The two low ones are both the third load in a row, and no third load ran without a census, so this can't be attributed yet. Control running (`census_ctl.py`, protocol of the same date), about 2.5 h.

## 2026-12-29, 12:30 — Phase 5 done: DYN_REPORT.md §11. STOP

- Control for the census at 4 M objects (`results/dyn/phase5/census-control/`, deep fsck clean): third loads without a census 1.06, 1.03, 1.02 of the first load of their block, with one 1.00 and 1.00. It reproduces neither explanation, so census4m's rounds 3 and 5 (0.52, 0.76) stay unexplained and are reported so.
- Report: §11 (overhead, passes, census, d01, limits, paper text); §8's open item 2 closed, item 3 added.
- **For Vlad to decide:** whether the reclaimer should skip entries that are not due yet. It changes fixed mode and the evaluated build. Until then the cost is only reported.
- Phase 5 cluster: idle, census cluster still deployed (fsid `b43a3604-5b79-44b2-bfe8-c27c1dbaa62d`). Still there: the `dyn-phase5` key on its nodes and node0's root key on node1 to node4.

## 2026-12-29, afternoon — design note on the reclaimer's pass cost. STOP

- `notes/dyn/reclaimer-pass-design.md`, asked for by Vlad. No code. Three faults: passes with nothing due (all that Phase 5 measured), a full rescan after every 10,000 releases, and passes back to back while single entries fall due.
- Proposed: skip a pass when nothing can be due; finish a release list without rescanning. Cheaper scans only if a measurement asks for them.
- Corrected: a run with passes off would not show what E2 pays, because due entries start passes whatever the interval. E2's existing OSD logs are the better source.

## 2026-12-29 — the evaluation session's answer on passes

- E2's logs show a large release backlog on config A (up to 1.09 M entries due on one OSD), set by the throttle, not by rescans. Client cost of passes there is small. Design note §8.
- Recommendation changed: step 1 only, decided before the evaluation's config B; config A stays as measured. Waiting for Vlad.

## 2026-12-29 — step 1 approved by Vlad; criteria drafted. STOP for review

- `notes/dyn/rp-criteria-draft.md`: a startup option, off by default, on a new branch from `8fa1b44`. To be frozen as `RP_CRITERIA.md` after Vlad's review, before any code.

## 2026-12-29, 23:30 — step 1 not approved; pass cost measured, design and criteria revised. STOP

- Vlad's review: measure first; reading names first is the main fix if listing is cheap; option off by default on `3b5dd4b`; throttle sweep; new gate. This replaces the entry above.
- **Measured** (`results/dyn/phase5/passcost/`, `passcost-t1m/`; plan committed before the runs): at 1.22 M entries, listing 2.8 s of a 24.1 s scan (12 %), `getattrs` 20 s, `stat` 0.3 s; at 2.18 M, 5.0 of 62.4 s. Records of 128 or 512 extents cost the same to read as deletes. Retired objects 14 µs each, 13 s per pass at about 0.9 M per OSD. By the rule fixed before, listing is cheap. Deep fsck clean after both runs.
- Stage T1m was run twice: the first time, part of the collections were not marked retired yet. Both results are kept.
- `notes/dyn/names-first-design.md` (new), `notes/dyn/rp-criteria-draft.md` (draft 2, not frozen). No code.
- **For Vlad:** approve design and criteria; "release nothing" per object or per pass; the 10 % condition with 1 M standing entries plus a 20-min stream; this node (expires 2026-12-31) or node5 for vstart.
- Phase 5 cluster idle: fsid `0dac68ee-…`; pools `ret100k`, `ret1m` (made for this) deleted, the census cluster torn down. `bpftrace` installed on node1 to node4. Keys as before.

## 2026-12-30 — design and criteria approved with eight changes; RP_CRITERIA.md frozen; code starts

- The changes are in `RP_CRITERIA.md` and in §8 of `names-first-design.md`. None conflicts with the design. One gate line had to follow from change 1: `make_entry` in the existing tests writes unparsable names, so with the option on it writes real ones.
- This node's experiment is extended to 2027-01-07 16:44 (`geni-get status`); no move to node5.

## 2026-12-30, 14:00 — the code is written, unit tests pass; vstart scenarios running

- Ceph `replicavault-rp`, `ed3af82` on `3b5dd4b` (`ceph-patch/rp/`). Changed: `RVReclaim.{h,cc}`, the reclaimer loop in `OSD.cc`, one option, tests. Nothing else.
- The 68 existing tests pass with the option off and on. 12 new tests pass (`results/dyn/rp/unit/`), each with a deep fsck. 240 random stores, 2,501 names passes: nothing that `3b5dd4b`'s pass would not have released.
- Ten planted bugs, all caught. One ("memory not freed") was missed at first; the test was extended and then caught it.
- Two things in `RP_CRITERIA.md` are not worded exactly right. (1) Three test helpers write names no build writes, not one: `make_entry`, and `entry` and `record` of the dynamic tests. With the option on all three write real names; no check changed. (2) `T1 < T2` is refused by the policy parser, so that case is tested below the parser.
- The "not before" memory takes about 43 bytes per entry, 43 MB per million; only entries that look due and are held are in it.

## 2026-12-30 17:45 — rp02 with the option off; the sweep's smoke run

- vstart, option off: **rp02 PASS** (131 min; 59,325 overwrites and 59,325 deletes under kills and restarts; nothing early, everything released within the bound, fsck clean). rp03 is running.
- Phase 5 cluster, `sweep.py a --smoke`: the driver works, but its **control runs differ from each other**: up to 1.8 times in p99 (23.7 ms, then 8.5 ms), with release frozen in both. So the noise is not caused by releasing. The smoke run uses 45 s windows and a 5 GB image; the real one 285 s and 100 GB. No smoke number is used for the selection.
- Added `sweep.py aa`: control runs only, at the real size and with the full backlog, twelve windows of 5 min, with the slowest operation of each second. It shows whether the 10 % rule for controls can be met as designed. The criteria stay as they are.

## 2026-12-30 18:40 — the sweep driver was wrong in three ways; found by its smoke runs, fixed before any real run

(The previous entry was written at 17:29, not 17:45.)

- **Creating an object writes a creation record** (`existed0=0`; `BlueStore.cc:18854-18864`, verified), and a record is held until two epochs are over (`RVReclaim.cc`, `note_ready`, `order + 2 x epoch_seconds`, verified). It also holds a younger delete of the same object. The stream of part B deleted objects made in the same epoch, so nothing was released until 18:10:00, exactly the epoch start + 2 x 600 s, on all four OSDs. That is `8fa1b44`'s rule, not a delay of the new code. That these items were creation records is **inferred** from the time and the item count (235,080 released by the end of the trace, only 206,258 of them deletes); not read from the disk. Now objects are made with `rv_overwrite_retention = false`, then it is switched on again.
- **The records of A's backlog fell due 20 min after a fill, but the driver waited 5½ min;** and since the most overdue goes first, all deletes would have been released before any record. Now each object is overwritten, then deleted: its record and its deleted state fall due together, so half of the items released at any time are overwrite records.
- **The boundedness rule of B can't be decided from 10 min.** A pass lasts up to 5½ min, so what is due is a saw-tooth. In a simulation of the pass loop (`scripts/dyn/p5/sim_backlog.py`, `results/dyn/rp/sweep-design/sim_backlog.txt`), at 80 % of what can be released, with 4 to 8 windows, the frozen rule sees a growth of 0.4 to 11 % (limit 1 %). RP_CRITERIA.md isn't changed; its verdict is reported. **A second verdict, fixed now, before any data:** eight windows per level; bounded if the growth, fitted over the last four windows, is under 5 % of the destruction rate. In the simulation it is right for 60 to 110 % at every setting and phase; at 80 and 90 % it stays at most 3.9 %, so the margin is small.
- Smoke runs so far are void as measurements. New ones are queued after the control-only run.

## 2026-12-30 18:51 — rp03 with the option off: first verdict fail, the check was wrong; pass on the same scans

- First verdict (`results/dyn/rp/off/rp03/result-first.json`): `nothing_early` failed at the scan s2. rp03 unfreezes a pool, lets it drain for 65 s and freezes it again; `rcexpiry.py` judges by the policy in force at the scan (`scripts/rcexpiry.py:22,180`), "frozen", so every release of the drain counted as early. (The count shown, 120, is the length of lists cut at 20 per OSD.)
- Now the releases before s2 are judged by the policy of the drain (policy-5), and nothing may be released before the first policy change (new check, from the trace). Same scans, second verdict: **pass**: 0 early, 0 late, 116,018 released, fsck clean. The option-on run uses the corrected script.
- **The freeze delay of today's code, measured:** after the pool was frozen, the pass went on for 274 to 290 s and released 50,550 more items on the six OSDs. A pass reads the policy only at its start. With the option on it must stop within 33 s.

## 2026-12-30 21:03 — vstart baseline done; how noisy the sweep's control runs are

- **Option off, vstart: rp01, rp02, rp04 pass; rp03 passes on the second verdict** (previous entry). The option-on runs have begun.
- **Control-only run** (`results/dyn/rp/sweep-design/aa/`; release frozen throughout, 1.1 to 1.2 M items per OSD, 100 GB image, 70 % load, twelve windows of 5 min). p99 in ms: write 47.4, 54.3, 58.5, 50.1, 59.0, 53.7; mix 26.9, 27.4, 30.0, 32.4, 27.9, 32.1. No pattern with the position in the epoch.
  - Two controls one window apart, as in a round, differ by more than 10 % in **3 of 8 pairs** (23, 12, 18 %). If that held, 14 % of the rounds would stay over after the repeat, and a setting would have all six of its rounds resolved with a chance of about **40 %**. (From 8 overlapping pairs: a rough estimate.)
  - Taking the middle window as if it were a release run gives "ratios" of 0.85 to 1.14 **with nothing released**; 3 of 8 are above 1.10.
  - So the frozen rule tends to leave settings unresolved, or to reject them for noise. The noise works both ways: it could also hide a real cost slightly above 1.10. RP_CRITERIA.md is unchanged; put to Vlad before any data: five rounds, and one dropped round per workload allowed.

## 2026-12-30 21:35 — amendment 1 approved; rp01 with the option on passes

- Vlad approved five rounds in part A, one dropped round per workload allowed: `notes/dyn/rp-criteria-amendment-1.md`. The driver does it, and also reports the frozen rule's verdict on the first three rounds.
- **rp01, option on: PASS** (70 min; 88,006 released, 0 early, 0 late; names passes read no attributes before anything was due; rv-early ok; fsck clean).

## 2026-12-30 23:53 — rp02 with the option on: first verdict FAIL, the check was wrong, second verdict PASS

First verdict (kept, `results/dyn/rp/on/rp02/result-first.json`): `released_in_bound` failed, 29 items of 7 objects on osd.4 at scan s3 (the
sample says 20: `rcexpiry.py` prints at most 20). Everything else passed: 0 early, all gone at the end, six deep fscks clean.

- **Cause.** Older entries of the same 7 objects held these items (chain rule) until vault time …8312 or …8372. The scan was taken at …8598,
  while a pass was releasing, oldest first: the older entries were gone already, the younger ones next in line. `rcexpiry.py` computes due times
  from the second scan alone, so it did not see what had held them, and called them due since their own window.
- **Evidence.** For all 7 objects, scan s2 has the older entries, and gives the items due at …8312 or …8372: at most 286 s before s3.
- **Correction** (`rp.py`, `late_over_both`): the chain rule over what is in either scan, only where both scans have the same policy, and only for the
  late check. `rcexpiry.py` and the early check are unchanged. It still catches lateness: with the bound set to 285 s it reports 14 items, to 200 s 877.
- **Longest overdue** at any scan of rp02: 317 s with the option on, 91 s with it off (bound: 600 s). Passes are further apart with the option on,
  and the OSDs are restarted during the run; how much each adds was not separated.

## 2026-12-31 02:57 — rp01 to rp04 pass with the option on; the sweep has started

| | option off | option on |
|---|---|---|
| rp01 | pass, 88,004 released | pass, 88,006 released |
| rp02 | pass, 234,709 | pass on the second verdict, 241,794 |
| rp03 | pass on the second verdict, 116,018 | pass, 116,016 |
| rp04 | pass, 15,611 | pass, 14,107 |

0 early and 0 late in all eight; every deep fsck clean. Both second verdicts are on the same scans as the first, whose result is in
`result-first.json`; the check was wrong each time (entries of 2026-12-30 18:51 and 23:53). "Released" counts what one scan has and the next has not.

- **Freeze during a drain (rp03):** the last release came at most 27.9 s after the freeze with the option on (limit 33 s), and 2,820 more items went
  on six OSDs. With the option off: 274 to 290 s, 50,550 items.
- **Smoke runs** of the amended drivers (a, b, share) and of two new overhead legs: all finished, fsck clean. They test the drivers only.
- **Started 02:57:** `sweep.py a`, then `sweep.py b` on the Phase 5 cluster; rp05 and rp06 on vstart, option off, then on.

## 2026-12-31 05:55 — rp05 and rp06 with the option off; the sweep stopped after three triples

- **rp05 (off): PASS**, 58 min.
- **rp06 (off): first verdict FAIL (`all_retired`), second PASS.** The check counted every vault item of the dropped pool (260,010) against 3 x 52,000. The pool had 52,002 objects (`rbd pool init` makes `rbd_info` and `rbd_trash`), each with exactly three retired copies (156,006); the other 104,004 items are creation records. The check now wants three retired copies, on three OSDs, of each of the 52,000 names. First verdict in `off/rp06/result-first.json`. The mixed count had also set the bound to 3,600 s; retired objects alone (at most 30,077) would give 2,400 s, and the last release came at most 1,582 s after the first marker fell due.
- **Sweep part A stopped at 05:53, three triples kept in `results/dyn/rp/sweep-a-stopped/`.** p99 while releasing was 0.50 to 0.58 of the controls'. Two findings:
  1. *The controls contain about five listings of 1.6 M names per OSD (5 to 9 % of the time); the release run starts right after a full pass and then has almost none.* The control-only run shows the slowest operation of each second going from about 15 ms to 100 to 200 ms in recurring blocks of 8 to 9 s. So listing may cost clients latency, and the ratio would then hide the cost of releasing. Not shown yet: `listcost.py` compares no pass, listing only and releasing.
  2. A race in the driver: it took the time of a policy change after the last host had the file, so a pass that the first host began meanwhile didn't count; it would have failed after 30 min. Fixed.
- A first idea, that the epoch change fell into the controls only, is refuted by the start times.

## 2026-12-31 07:50 — listing the vault slows clients; rp05 with the option on passes

- **rp05 (on): PASS**, 59 min.
- **Cost of a listing** (`results/dyn/rp/listcost/`; Phase 5 cluster, 1.2 to 1.5 M held entries per OSD, 5-min runs at 70 % of the highest rate, two runs per state in the order none, listing, release, listing, release, none). p99 in ms, both runs:

  | | write | mix |
  |---|---|---|
  | no pass (option off, interval a day) | 9.6, 9.0 | 10.0, 9.5 |
  | listing only (the sweep's control) | 52.7, 46.9 | 32.4, 33.2 |
  | releasing at 0.1 s | 27.7, 25.0 | 14.2, 13.7 |

  Operations/s are within 3 % throughout. The slowest operation of each second is 118 to 134 ms in seconds with a listing, 12 to 18 ms in the others. Listing took 6 to 7 % of the time, so the 10 % limit on the scanning share doesn't bound what clients see.
- **For sweep A:** its ratio takes the listing-only state as the reference and hides both the listing and part of the cost of releasing. Against no pass, 0.1 s costs 2.8 times the write p99.
- **Where writes wait** (`results/dyn/rp/lockwait/`): practically every wait of 2 ms and more for an exclusive rwlock is on one lock per OSD; median 6 to 8 ms during a listing, 2.3 ms at other times. Inferred, not shown by the trace: it is the meta collection's lock, taken shared for each page of 1,024 names (`BlueStore.cc:13484`, `RVReclaim.cc:1035-1042`, verified) and exclusively by writes that touch an overwrite record (`BlueStore.cc:18929`, `19046`, `19290`, `19359`, verified). The driver's own "on_that_lock" figure is 0 because it picked the lock the reclaimer takes most often; `by-lock.txt` has the comparison by address.
- **Running:** a prototype, not committed to any Ceph branch, with smaller pages and pauses between them (`listpause.py`).

## 2026-12-31 08:45 — rp06 with the option on: release right, one check failed

- 0 early, 0 late, all released at most 1,486 s after the first marker fell due (bound 3,000 s), fscks clean. **Verdict FAIL: `not_listed_before_due`.**
- The four reads that failed it (2 to 5 getattrs, 3 to 6 stats, on OSDs that released one item each) belong to creation records, which fall due about 250 s before the markers: releasing one reads its whole hash group, the retired copy included, as the design wants. Passes that released nothing before then read nothing. The check took any `stat` for a listing of a retired collection.
- Not judged again from the same data. `rp06n` repeats the scenario with the option on and without creation records; queued after the dynamic scenarios.

## 2026-12-31 10:00 — amendment 2 approved; paced listing built and tested

- Vlad approved the four points of `rp-listing-proposal.md` with nine conditions: `rp-criteria-amendment-2.md`, committed before any new sweep data. The three stopped triples are evidence only.
- `replicavault-rp` `6ab339f` (on `ed3af82`), not pushed. 83 unit tests pass with the option off and on; 15 of 15 planted bugs caught, five of them new (`results/dyn/rp/unit2/`). The pacing test found that group reads could list another page before the pause; fixed.
- **Prototype repeated** (`listpause2/`, 128 names, 5 ms): first repeat 13.3 ms write, 9.6 ms mix; limits 14.0 and 14.7. A second repeat is running.
- **Option off, first run** (`listcost-off/`): 35.4 ms write, 16.3 ms mix, scans of 66 to 286 s.
- The dynamic scenarios on `ed3af82` were stopped at 09:42, during the images' aging, without a result. rp01 to rp03 run on the new build. The cluster has room for no more pools after these (750 to 810 placement groups per OSD of 1,000).
- **vstart cluster:** Vlad approved (2026-12-31) deleting `99106ec8` with all its pools after rp03, and its replacement before the regression. After rp03: fresh cluster, 60 s epochs, option on: rp04 to rp06, `rp06n`, the dynamic scenarios. Then another, 600 s epochs, for the regression with the option off and on.

## 2026-12-31 10:15 — the prototype's repeat misses the limit; sweep A not started

- `listpause2/`, 128 names, 5 ms: writes **13.3 and 14.5 ms** (limit 14.0), mix 9.6 and 11.3 ms (limit 14.7). The second write run is 1.56 times no-pass. Amendment 2's condition is not met: stopped, and shown to Vlad.
- Not clear that listing is the reason: in the 13.3 ms run the seconds without any listing were the slower ones (median worst operation 21 ms, against 12 to 16 ms with one). The no-pass runs are three hours older. `listpair.py` now interleaves no pass and paced listing on writes, with 5 and 10 ms.
- **Option off, repeated:** 36.4 ms write, 16.3 ms mix (first run 35.4, 16.3). Summary for the evaluation: `results/dyn/rp/listcost-off2/README.md`. The scan shares of these runs are lower bounds: a scan is recorded only when it ends. The scanning-share driver now waits for the scans that run at the end of its window.

## 2026-12-31 11:45 — the interleaved comparison restarted; a fault in two drivers

- `listpair.py` stopped at 11:32 without a result: it waited an hour for the pass at start. That pass runs with the option off too (`OSD.cc:5657` and `5782`, `next_pass` starts at 0, verified), but the tracer was attached only after the last OSD was back, about 5 min after the first had started, and does not record a pass that has begun. Now the tracer keeps running across restarts, and every block waits for a pass that began after its OSD's own start. Restarted at 11:42.
- `sweep.py`'s `nopass()` had the same fault and would have stopped sweep A at its first no-pass run. Fixed in `setting()`; to be smoke-tested on the new build before the sweep.
- **Earlier no-pass runs** (`listcost/`, 9.6, 9.0, 10.0, 9.5 ms) waited only 150 s after the restarts, and a pass at start would not have been recorded. The slowest operation per second gives no sign of one: its median over each 30 s stays between 9 and 20 ms through all four runs, no higher at the start than later. The limits of 14.0 and 14.7 ms stand.

## 2026-12-31 13:45 — paced listing next to no pass: no difference seen; latency also follows the epoch

- `results/dyn/rp/listpair/`, writes, prototype, 128 names, order none, paced, paced, none, every block after a restart. p99 in ms:

  | | runs | mean |
  |---|---|---|
  | no pass | 10.8, 14.5, 11.3, 16.4 | 13.2 |
  | 5 ms pause | 13.4, 13.3, 11.5, 13.6 | 12.9 |
  | 10 ms pause | 12.5, 12.6 | 12.6 |

  The worst 5 ms run is 1.03 times the mean no-pass run and 1.26 times the best. Operations/s equal. A listing took 71 to 88 s at 5 ms, 100 to 157 s at 10 ms, and ran for 36 % of the time at 5 ms (the prototype's figures include the pauses).
- **No-pass runs differ among themselves by up to 1.5 times**, so the earlier miss (14.5 ms against a mean of 9.3 ms measured three hours before) does not show a cost of listing.
- **Part of the spread follows the 600 s epoch** (`by-phase.txt`): without any pass, the median worst operation per second rises from 12.7 ms in the first 100 s of an epoch to 24.2 ms in the last. `listcost/`'s no-pass writes, seven hours earlier, don't show it (11.6 to 14.8 ms, one bin empty), and the cause isn't known.
- **For sweep A:** its runs start wherever in the epoch they come. A control and the release run between the two controls can lie at different places of the epoch, which can bias the ratio either way and make controls differ by more than 10 %. Proposed: start all runs at the same place in the epoch. The rule itself stays.
- **rp01 on the new build: PASS**, 150 min.
- Stopped here, as amendment 2's first condition says: sweep A waits for Vlad.

## 2026-12-31 18:35 — rp01 to rp03 pass on the new build

- `results/dyn/rp2/on/`, `6ab339f`, option on, first verdicts: rp01 PASS (150 min), rp02 PASS (211 min), rp03 PASS (162 min). 0 early, 0 late, fscks clean. In rp03 the last release came at most 28.7 s after the freeze (27.9 s on the build before).
- The disk scans after the releases took 44 to 49 min for three OSDs, against 3 to 11 min before. Not looked into; the cluster is replaced now, as approved on 2026-12-31.
- **18:34, vstart cluster replaced:** `99106ec8` (64 pools, all from finished or stopped tests; its fsid and the node's name checked just before) is gone, its directory is in `/data/dyn-p5rp/`. New: `9c9a0641-7fe2-4e72-ba18-2630f94e99ed`, `6ab339f`, option on, 60 s epochs. rp04 to rp06, `rp06n` and the dynamic scenarios run on it (`/data/logs/rp2-seq2.sh`).
- The Phase 5 cluster is idle since 13:35, waiting for Vlad's answer on sweep A.
