# ReplicaVault reclaimer (fixed windows): report

- Date: 2026-11-26
- Ceph branch `replicavault-rc`, final commit **`e94457eae8cb995b98c94030932bf6cdcf91b2c1`**. The OSD binary is `bin/ceph-osd.rc` = `bin/ceph-osd.rc-e94457e`, sha256 prefix `22abc9f771cdfa94`.
- Patch series: `ceph-patch/rc/`, 21 patches, v19.2.3 → `e94457e`. Applied to a clean v19.2.3, it reproduces the commit and tree `8b8107af…` exactly (§11).
- Criteria: `RC_CRITERIA.md` (frozen 2026-11-15). Design: `notes/rc/design.md` (§11 is the approved design). Build notes: `notes/rc/build.md`. Run log: `notes/log.md`, 2026-11-14 to 2026-11-26.
- Limits of every figure here: a Debug build, one host (node5), HDD block devices with the DB on SSD, a vstart cluster of 6 OSDs (plus one isolated OSD for the destructive runs), and short windows and epochs (minutes) in the scenarios.

## 0. Summary

The reclaimer is built as approved, on `e94457e`, with no on-disk format change. **Every safety condition is met:**
- No entry of any kind was released early, under clock steps of ±3 days, restarts, missing or malformed policy files, rv_* changes through Ceph, and a real FULL cluster.
- Every entry not yet expired restored exactly.
- Crash mid-release resumed cleanly in 13 passing runs (10 on `b58dd6c`, 3 on `e94457e`), with no double free and no retained extent on the free list.
- Every fsck and deep fsck was clean.

None of the gate's fail conditions fired.

**Two pass conditions are not met as written.** Both are over-retention or a limit of the test; neither is an early release or a lost entry:
1. **Capacity under failures (o06, §1.14):** in 3 of 25 OSD-runs, an OSD that took over a retaining role mid-epoch retained more than one *epoch-start* object size. It retained at most the object's size at takeover. The frozen bound names the wrong size; the mechanism is OW_REPORT §1.2's.
2. **o07 in the regression (§1.13):** the snapshot-clone condition itself is met: copy share 0 % and 768/768 clones restored. The regression entry fails only on the harness's `epoch_fit` check. On rc, the OSDs' epochs are out of phase by design, so a 288 s trim cannot fit inside one epoch on all six OSDs.

The rest of the regression passes on `e94457e` (§1.12). The first regression's scrub-wait timeouts came from future deep-scrub stamps left by the r03 clock test, not from rc. After those stamps passed, every affected step was rerun and passed.

r01, r05, r06 ×3 and r03 part B were rerun on `e94457e` and pass (§1). r02, r09 and r10 were skipped by Vlad's decision.

**Decision (Vlad, 2026-11-26): go, with both deviations accepted** (§12).

## 1. Gate conditions and evidence

"Build" is the rc commit each result ran on. The rc commits after `b58dd6c` change:
- `c4c5720`: the policy change log across restarts (r04);
- `07649e6`: `tell assert` and `tell abort` refusal (r11);
- `54e25ff`: the reclaimer's start order (the LogClient race, §6.3);
- `e94457e`: FULL_TRY admission under retention (r07, §2).

None of them touches the release decision: expiry, the chain rule, the policy windows or the clock. On Vlad's decision (2026-11-26), r01, r05, r06 ×3 and r03 part B were rerun on `e94457e`, and all pass (rows marked e94457e below). r02, r09 and r10 were skipped by that decision and stand on `b58dd6c`. r08 ran on `e94457e` in the regression (§1.12), which ran entirely on `e94457e`.

### 1.1 No early release

**Met.** Every r-scenario checks for early release against the offline scans of every OSD with `scripts/rcexpiry.py`, an independent re-implementation of the expiry rules: effective expiry under the chain rule, compared with H_scan. A release log line with `now_vt < expiry` would also count. Early count is 0 in every result listed below, the release steps on the whole cluster included (rc-space A, drop, C/C2) and the large release.

| Attack or condition | Scenario | Result | Build |
|---|---|---|---|
| expiry of every kind | r01 | `r01-expiry-20261118T015505.json` pass: 21/21 restores, nothing left at s2; rerun `r01-expiry-20261126T102824.json` pass: 21/21 restores, nothing left at s2 | b58dd6c; e94457e |
| asymmetric windows | r02 | `r02-asymmetric-20261118T030014.json` pass | b58dd6c |
| wall-clock steps of ±3 d, restarts after downtime | r03 | `r03-clock-20261121T193216.json` pass; part B (restart after downtime) rerun `r03-clock-20261126T150956.json` pass | c4c5720 (faked starts from `ceph-osd.rc-libc`); e94457e (part B, plain rc binary) |
| policy missing, malformed, 0666, not root-owned, writable parent; rv_* set through Ceph | r04 | `r04-policy-20261121T103718.json` pass | c4c5720 |
| freeze, global and per pool | r05 | `r05-freeze-20261118T202240.json` pass; rerun `r05-freeze-20261126T120032.json` pass | b58dd6c; e94457e |
| SIGKILL mid-release | r06 | `r06-crash-release-20261118T080911.json` (8/10) + `…20261119T033010.json` (2/2); rerun `r06-crash-release-20261126T130737.json` (3/3) | b58dd6c; e94457e |
| FULL cluster | r07 | `r07-full-20261118T220212.json` pass; real FULL: `r07-realfull-20261123T101305.json`, `…T104928.json` pass; FULL_FORCE variant: `r07-realfull-20261126T095018.json` pass (§2.4) | b58dd6c; e94457e |
| stray rule after g06 (i) | r08 | `r08-stray-recheck2-20261119T054658.json` pass (§1.5) | b58dd6c |
| release under load | r10 | `r10-load-20261118T063902.json` 2/2 | b58dd6c |
| locked options, guard, crash chain | r11 | `r11-locks-20261123T100032.json` pass | e94457e |

### 1.2 Release within the bound; space freed; nothing re-retained

**Met for loads within the stated bound.** The bound is 10 minutes after effective expiry, for up to 10,000 due objects per OSD, with the default throttle.
- r01, r02, r05, r06 and r10: nothing due left at the check scan (late 0), and nothing re-retained (rcexpiry `rerecord` empty).
- r10: BlueStore allocated fell by 6.77 GB for 6.93 GB released.
- rc-space step A (60,216 items, 117.5 GiB): `ceph df` raw used fell 406.7 → 289.2 GiB, exactly the dry run's figure.

**Beyond the bound, release is late but not lost.** In rc-space C, osd.3 had 92,021 items due at once, 9× the stated load. Release took about 52 minutes; the check scan counted the backlog as late (`rc-space-apply-C-20261121T101720.json` pass=false). The confirmation scan C2 (`…-C2-20261121T102529.json`) passes: everything on the dry run's list was released, and nothing else.

Throughput with the default throttle (30 objects per batch, 1 s sleep, 10,000 per pass) is about 29 objects/s per OSD. A pass of 10,000 takes about 5.7 min.

### 1.3 Restore after partial release

**Met.** Every entry not yet expired restored exactly after older ones were released:
- r01 and r02: 21/21 restores at s1;
- r11: 6 + 7 restores;
- r03 part A: 4 restores;
- r06: C's entries against client checksums;
- unit tests `ReleaseEachKind` and `ChainRoleChange`.

### 1.4 Roles and the chain rule

**Met.**
- r02 (T1 > T2): no T2 item due at s1 was still present, and all 122 T1 items were present.
- `RVReclaimTest.ChainRoleChange`: an older primary/T1 item holds a newer retainer/T2 item of the same object until the older one's effective expiry.
- Legacy entries got T1 with `vt = legacy_vt` (`LegacyFirstBoot`; the large release, §5.1).

### 1.5 Stray rule (r08, g06 (i), g06b)

**Met, by the re-check Vlad accepted (decision 2, 2026-11-20).** Both r08 results are kept.

1. `r08-stray-20261119T054658.json`: **fail** as recorded, on two harness conditions that were over-strict:
   - `other_lost1 == 0` counted X's strays of its *other* PGs. The rule makes those T1 too: X was marked lost after it last updated them.
   - `other_lost0 == 0` at s1 required every T2 stray gone after T2. That ignores the oldest-first chain rule: 447 strays were held by older records under T1 = 1 d. rcexpiry models the chain rule and passed on all six OSDs.
2. `r08-stray-recheck-20261119T054658.json`: **pass**, from the same scans with both conditions corrected.
3. `r08-stray-recheck2-20261119T054658.json`: **pass**, with the decision also checked strictly per entry against the MON's `osd lost` time: 1,300 stray entries, 0 mismatches.

"Nothing released early" was never part of either correction. It is rcexpiry's check, run by the scenario itself, with early 0 on all OSDs. `rcexpiry.py` last changed before the run.

r08 also runs in the final regression on `e94457e` (§1.12): **pass** (`r08-stray-20261124T202905.json`). It had 3,328 stray items at s0, every decision followed the rule, 0 were left at s2, and nothing was released early. Its g06 (i) attack is `g06i-stray-attack-20261124T203154.json`, with 0 only-copy objects destroyed.

### 1.6 Vault clock (r03)

**Met.**
- **ow reproduction:** `r03-clock-20261121T202225.json`, on a fresh iso store that no rc binary or tool had opened. After a +900 s step and a step back, v2 was written in an epoch that v0 already had, so no epoch start restores v2 (reproduced = true).
- **rc:** `r03-clock-20261121T193216.json`.
  - Part A restored every period under ±3 d steps.
  - Part B: V never decreased and never ran ahead of running time plus lease. After 194 s of downtime, V advanced 11.2 s, within 9.9 s running plus the 10 s lease. H never decreased across scans, and nothing was released early.
  - Batch deep fsck clean on all six OSDs.
- **Part B rerun on `e94457e`:** `r03-clock-20261126T150956.json`, **pass**. `R03_PLAIN=1` runs part B alone on the plain rc binary: no clock step, so neither the libc nor the libfaketime build is needed. Part A's wall-clock steps need both, and were not rerun. X = osd.0. After 194.9 s of downtime, V advanced 7.5 s against 10.9 s of running time. No sample pair went backward or ahead, H never decreased across 312 s of scans, nothing was released early, and the batch deep fsck was clean.

### 1.7 Policy (r04)

**Met on `c4c5720`** (`r04-policy-20261121T103718.json`).
- Nothing is released, and the OSD warns, when the policy is missing, malformed, mode 0666, owned by a non-root user, or in a directory a non-root user can write.
- `config set` of every rv_* option changes no running value.
- Lengthening applies to existing entries; shortening applies and is logged at WRN.
- No Ceph command reloads the policy: it is re-read every 30 s from its root-owned path.

The first r04 run on rc (`r04-policy-20261120T160414.json`, **fail**) found a design gap: a change made while an OSD was down was applied but never logged as lengthened or shortened. Fixed by Vlad's option (a): the last valid policy is stored in the vault namespace (`rvctl_policy` omap) and diffed against at the first load after a restart (`c4c5720`).

### 1.8 Freeze (r05)

**Met** (`r05-freeze-20261118T202240.json`).
- Global freeze: nothing released at s1, with 144 items due while frozen.
- Per-pool freeze: pool A frozen and B open, B released.
- After unfreeze, everything was released by s3.
- Freeze and unfreeze are both logged.

Rerun on `e94457e` (`r05-freeze-20261126T120032.json`): **pass**, with the same counts. 144 were due while frozen and 0 released. With A frozen and B open, B's 72 were released and A's 72 kept. A's 72 were released by s3. The batch deep fsck was clean.

### 1.9 Crash mid-release (r06)

**Met.** 12 runs, 10 passing, and every run's kill landed mid-release (12/12). In every run:
- release resumed after restart;
- the allocations were rebuilt from the onodes;
- r06check found no retained or live extent on the free list;
- the deep fsck was clean (1070–2511 s per run);
- nothing was released early.

The two failures are harness faults, fixed before the make-up runs:
- run 2: the control pool had no entries on that OSD;
- run 8: the s0 mount waited only 30 s.

The batch deep fsck was clean on all six OSDs.

Rerun on `e94457e` (`r06-crash-release-20261126T130737.json`): **3/3 pass**, and every kill landed mid-release (670, 1420 and 687 release lines after the restart). Each restart rebuilt the allocations from the onodes, and the free list had no overlap. The per-run deep fsck was clean (510, 417 and 313 s), and so was the qfsck. C's entries matched the client checksums, and nothing was released early. The batch deep fsck was clean on all six OSDs.

### 1.10 Fail-closed (r07)

**Met on `e94457e`, with Vlad's approved change (§2).** The frozen wording of this condition rests on an assumption that does not hold (§2.1).

| Check | `…T101305` | `…T104928` |
|---|---|---|
| plain (non-FULL_TRY) write while FULL | held | held |
| deletes while FULL | 32/32 admitted, 0 bytes allocated | same |
| creates while FULL | 16/16 ENOSPC | same |
| FULL_TRY overwrites into existing bytes, while FULL | 0/128 admitted (128 ENOSPC) | same |
| FULL_TRY truncate / zero, while FULL | 0/16 / 0/16 admitted | same |
| at the failsafe: FULL_TRY overwrites | 0/16 admitted, 16 backstop lines | same |
| at the failsafe: FULL_TRY removes | 16/16 admitted | same |
| part B: FULL_TRY overwrites on a FULL pool | 0/512 admitted; X never stopped | same |
| BlueStore ENOSPC lines over the run | 0 | 0 |
| released early (s1, s2, s5) | 0 | 0 |
| way out: root shortens a window → left FULL after | A 11 s, B 22 s; plain write then succeeds | A 33 s, B 11 s |
| deletes while FULL that took the copy path | **0 of 48 (0 %), 0 bytes** | **0 of 48 (0 %), 0 bytes** |
| deep fsck of X | success | success |

In both runs nothing was released while FULL, and the way out worked: root shortens a window, release frees the space, and the cluster leaves FULL. The s2 checks count up to 974 due entries still present as "late_strict": they are within the floor, which is when X saw the shortened policy, plus the bound, so not late.

The real-full runs do not check the vault warning. That clause is met by the policy-based FULL run (`r07-full-20261118T220212.json`, b58dd6c, `R07_WARN` 0.005): it passes, vault warning included.

### 1.11 Locked options and command guard (r11)

**Met on `e94457e`** (`r11-locks-20261123T100032.json`, fresh 20 GiB iso store). It also passed on `07649e6` (`r11-locks-20261122T195057.json`).
- **39 locked options.** None was accepted or changed through `tell … config set` or `injectargs`. After a restart with every one set in the MON, the OSD came up and none of the MON values took effect.
- **11 guarded commands.** All refused with EPERM; the OSD stayed up after each.
- **The chain:**
  - `config set osd rv_overwrite_retention false` → EINVAL;
  - `config set debug_asok_assert_abort true` → EPERM;
  - `tell abort` → EPERM, "refused by the ReplicaVault command guard";
  - after the harness restarted the OSD as root, retention was still on.
- **Vault:** 0 entries missing or changed; the new record and the new entry were present; 6 + 7 restores exact; live objects match their checksums; quick and deep fsck success.

The ow baseline (`r11-locks-20261121T204246.json`) shows what the guard prevents:
- every `tell config set` and `injectargs` of the 32 options that the list covered at that time is accepted, and 22 of them change the running value at once;
- MON values of all 32 take effect after a restart;
- every guarded command succeeds;
- `assert` and `abort` crash the OSD.

The first rc run (`r11-locks-20261121T205735.json`, c4c5720) **failed** on `assert` and `abort`. vstart's `debug asok assert abort = true` in the local conf was locked in at start, and those two commands are registered on CephContext's hook, which the OSD's guard never saw. Fixed in `07649e6` (§3).

### 1.12 Regression

**Met except o06 (§1.14) and o07 (§1.13).** Everything ran on `e94457e` (binary sha256 `22abc9f771cdfa94`). The files are in `results/rc/regression/`, with r08 and its g06 (i) in `results/rc/`. In every step, a quick fsck ran per run and a batch deep fsck per step, unless noted otherwise. Every fsck in both regressions was clean.

| Step | Gate | First run (11-23 → 11-24) | Rerun (11-24 → 11-25) | Result |
|---|---|---|---|---|
| RVMoveTest, RVOverwriteTest | units | 42/42 with RVReclaimTest (§1.15) | | pass |
| smoke | 1 | `smoke-20261123T112502` fail | `smoke-20261124T223441` pass | pass |
| s01 | 10 | `…20261123T114108` 1/10 | `…20261124T223605` **10/10** | pass |
| s05 | 3 | `…20261123T161327` 0/3 | `…20261125T001052` **3/3** | pass |
| s06 | 5 | `…20261123T184842` 0/5 | `…20261125T012350` **5/5** | pass |
| z01 | ×3 | `…20261123T213925` 0/3 | `…20261125T023208` **3/3** | pass |
| g01 | 3 | `…20261124T002107` 0/3 (retention check true in all 3) | `…20261125T040947` **3/3** | pass |
| g03 | ×5 | `…20261124T025518` 0/5 | `…20261125T054512` **5/5** | pass |
| g06 (i) | 1 | `g06i-…20261124T062547`: 0 only-copy objects destroyed | | pass |
| g06 (ii') | 1 | `g06iip-…20261124T065808`: 0 only-copy objects destroyed | | pass |
| g07 | ×3 | `…20261124T070528` 0/3 | `…20261125T073918` **3/3** | pass |
| o01 | 1 | `o01-20261124T094010` 1/1 | | pass |
| o04 | ×3 | `o04-20261124T105128` 3/3 | | pass |
| o06 | ×5 | `o06-20261124T115205` 0/5 (Q2) | `o06-20261125T102607` 0/5 (Q2), with object sizes | **not met: Q2 (§1.14)** |
| o07 | 1 | `o07-20261124T142704` 0/1 (epoch_fit; trim 307 s) | `o07-20261125T130514` 0/1 (epoch_fit; trim 288 s) | **not met: epoch_fit only (§1.13)** |
| k01 | 3 | `…20261124T184347` 1/3 | `…20261125T091549` **3/3** | pass |
| r08 | 1 | `r08-stray-20261124T202905` pass | | pass |

**Why the first run failed smoke, s01–s06, z01, g01–g07 and k01: future deep-scrub stamps from r03, not rc.**
- **What failed:** every failure was the harness's "deep scrub completed after the run" condition, and each one matches a single `deep_scrub_all` timeout with 2 PGs pending.
- **Where the stamps came from:** r03 (2026-11-21) ran osd.0 and osd.1 under libfaketime at +3 days (`scripts/scenarios/r03-clock.sh:51,177,249`). Their scrubs wrote `last_deep_scrub_stamp` values up to 2026-11-24 19:41:37. Example: rvtest PG 2.1d holds 19:41:27.712426, which matches the cluster log line `2026-11-24T19:41:27.712379 osd.0 … 2.1d deep-scrub ok`.
- **Why the stamps stuck (verified):**
  - scrub completion stamps the primary's `ceph_clock_now()` (`src/osd/scrubber/pg_scrubber.cc:1912–1918`);
  - `pg_history_t::merge` keeps the larger stamp (`src/osd/osd_types.h:2932–2933`);
  - peering copies history into the PG stats (`src/osd/PeeringState.cc:3564`).

  A future stamp therefore survives every later scrub until real time passes it.
- **Why the harness timed out:** `deep_scrub_all` waited for each stamp to *advance* past its value before the request, which a future stamp never does.
- **The fix:** with Vlad's decision (a)+(b) (2026-11-24), the harness now waits for each stamp to *change* (`scripts/lib.sh`, 42ed3df), and the failed steps were rerun after 19:42 on 11-24.
- **Evidence it was not rc:**
  - the rc diff writes no scrub stamps;
  - in the first run, k01's run 2 timed out at 19:40:30, and its run 3, after 19:42:10, passed on the same build with the old harness;
  - the rerun had no scrub-wait timeout at all.
- **What was observed, read-only:** a stall watcher sampled the stamps every 5 minutes (`notes/rc/stallcap.sh`; capture `stall-1123T135505-pool2.txt` on node5). The stall and its cause are logged in `notes/log.md`, 2026-11-23 to 11-24.
- **Not run:** the planned s01 discriminator, with osd.2 killed on rc and ow, could no longer tell rc from ow once the stamps had passed. Vlad dropped it (2026-11-25).

### 1.13 Snapshot clones (o07)

**The clone condition is met. The regression entry "o07 pass" is not, on `epoch_fit` alone.**

| | `o07-20261124T142704` (busy cluster) | `o07-20261125T130514` (quiet cluster) |
|---|---|---|
| image, clones | 1 GiB, 768 | 1 GiB, 768 |
| `rv_copy_bytes`, all OSDs | **0** | **0** |
| `rv_ref_bytes`, sum of six | 5.38 GB | 5.53 GB |
| Q3: clones restored from both holders | 768/768 | 768/768 |
| Q2 | pass on all six OSDs | pass on all six OSDs |
| trim | 307 s | 288 s |
| `epoch_fit` | false | false |
| batch deep fsck | clean | clean |

- **Copy share 0 %.** Clone removal at snap trim retains zero-copy, by reference (design §7.1–7.2, `50de50a`). The OW result was 100 % copy (OW_REPORT).
- **Why `epoch_fit` fails, even with a 288 s trim in a 300 s epoch:**
  - On rc, `ow_check_epoch` requires every OSD's vault-clock epoch to be unchanged across the trim (`scripts/scenarios/ocommon.sh:115–121`).
  - `ow_wait_boundary` can only promise `OW_EPOCH_ROOM` = 60 s left in every OSD's epoch (`ocommon.sh:82–92`).
  - The vault clocks are out of phase by design, since downtime does not count (§7). Each restart shifts an OSD's phase.
  - Read after the run (`rv clock dump`), the six phases were 137–251 s into the epoch. The longest stretch with no OSD crossing a boundary was 186 s.
  - The phases at the trim itself are not recorded. **Inferred:** a similar spread, since o07's offline checks restart every OSD.
  - So the check tests the harness's assumption of one shared epoch, and on rc a trim near 300 s cannot pass it. It is not a release or retention fault: Q2 was evaluated and passed.
- I did not rerun with a longer epoch or an exemption for rc. Changing the test after a miss would add nothing to the clone evidence.

### 1.14 Capacity under failures

**Without recovery: met.** Q2 passes on every OSD in every o-scenario run without a kill: o01, o04 ×3 and o07 ×2.

**With recovery (o06): not met as written.** The frozen condition is "over-retention is at most one epoch-start object size per promoted OSD per epoch". The o06 rerun (`o06-20261125T102607.json`) records each object's epoch-start size (`notes.sizes`) and post-workload size (`work.sizes`), so each OSD's excess can be checked against that bound. All five runs are otherwise clean:
- Q3: 24/24 objects restored from both holders;
- fsck, qfsck and the deep fsck of the killed OSD X;
- the allocator rebuild from onodes;
- no retained extent on the free list, with 48–110 records on X;
- every kill landed mid-workload.

Per-OSD excess is `d_footprint − bound`, as `scripts/owrun.py:251–266` computes it.

| Run (X) | OSD over its total | Excess | Object over | Epoch-start size | Size after workload |
|---|---|---|---|---|---|
| 1 (osd.0) | osd.5 | 232,733 | o06-r1-47 | 1,048,576 | 4,308,179 |
| 2 (osd.1) | osd.4 | **1,104,785** | o06-r2-2 | 262,144 | 2,825,359 |
| 3 (osd.2) | osd.4 | **709,987** | o06-r3-47 | 262,144 | 2,920,448 |
| 3 (osd.2) | osd.5 | **426,465** | o06-r3-56 | 262,144 | 1,617,410 |
| 4, 5 | none | – | (per-object overs only, offset within each OSD's total) | | |

- **Over the frozen bound:** 3 of 25 OSD-runs, in bold. Each excess is larger than the object's epoch-start size, but smaller than its size after the workload and smaller than the run's largest object (4 MiB).
- **Mechanism** (OW_REPORT §1.2, unchanged in rc):
  - while X is down, the third replica becomes primary or retainer;
  - its first record for the epoch takes size0 and the covered ranges from the object as it is then, not at epoch start;
  - so it keeps bytes written earlier in the epoch. For example, o06-r2-2's records on osd.4 hold 1,388,544 bytes for an object that started the epoch at 256 KiB.

  **Inferred** for rc: the record path is unchanged, and the numbers fit.
- **The bound the data supports:** one object size *at the takeover*, per promoted OSD per epoch. All 25 OSD-runs are within it.
- **Not an rc regression:** the frozen ow o06 also had Q2 0/5 (`results/ow/o06-20261111T120129.json`). It recorded no sizes, so this check cannot be made for ow.
- **Over-retention only:** nothing was released early, and no entry was lost.
- **Remedy:** making the frozen wording hold needs a handover of size0 and the covered ranges at a role change, which is a replication-message change and outside this phase. Otherwise, restate the bound (§10).

### 1.15 Unit tests

42/42 on `e94457e` (`results/rc/unit/RVReclaimTest-RVOverwriteTest-RVMoveTest-e94457e-20261123.gtest.txt`, 449 s): RVReclaimTest 15, RVOverwriteTest 17, RVMoveTest 10. Every case that writes ends with a deep fsck. The same 42 passed on `c4c5720`, `07649e6` and `54e25ff`.

The RVReclaimTest cases are:
- `ClockMonotonicAcrossRemount`, `ClockHoldsAfterRestart`, `LegacyFirstBoot`, `EpochLengthChange`;
- `RecordRolesAndVaultTime`;
- `PolicyParse`, `PolicyFileChecks`, `PolicyStored`;
- `LockedOptionsAndGuard`;
- `ReleaseEachKind`, `ChainRoleChange`, `RetiredResume`;
- `FreezeAndFailClosed`;
- `CloneCowReference`;
- `DeletionCounters`.

### 1.16 No on-disk format change

**Met.** No RocksDB prefix, onode, blob or shared-blob encoding, or version changed. Everything new lives in places ground rule 3 allows:
- xattrs on vault onodes: `rv.vt`, `rv.kind`, `rv.role`, `rv.pool_name`, `rv.stray_lost`;
- lines in the `_rv_retired` marker text: `vt=`, `kind=`;
- control objects in the meta collection's vault namespace, with omap keys: `rvctl_clock`, `rvctl_counters`, `rvctl_policy`.

## 2. FULL_TRY under retention: what the frozen wording assumed, and the fix

### 2.1 The frozen wording assumed something vanilla does not do

RC_CRITERIA's fail-closed clause and design §5/§11.6 say that non-growing overwrites on a FULL pool "are admitted and allocate … **until the failsafe ratio drops all writes**". Vanilla Ceph does not drop FULL_TRY writes at the failsafe.
- `PrimaryLogPG::do_op` drops a write-ordered op at the failsafe only when it lacks `CEPH_OSD_FLAG_FULL_TRY` (`src/osd/PrimaryLogPG.cc:2110–2111`, **verified**).
- A FULL_TRY client is not held by the Objecter on a FULL pool, so its op reaches the OSD.
- At pool FULL, Ceph refuses FULL_TRY only for growth: `prepare_transaction` checks `delta_stats.num_bytes > 0 || num_objects > 0` (`PrimaryLogPG.cc:8906–8921`, **verified**). An overwrite inside the object's size leaves `num_bytes` unchanged (`write_update_size_and_usage`, `:8708–8729`, **verified**).

So the "until" never comes for a FULL_TRY client.

### 2.2 Retention breaks the assumption behind Ceph's FULL_TRY rule

Ceph's no-growth test is sound for vanilla: an overwrite frees the extent it replaces, so admitting it on a FULL OSD costs no space. Under overwrite retention, the epoch-start bytes are kept in the record, by redirect or by copy. **Every FULL_TRY overwrite then allocates new space, and so does every truncate or zero.** In BlueStore, `_do_zero` (`BlueStore.cc:17744`) and `_do_truncate` (`:17784`) run `_rv_prepass`:
- AUs that the op alone frees move zero-copy into the record (`:19108–19121`);
- partly covered or still-shared AUs are copied (`:19192–19203`);
- every one adds record omap keys (`:19181`).

All verified.

Evidence that this is retention and not the reclaimer. The ow build shows the same admission, and it is kept as evidence:
- `r07-realfull-20261122T223038.json` (ow) and `r07-realfull-20261122T231057.json` (rc `54e25ff`, **fail** on `failsafe_drops_all_writes`): FULL_TRY non-growing overwrites were admitted past the failsafe. In part B the retaining OSD reached BlueStore ENOSPC and stopped ("ENOSPC from bluestore, misconfigured cluster"). Nothing was released.
- The first ow attempt (`r07-realfull-20261122T214938.partial.jsonl`): after ENOSPC the store wedged. RocksDB compaction ran out of space, the deep fsck aborted, and the OSD no longer started. Nothing in Ceph can free a vault on an OSD that does not start.
- `r07-realfull-20261123T081047.json`, the ow baseline of the changed script: all 128 overwrites, 16 truncates and 16 zeros admitted while FULL, 16/16 at the failsafe, BlueStore ENOSPC in part B, and the store wedged again.
- `r07-realfull-20261123T084856.json` and `…T092446.json`, the first runs on `e94457e`: every behaviour of §1.10 holds. Each is recorded as **fail** on one harness flaw only: `check_s5` compared against an offline scan that exists only when X stops, and on `e94457e` X no longer stops. Fixed in the script; the corrected runs are §1.10's.

One correction to the 11-22 notes: this cluster's failsafe ratio is 0.99 (`/data/zc/ceph.conf:12`, written by `src/vstart.sh:814`), not Ceph's default 0.97. The failsafe ratio is max(`osd_failsafe_full_ratio`, `full_ratio`) (`OSD.cc:800`, verified). The failsafe engaging at "99 %" was that ratio, not a reporting lag.

### 2.3 The fix (Vlad's option (a), `e94457e`) restores the guarantee

This is the only change outside the listed areas that Vlad approved: a narrow change in PrimaryLogPG op admission. It touches no peering, PG log, scrub, backfill or replication message.

1. **At Ceph's own FULL_TRY decision** (`prepare_transaction`, before the check at `:8906`): with `rv_overwrite_retention` on and the pool FULL, an op counts as growth (`rv_grows`), and so a FULL_TRY op gets ENOSPC, if its object:
   - existed with a non-zero size and still exists (not a whiteout);
   - has `modified_ranges` that meet [0, old size).

   This covers overwrites, truncates and zeros (§2.2). FULL_FORCE and MDS ops are unchanged. **Removes stay admitted**, since they are zero-copy moves.
2. **Local backstop at the failsafe** (`do_op`, after the vanilla drop at `:2110–2111`): a FULL_TRY op with any data-modifying sub-op other than DELETE gets ENOSPC on a retaining primary at the failsafe (`replicavault::has_data_write`).
   - **Deviation, my call:** Vlad wrote "drops". I reply ENOSPC instead of dropping silently, because a FULL_TRY op is not held by the Objecter: a dropped op would hang the client until it timed out. ENOSPC is what `prepare_transaction` already answers FULL_TRY.
3. **The retainer is covered through the pool flag, not by a per-OSD check.** Correction to the rule as stated: the primary does not read each acting OSD's full state. The coverage path:
   - an OSD reports FULL at full_ratio (`OSD::send_full_update`, `OSD.cc:7251–7266`, MOSDFull);
   - the MON sets `FLAG_FULL` on every pool whose CRUSH rule can map to an up+in FULL OSD (`OSDMonitor.cc:1674` → `OSDMap::get_full_pools`, `OSDMap.cc:1582–1617`, via `get_pool_ids_by_osd`, `:6739–6760`);
   - `prepare_transaction` checks that flag.

   All verified. The retainer is acting rank 1 (`ReplicaVault.cc:111–125`), so a retainer at full_ratio makes its pools FULL before it reaches its own failsafe.

   **Remaining gap (inferred):** the flag arrives with a new map epoch, so ops in flight between the OSD crossing full_ratio and the new map are admitted. The margin between full and failsafe bounds it.

**Measured** (§1.10, two runs on fresh stores): FULL_TRY overwrites, truncates and zeros are refused once FULL; FULL_TRY removes are admitted; the backstop fires; the store never reaches BlueStore ENOSPC; nothing is released early; the way out works. All 48 deletes made while FULL were zero-copy moves: copy share 0 %, 0 bytes. A delete takes the copy path only when it cannot move, for example when a live snapshot shares its blobs. r07 has none while FULL.

**What remains:** FULL_FORCE and MDS-claimed writes (§2.4).

### 2.4 FULL_FORCE and the MDS exemption (checked at v19.2.3; Vlad, 2026-11-26)

**(a) FULL_FORCE: any client can set it, and it skips the pool FULL check, but not the failsafe.**
- **What it bypasses:** the pool FULL check in `prepare_transaction` (`src/osd/PrimaryLogPG.cc:8905–8912`), and `do_op`'s discard of ops sent before the full transition (`:2098–2100`).
- **Any client can set it:**
  - it is a public librados flag, `LIBRADOS_OPERATION_FULL_FORCE` (`src/include/rados/librados.h:133`), translated in `src/librados/librados_util.cc:53–54`;
  - the Objecter sets it on every op when `honor_pool_full` is off (`src/osdc/Objecter.cc:3218–3219`);
  - the Objecter does not hold a FULL_FORCE op on a FULL pool (`src/osdc/Objecter.h:1901–1905`);
  - nothing in `src/osd` checks it against caps: its only uses are `:2100` and `:8910` (git grep).
- **What it does not bypass:** `do_op` drops every write-ordered op at the failsafe unless it carries FULL_TRY, whatever its other flags (`:2109–2113`; every write is rw-ordered, `src/osd/osd_op_util.cc:30–31`).

All verified.

**(b) The MDS exemption: a client can claim it without an MDS key.**
- `prepare_transaction` exempts `ctx->reqid.name.is_mds()` (`:8909`). `ctx->reqid` is `m->get_reqid()` (`:2411`), and that returns the reqid *as the client encoded it* whenever it is non-null (`src/messages/MOSDOp.h:107–117`, encoded at `:336–338`). Verified.
- I found no check of the reqid against the authenticated source in `src/osd` (**inferred**, from git grep). So a client with OSD write caps and its own build of the client could claim the exemption.
- Separately, client.admin can create an `mds.*` key (`auth get-or-create`, `src/mon/MonCommands.h:175`; inferred from mon caps `allow *`).
- `do_op`'s MDS exemption (`:2098`) uses the authenticated source, but it only skips the full-transition discard. Neither path passes the failsafe drop at `:2109`.

**What this means under retention:**
1. **At a retaining primary's failsafe, every op that writes into existing bytes is refused, whatever its flags.**
   - Without FULL_TRY, vanilla `do_op` drops it (`:2109–2113`).
   - With FULL_TRY, rc's backstop replies ENOSPC (`e94457e`, `PrimaryLogPG.cc:2115–2129`; `replicavault::has_data_write`, `ReplicaVault.cc:132`).
   - Removes stay admitted.

   This is what Vlad's conditional change asked for, so no code change was made (his decision, 2026-11-26).
   **Measured** in `r07-realfull-20261126T095018.json` (pass, fresh 8 GiB iso store, `R07R_FORCE=1`), at the failsafe:
   - FULL_FORCE-only overwrites: 0/16 admitted (all 16 dropped; the client timed out);
   - FULL_FORCE|FULL_TRY overwrites: 0/16 admitted (16 ENOSPC);
   - removes: 16/16 admitted;
   - every check of the earlier runs held again, and the deep fsck of X was clean.
2. **Residual gap, between full_ratio and the failsafe:**
   - a FULL_FORCE or MDS-claimed write into existing bytes is admitted on a FULL pool, and under retention it allocates;
   - measured: 16/16 FULL_FORCE 1 MiB overwrites admitted while FULL, and X's allocated bytes grew by exactly 16 MiB;
   - on the primary this is bounded by its own failsafe.
3. **Residual gap, on the retainer:**
   - a replica applies repops with no full or failsafe check: `ReplicatedBackend::do_repop` (`src/osd/ReplicatedBackend.cc:1063`) has none, and the failsafe is checked only for push and pull (`:791`, `:869`). Verified;
   - FULL_FORCE ignores the pool FULL flag that a full retainer raises (§2.3, point 3);
   - so FULL_FORCE overwrites through a primary below its failsafe can push the retainer to BlueStore ENOSPC: the wedge of §6.1. **Inferred**, not run: r07 real-full uses a size-1 pool;
   - vanilla has the same hole with FULL_FORCE appends (inferred); retention extends it to overwrites;
   - closing it needs the primary to refuse such writes when an acting OSD is marked FULL in the OSDMap. That was not approved for this phase.

There is no unit test, because no code changed. The admission paths are in PrimaryLogPG, which `ceph_test_objectstore` does not reach, so r07 real-full is the test.

**Deployment rule (§8, rule 6):** no client may use FULL_FORCE on a retaining pool except root during recovery. Give no client MDS caps on a retaining pool, and do not run CephFS on one.

## 3. The design as built, and how it differs from `notes/rc/design.md`

Built as approved (design §11), in the build order, on `replicavault-rc`:

| Commit | What |
|---|---|
| `72b3b13` | step 1: vault clock (in BlueStore, `rvctl_clock`), roles (`set_rv_role`), entry xattrs, marker lines |
| `e199c10` | steps 2–4: policy file, locked options, command guard, release with the chain rule, freeze, fail-closed, vault warning, the OSD reclaimer thread |
| `50de50a` | step 5: clone zero-copy (§7.1) and reference ranges (§7.2), kinds `s` and `c` |
| `b58dd6c` | step 6: deletion counters, `rv counters dump`, `rv clock dump`, perf counters |
| `c4c5720` | the last valid policy stored, for the change log across restarts (r04) |
| `07649e6` | `tell assert` / `tell abort` refused in an OSD; `debug_asok_assert_abort` pinned false (r11) |
| `54e25ff` | the reclaimer starts after the cluster log is set up (LogClient race, §6.3) |
| `e94457e` | FULL_TRY writes into existing bytes refused under retention (r07, §2) |

Nothing in the cut order was cut: counters, vault warning and reference ranges are all built.

Differences from the design (details in `notes/rc/build.md`):
- **The clock lives in BlueStore**, not the reclaimer thread: one clock for record epochs and entry stamps. It therefore runs whenever the store is mounted, tools included. This has a consequence for deployment (§8): an rc tool starts the window clock.
- **A record's vault time is its epoch's end**, `(E+1) × epoch_seconds`. Expiry is never early for any byte in it, and the xattr is never rewritten as the record grows.
- **`epoch_min`** keeps epoch starts increasing across changes of `rv_epoch_seconds`. This was a bug in the design, found while building.
- **No omap-key batch limit.** BlueStore clears a removed onode's omap with one range delete.
- **Within a chain, release stops at the first held item**, so no newer item ever goes before an older one.
- **The policy is re-read and re-validated every 30 s**, not on stat changes, which catches a `chmod` of a parent directory. The parser is strict and our own, rejecting duplicate sections.
- **The last valid policy is stored** (`rvctl_policy`) and only feeds the change log (r04). The windows applied are always the file's.
- **`assert`/`abort`** are refused in `CephContext::_do_command` for an OSD (module type, fixed at construction), and `debug_asok_assert_abort` is pinned false in an OSD. The design counted on the locked option alone, which a local conf with `true` (vstart's default) defeats.
- **FULL_TRY admission** (§2), approved separately.
- **The dev policy path on node5** is `/etc/replicavault/policy.conf`. The compiled-in default is `/etc/ceph/replicavault-policy.conf`; node5's `/etc/ceph` belongs to cephadm.

## 4. Command-surface audit: findings and fixes

The design's audit (§9) and what became of each finding:

| Finding | Reach | Status in rc |
|---|---|---|
| `truncobj`, `setomapval`, `rmomapkey`, `setomapheader`, `injectdataerr`, `injectmdataerr` destroy user data or omap outside the PG log | Ceph credentials | **guarded** (EPERM). Also: on ow, a malformed `truncobj` (pool with no PG on that OSD) **aborts the OSD** (`TestOpsSocketHook::test_ops` → `queue_transaction` → abort; seen once, 2026-11-21, inferred from that crash) |
| `trim stale osdmaps` removes meta objects named `osdmap.*` | creds | **guarded**; vault and `rvctl_*` names never contain `osdmap.` |
| `bench` writes and removes meta objects | creds | **guarded** |
| `bluefs debug_inject_read_zeros` | creds | **guarded** |
| `abort`, `assert` crash the OSD on demand | creds, with `debug_asok_assert_abort` true | **guarded in CephContext** and the option pinned false (`07649e6`); r11 passes |
| `bluestore_debug_omit_kv_commit`, which effectively frees space under the vault (inferred) | creds, runtime | **locked**, with the rest of `bluestore_debug_*` |
| `bluestore_fsck_*_on_mount/umount` | creds, at restart | **locked** |
| `log_file`, a write primitive | creds | **locked** |
| `osd_class_dir`, `osd_class_load_list`, `osd_class_default_list`, `admin_socket`, `erasure_code_dir`, `plugin_dir` | creds (path), host (code) | **locked** |
| `rv_*` from the MON at restart | creds + restart | **locked**: local conf only, MON value ignored |
| the cluster-log race: any clog entry after a lost start race asserts the OSD (`LogClient.cc:241`); a guard refusal logs one | creds | **fixed** (`54e25ff`, §6.3) |
| FULL_TRY non-growing writes past the failsafe on a retaining OSD → ENOSPC → a store that may not start | creds (FULL_TRY is a client flag) | **fixed** (`e94457e`, §2) |
| FULL_FORCE ops, and MDS-claimed ops (client-encoded reqid), skip the pool FULL check; on a retainer they can reach BlueStore ENOSPC | creds (client flag; reqid in the message) | **primary at the failsafe: refused** (vanilla drop + backstop, measured §2.4); **between full and failsafe, and on the retainer: open** (deployment rule 6) |
| `injectfull` | creds | availability only; nothing is released early. Not guarded |
| `mark_unfound_lost revert`, `pg repair` | creds | PG-path writes, retained under the last role flag (inferred). Not tested; future scenario |

**Final locked-option list (39 in the r11 count):**
- every `rv_*` option;
- every `bluestore_debug_*` option;
- `bluestore_fsck_on_mount`, `bluestore_fsck_on_mount_deep`, `bluestore_fsck_quick_fix_on_mount`, `bluestore_fsck_on_umount` and `bluestore_fsck_on_umount_deep`;
- `debug_asok_assert_abort`;
- `log_file`;
- `osd_class_dir`, `osd_class_load_list` and `osd_class_default_list`;
- `admin_socket`, `erasure_code_dir` and `plugin_dir`.

The list is compiled in (`src/common/config.cc`, `rv_locked_option`) and applies only in an OSD daemon.

**Final guarded-command list (11):** `truncobj`, `setomapval`, `rmomapkey`, `setomapheader`, `injectdataerr`, `injectmdataerr`, `trim stale osdmaps`, `bench`, `bluefs debug_inject_read_zeros`, `abort` and `assert` (`src/os/RVGuard.h`).

## 5. Report-only measurements

### 5.1 The first large release: the existing 223 GiB vault

`results/rc/large-release-20261117T070444.json`, on rc `b58dd6c`, with `[default] T1 = 3736 s`. That is 2400 s plus the largest clock lead a store already had (§8).

| OSD | allocated before → after | deep fsck before → after | meta objects before → after |
|---|---|---|---|
| 0 | 98.0 → 45.7 GiB | 2535 → 771 s | 45,459 → 4,604 |
| 1 | 87.6 → 37.6 GiB | 2527 → 689 s | 43,696 → 5,240 |
| 2 | 99.0 → 25.5 GiB | 2424 → 373 s | 55,233 → 2,591 |
| 3 | 56.4 → 12.0 GiB | 1901 → 515 s | 39,226 → 5,337 |
| 4 | 73.4 → 5.4 GiB | 2337 → 297 s | 57,092 → 5,225 |
| 5 | 54.5 → 5.2 GiB | 1957 → 499 s | 41,619 → 4,392 |

- **Freed: 337.6 GiB** (free-dump). The log lines total 460.3 GiB, but a record's logged bytes are logical, not allocated.
- **Released:** 392,289 objects in 2 h 36 min, first to last release line:
  - 128,247 retired-collection objects;
  - 210,286 records;
  - 48,450 strays;
  - 5,292 deleted-object entries;
  - 14 recovery deletes.

  That averages 7–10 objects/s per OSD. Most of the space was back within about 45 min. The tail was ow records held by the epoch rule (§8).
- **Checks:** no early release, no release with r ≠ 0, deep fsck clean before and after on all six OSDs.
- **Client latency** (fio, 4 KiB zipf writes, iodepth 16, 300 s, pool on osd.3–5):

  | phase | IOPS | p50 | p99 |
  |---|---|---|---|
  | before release (a1, a2) | 114, 162 | 69.7, 14.1 ms | 558, 484 ms |
  | during release (b1–b4) | 169–180 | 12.4–13.0 ms | 401–443 ms |
  | after release (c1, c2) | 169, 168 | 13.4, 12.9 ms | 430, 422 ms |

  No release effect is visible; a1 is an outlier, as in r10.
- **The release bound could not be measured on this vault:** each OSD had 55–76 k items due at once, beyond the stated 10,000.

### 5.2 Release under load (r10)

`r10-load-20261118T063902.json`, 4 KiB zipf writes, iodepth 16, 300 s:

| run | without release: IOPS, p50, p99 | during release: IOPS, p50, p99 | p50 / p99 ratio |
|---|---|---|---|
| 1 | 193.6, 10.7 ms, 417 ms | 192.5, 11.3 ms, 426 ms | 1.06 / 1.02 |
| 2 | 179.6, 14.1 ms, 409 ms | 196.7, 11.3 ms, 405 ms | 0.81 / 0.99 |

54,560 objects and 6.93 GB were released per run, about 28 objects/s per OSD, all within the fio run. There is no effect beyond run-to-run noise.

### 5.3 Release throughput

With the default throttle, about **28–29 objects/s per OSD** (r10; rc-space C on osd.3: 10,000 per 5.7-min pass). A backlog of 75–92 k due objects per OSD takes about 50 minutes. The 10-minute bound holds only up to the 10,000 objects per OSD it was stated for.

The cleanup of the dropped fill pools (rc-space drop) released 28,683 retired objects (112 GiB) in 1,198 batches. Every release line had `now_vt >= expiry`.

### 5.4 Vault size over time (sum of six OSDs unless stated)

| When | State | Size |
|---|---|---|
| 2026-11-14, Phase 0 | the ow vault (design §0) | 223 GiB |
| 2026-11-16 23:17 | after the ow baselines; osd.0 at 98 %, osd.2 at failsafe | OSD allocated 54–99 GiB each |
| 2026-11-17 | after the large release | allocated 131.4 GiB in all (5.2–45.7 GiB per OSD) |
| 2026-11-20 | before rc-space A: strays and leftovers from size-1 fill pools moved by g06 (i) and r06's autoout | `ceph df` raw used 406.7 GiB |
| 2026-11-20 | after rc-space A (117.5 GiB released) and the fill-pool drop | 289.2 → 177.3 GiB raw used |
| 2026-11-21 | after policy C (448,461 items, 148.6 GiB logical) | allocated 40.7 GiB; raw used 76.7 GiB |

**Stray cost at scale (g06b):** 109.5 GiB of strays held for 3650 d on a 636 GiB cluster. They came from size-1 fill pools moved by g06 (i)'s out/in cycles and r06's autoout. The only way out was root shortening a window, which worked as designed (rc-space A: every OSD logged `policy shortened pool=N T1 315360000s->300s`, WRN).

### 5.5 Deep-fsck time before and after release

| When | Deep fsck per OSD |
|---|---|
| before the large release (45–57 k meta objects) | 1901–2535 s |
| after it (2.6–5.3 k) | 297–771 s |
| r06 runs (during the 11-18 regrowth) | 1070–2511 s |
| after policy C, r03 batch (2026-11-21) | 179–382 s |
| r09 batch (2026-11-20) | 750–1255 s |

### 5.6 Deletion counters against the client op log (r09)

`r09-counters-20261120T205008.json`, on b58dd6c: **every counter row matches the model**: delete, recovery, stray, retire, overwrite objects and bytes. Getting there took three harness corrections, none in the counters:
- the retainer's SIGKILL lost its unflushed interval, as design §8 allows; the retainer is now stopped with SIGTERM;
- each put creates 2 creation records, which are counted as objects with 0 bytes;
- a recovery delete on the retainer when it rejoined;
- per-OSD epoch phases: the epoch-room fix in `rc_wait_new_epoch`.

The first failing results are kept: `…T014534`, `…T201444`, `…T185014`.

### 5.7 o07 trim time

Trim of 768 clones from a 1 GiB image, measured from `rbd snap purge` until no clone is left:

| Build | Trim | Copy share |
|---|---|---|
| pgd (OW_REPORT, o07 row) | 80 s | (no overwrite retention) |
| ow (OW_REPORT, o07 row) | 388 s | 100 % |
| rc, busy cluster (`o07-20261124T142704`) | 307 s | 0 % |
| rc, quiet cluster (`o07-20261125T130514`) | **288 s** | **0 %** |

Clone zero-copy removed every copy byte, and trim is 26 % faster than ow at the same size. That is still **3.6× pgd's**, short of design §7's target "near pgd's". I have not measured where the remaining time goes. Candidates are the reference-range bookkeeping and record omap writes per clone (inferred). Debug build, one host, HDD.

## 6. Findings during the runs

### 6.1 The store wedge after BlueStore ENOSPC (ow, and rc before `e94457e`)

After a FULL_TRY push to BlueStore ENOSPC, RocksDB compaction ran out of space. The deep fsck aborted (`BlueRocksEnv.cc:30`), and the OSD no longer started (`_open_db`). This happened on 2026-11-22 and again on 2026-11-23. The vault was intact (scan s4), but the reclaimer needs the OSD running. Fixed by §2: on `e94457e`, X never reached ENOSPC.

### 6.2 `tell assert` / `tell abort` (r11, first rc run)

See §1.11. Deployment rule (§8): the local `ceph.conf` sets `debug_asok_assert_abort = false`. vstart's default is true (`/data/zc/ceph.conf:23`). The rc build pins it anyway.

### 6.3 LogClient race at start (`07649e6`, fixed in `54e25ff`)

The iso OSD crashed after r11 on `07649e6` with `LogClient.cc:241 FAILED ceph_assert(num_unsent <= log_queue.size())`.

The cause (code verified, causation **inferred**): the reclaimer's first policy load logged to the cluster log before `monc->init()` and `update_log_config()`. With `log_to_monitors` still false, `LogChannel::do_log` takes a sequence number without queueing (`LogClient.cc:181–185`). The next queued entry then asserts at the next tick. Any later clog entry triggers it: a policy change, the vault warning, or a guard refusal, which Ceph credentials can cause.

It affects availability only; the vault is untouched. Fixed by starting the reclaimer after `update_log_config()` (`54e25ff`). It has not recurred since.

### 6.4 mClock drain hang after a backward wall-clock step (vanilla)

An OSD whose wall clock stepped +3 d and back hung in `OSD::shutdown` → `ShardedThreadPool::drain()` (`common/WorkQueue.cc:405`, verified). A limit-throttled mClock request tagged by `CLOCK_REALTIME` (`dmclock_util.h:39`, verified) sat in the future. This is vanilla code; inferred to affect any OSD on a real backward step. r03's `stop_x` falls back to SIGKILL after 120 s and records it.

### 6.5 Tool clashes on node5

- **libfaketime 0.9.10 with tcmalloc:** every tcmalloc-linked binary segfaults under it, python with tcmalloc preloaded included. r03 uses libc-malloc builds of the same commits (`ceph-osd.rc-libc`, `ceph-osd.ow-libc`) for the faked starts only.
- **The wrong `ceph-conf` on PATH:** the distro `/usr/bin/ceph-conf` loaded with the dev `libceph-common` (via `LD_LIBRARY_PATH`) hangs or aborts. Only `ceph daemon` uses it. Fixed in `scripts/lib.sh` (`PATH=$CEPH_BUILD/bin:$PATH`) and backstopped with a timeout and retry.

### 6.6 Harness faults

Listed for completeness; each is fixed and logged in `notes/log.md`:
- r05 and r04 under `pipefail`;
- the vault-warning ratio after the large release (r07);
- the r08 timing, then the r08 redesign;
- r06's control pool and mount wait;
- r06's missing noout, which caused autoout and strays;
- `wait_clean` taking "backfill full" for backfill;
- the r09 model;
- r07 real-full's s5 check;
- the o-scenario harness assuming one wall-clock epoch for all OSDs, and writing into the frozen `results/ow/` (fixed before the regression).

## 7. Text the paper can use

**The reclaimer.** Release runs as a thread inside each OSD. It finds vault entries by scanning the meta collection's vault namespace, and it releases an entry only when its effective expiry has passed. Effective expiry is the maximum of the entry's own expiry and that of every older entry of the same object on that OSD. Own expiry is the entry's vault time plus the window for its pool and role, read from the policy file at every pass. Release is throttled and bounded per pass. Nothing released is re-retained. A retired collection is released object by object, marker last, and resumes after a crash without double frees. Nothing in the decision reads fullness, so pressure can never bring a release forward.

**The vault clock.** Each OSD keeps vault time V from `CLOCK_MONOTONIC_RAW` × 0.999, with a persisted high-water mark H and a lease L. V never passes H, it holds for L after every restart, and downtime does not count. Wall-clock and NTP steps have no effect. Under ±3-day steps the ow build lost a retained epoch-start state and the rc build lost nothing. Entries store their vault time, never their expiry, so a later policy change applies to existing entries.

**The policy file.** One root-owned file (`root:root 0644`, every parent directory root-owned and not writable by others) sets per-pool-ID windows (T1, T2, T3) for primary, retainer and other roles, plus global and per-pool freeze. If the file is missing, malformed or writable by anyone but root, the OSD releases nothing and raises a cluster warning. The file is re-read on a timer. No Ceph command and no non-root signal reloads it. Root may lengthen or shorten windows; a shortening is logged as a cluster warning, also across a restart.

**Fail-closed.** Vault bytes are allocated space and count toward fullness. A FULL cluster releases nothing early. Retention changes the space cost of an overwrite: vanilla Ceph admits non-growing FULL_TRY writes on a FULL pool because they free what they replace, but a retaining OSD keeps the replaced bytes. The rc build therefore treats a write into existing bytes as growth while retention is on, and refuses it with ENOSPC on a FULL pool and at the failsafe. Deletes stay admitted and are zero-copy moves. A full cluster then stays available for deletes and reads, and the way out is root's: shorten a window or unfreeze, and release frees the space.

**Locked options and the command guard.** In an OSD, every option that affects retention, release, store integrity or code loading is read only from the local `ceph.conf`. MON values are ignored, and runtime changes are refused. Every tell or admin-socket command that destroys data or writes the meta collection outside the PG path is refused. With Ceph credentials alone, retention cannot be turned off. Within the tested command surface (r11), no data destroyed through Ceph becomes unrecoverable before its window expires. Residual gaps:
- omap and xattr overwrites are not retained (out of scope for this phase);
- whoever controls the orchestrator can rewrite the local conf and the policy file, and can restart OSDs with other binaries (deployment rule 2);
- FULL_FORCE writes, and writes that claim to come from an MDS, skip the pool FULL check, so they can push a retainer to BlueStore ENOSPC (§2.4). That is an availability gap, not a loss: the vault of a wedged store stayed readable offline (§6.1).

## 8. Deployment rules

1. **Local `ceph.conf` on each OSD host** sets every `rv_*` option and `debug_asok_assert_abort = false`. Never set them through the MON (they are ignored there anyway).
2. **No cephadm, or a locked-down orchestrator.** Whoever can rewrite the local conf or the policy file, or restart the OSD with other binaries, is root.
3. **No downgrade within a window.** A pre-rc OSD on a vault store has no reclaimer, and a vanilla OSD deletes retired collections at boot (PGD_REPORT §3.2).
4. **Never open a store with an rc binary, tools included, and then run a pre-rc OSD on it.** The rc mount starts the store's vault clock. A pre-rc OSD then makes legacy entries whose `legacy_vt` predates them, and `epoch_min` can collide with ow record epochs. Seen in the large release: rc-tool scans on 2026-11-16 had already started the clocks. By the first rc boot they were 626–1276 s of vault time past `legacy_vt`, so T1 had to be raised to keep every legacy entry's full window.
5. **The policy path and every parent directory are root-owned**, and the file is mode 0644.
6. **No FULL_FORCE clients on retaining pools**, except root during recovery, and no CephFS or MDS caps on them (§2.4). Ceph cannot enforce this rule: any client can set FULL_FORCE, and a client can claim the MDS exemption through its reqid. What it protects is availability: a retainer pushed to ENOSPC can wedge (§6.1). The vault itself is not at risk.
7. **Plan release throughput:** about 29 objects/s per OSD with the default throttle. The 10-minute bound is stated for up to 10,000 due objects per OSD.
8. **Stray cost:** size-1 pools and out/in cycles leave whole stray copies under T2 (here 109.5 GiB). Choose T2 with that in mind.

## 9. What remains for dynamic windows

The three hooks are built:
1. **Deletion time, never expiry, is stored:** `rv.vt` on every entry, `vt=` on markers, and a record's epoch end. Expiry is computed from the policy at every pass.
2. **Effective window = max over all rules:** the reclaimer computes each item's window as a maximum, so far over the role windows of a record created or extended under several roles. A dynamic rule plugs in there (`RVReclaim.cc`, the window computation) and can only lengthen.
3. **Per-pool deletion counters:** per vault hour, by kind, on retaining OSDs, durable in `rvctl_counters`, exposed through `rv counters dump` and perf counters. r09 matches them against the client op log. A deletion-driven extension would read these.

Out of scope and not built: deletion-driven extension, access-based terms, automatic freeze on control-plane events.

## 10. Remarks on the frozen criteria

- **Fail-closed (r07):** the wording "until the failsafe ratio drops all writes" assumed vanilla drops FULL_TRY writes at the failsafe. It does not (`PrimaryLogPG.cc:2110–2111`). Under retention, FULL_TRY writes then grow the store to ENOSPC and can wedge it (§2). With Vlad's approved change (§2.3) the intent is met and stronger: those writes are refused once FULL. The ow and first rc results are kept as evidence.
- **Release bound:** stated for ≤ 10,000 due objects per OSD. Larger backlogs (rc-space C, the large release) release late but completely. The bound should be stated with the throughput.
- **r08's stray-rule check** as first scripted was stricter than the rule (§1.5).
- **Capacity under failures (o06):** "one *epoch-start* object size per promoted OSD per epoch" names the wrong size. A promoted OSD's first record captures the object at the takeover (OW_REPORT §1.2), so the bound the mechanism gives, and o06 measures, is one object size at the takeover. Three OSD-runs exceed the wording, and none exceeds the restated bound (§1.14). Making the wording hold needs a role handover, which is a replication-message change.
- **o07 `epoch_fit`:** the regression entry inherits the ow harness's check that the trim fits one epoch on every OSD. Under rc's per-OSD vault clocks, whose phases differ by design, only about `es − phase spread` is available, and the harness promises 60 s. The check should be per OSD, or the epoch for o07 longer than the trim plus the spread (§1.13).
- **Regression scrub wait:** `deep_scrub_all` assumed deep-scrub stamps never lie in the future. r03's faked clocks broke that for three days (§1.12). It is now fixed in the harness.

## 11. Patch series

`ceph-patch/rc/`: 21 patches, v19.2.3 → `e94457e`. 0001–0013 are the ow series (`ceph-patch/ow/`), and 0014–0021 are the rc commits of §3: `72b3b13`, `e199c10`, `50de50a`, `b58dd6c`, `c4c5720`, `07649e6`, `54e25ff`, `e94457e`. `ceph-patch/README.md` has the rc paragraph.

**Clean rebuild check (2026-11-24, node5):**
- The series was applied to a clean v19.2.3 checkout (`/data/verify-ceph`, branch `verify-rc`). It reproduces commit `e94457e` and tree `8b8107af…` exactly.
- Fresh build dir with the 93 options of `/data/ceph/build`, plus `ENABLE_GIT_VERSION=OFF` and `WITH_TESTS=ON`. cmake took 34 s, and `ninja ceph-osd ceph_test_objectstore` took 516 s, rc 0.
- The binary has 16 `replicavault` strings, sha256 `e0369930303c1812`. It is not byte-identical to the working build, because Debug binaries embed source paths, as for zc and pgd.
- Units:
  - **42/42** with `--plugin_dir build-rc/lib`: `results/rc/unit/RVReclaimTest-RVOverwriteTest-RVMoveTest-verify-rc-e94457e-20261124.gtest.txt`.
  - My first run, without `--plugin_dir` (which the README requires), was 40/42: the two compression cases failed because no compressor plugin loaded. It is kept as `…-noplugindir-20261124.gtest.txt`.
  - The build log is `verify-rc-build-20261124.log`.

Deployment: the series installs `bin/ceph-osd.rc` with its `.commit` file. The policy file is `/etc/ceph/replicavault-policy.conf`, `root:root 0644`, re-read every 30 s (§8).

## 12. Recommendation

**Decision (Vlad, 2026-11-26): go.** Fixed-window release is v1, and both deviations below are accepted:
1. **The restated capacity bound:** over-retention under failures is at most **one object size at the takeover, per promoted OSD per epoch**. It replaces the frozen wording "one epoch-start object size per promoted OSD per epoch" (§1.14, §10).
2. **o07's `epoch_fit` failure** is accepted as a limit of the harness. The snapshot-clone condition is met (§1.13).

My recommendation, as reviewed: **go: fixed-window release as v1, with two deviations from the frozen gate stated plainly.**

What the evidence supports:
- **The reclaimer never releases early.** That holds under every attack the gate names: clock steps, restarts, policy tampering, rv_* through Ceph, and a real FULL cluster. A Ceph admin cannot turn retention off or remove a vault entry (r11). This is the condition the gate says must never be cut, and it is met.
- **Release works and returns space.** Release resumes after a crash without double frees. Restore of unexpired entries is exact after partial release. Deletes, records, strays and retired collections are all released.
- **Clone retention is zero-copy** (0 % against OW's 100 %).
- **The regression passes,** apart from the two items below.

The two deviations, neither a safety failure:
1. **Capacity under failures (§1.14):** over-retention under failures is bounded by one object size at the takeover, not at the epoch start. Fixing it needs a role handover in replication messages, which is out of scope. I'd state the bound as measured in the paper and leave the handover to v2.
2. **o07 `epoch_fit` (§1.13):** a limit of the harness under per-OSD vault clocks. The clone condition itself is met. Trim (288 s) is 3.6× pgd's. I'd report that as a performance limit, not claim "near pgd".

Open items, for Vlad's call:
- **r-scenarios on earlier commits:** closed. r01, r05, r06 ×3 and r03 part B were rerun on `e94457e` and pass (§1). r02, r09 and r10 were skipped by Vlad's decision (2026-11-26) and stand on `b58dd6c`. r08 ran on `e94457e` in the regression. r03 part A (the ±3 d steps) needs the libc and libfaketime builds, so it stands on `c4c5720`.
- **Release bound and throughput (§1.2, §5.3):** the bound holds for 10,000 due objects per OSD, at about 29 objects/s per OSD. Larger backlogs release late, but completely.
- **Clock-lead consequence:** an rc tool starts the vault clock (§8 rule 4).

Vlad's decision is recorded at the top of this section.
