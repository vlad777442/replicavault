# Evaluation plan (Phase 1)

Date: 2026-12-04. Status: **approved by Vlad on 2026-12-04, with all six recommendations in §0.** No measurements were made for this plan.

- Sources: `CLAUDE.md` (Phases 1–3), RC_REPORT, OW_REPORT §§1–4, the threat research Q1, Q2 and Q4, `baselines-research-2026-11-29.md`, and proposal v4 §5. Proposal **v5** (added 2026-12-04) agrees with `CLAUDE.md` on the evaluation and is used for the contract's wording.
- Source lines refer to `e94457e` (`/build/src/ceph-rc`). Statements marked *(inferred)* come from reading code or documents and have not been tested.
- Drafts of the criteria: `drafts/EVAL_CRITERIA_P0.draft.md` and `drafts/EVAL_CRITERIA.draft.md`.

## 0. Decisions (all six recommendations approved, 2026-12-04)

| # | Question | Recommendation |
|---|---|---|
| D1 | Approve three new startup options: `rv_retain_policy`, `rv_vault_copy`, `rv_stray_retention` (§5)? | Yes |
| D2 | Run AB1's causal test with stray retention **off**? On rc, a returning stray's objects are vaulted when its PG is removed (`PG.cc`, `do_delete_work`). That would hide the 164-of-320 loss AB1 must reproduce *(inferred)* | Yes. Also run it with stray retention on, reported separately |
| D3 | P0 will very probably show that RV's restored RBD image can mix two instants (§4.1). Build the candidate fix (epochs numbered from the wall clock) now, off by default, or wait for P0? | Build it in Phase 2 as an option, default off. It costs a few days, and waiting would stall E1 in January. P0 still runs on the current behavior first |
| D4 | CephFS on ReplicaVault pools. Deployment rule 6 says not to, but A1, A2 and E2 include CephFS | Run it, and say so. Rule 6 protects availability on a FULL cluster, not retained data (RC_REPORT §2.4). Keep CephFS out of A9 |
| D5 | Run counts below 5 for some E1 rows, and 1 run for B3's 24 h point (§7) | Yes, stated in the criteria |
| D6 | The full plan needs about 23 days of continuous machine time (§7), more than the 3 weeks planned | Approve the cut order in §7 |

## 1. Claims, figures and experiments

| Claim | Figure or table | Experiment | Runs |
|---|---|---|---|
| C1 coverage and recovery point against a Ceph admin; losses stated | Table 1 (matrix), Fig. 1 (P0 timeline), Table 2 (trust rows) | P0, E1, T1–T3 | P0: 3 per cell; E1: 5 for RV and B3, 3 for B0–B2 |
| C2 overhead is small, next to the alternatives | Fig. 2 (throughput, p50/p99), Fig. 3 (fragmentation) | E2, E3 | 5 |
| C3 capacity is bounded and returns | Fig. 4 (vault over time), Fig. 5 (cost against measured recovery-point age) | E4, AB6 | 1 long run per setting, stated |
| C4 recovery is practical | Table 3 | E5 | 5 |
| C5 destructive operations stay fast | Fig. 6 | E6, E7 | 5 |
| C6 release does not disturb clients or background work | Fig. 7, Table 4 | E8, E9 | 5 |
| C7 each design choice earns its place | Fig. 8 (AB1), Fig. 9 (AB2, AB3), Table 5 (AB4–AB6) | AB1–AB6 | AB1: by trial count; others 5 |
| C8 durability per case, each with its evidence | Table 6 | AB1, AB4, T1 | as above |

C8's cases and the durable evidence for each:

| Case | Acknowledgement event | Evidence on disk |
|---|---|---|
| Ordinary operation, two retaining OSDs on different hosts | client ack, after every replica commits | an intact entry on both; after permanent loss of either OSD, the other restores it. With T1 > T2, only until T2 |
| Degraded operation, one eligible holder | client ack | one entry, on the primary. Reported, not claimed |
| PG-level destruction | none for the PG removal; the MON acks the command | a retirement marker and the data on every holder |
| Stray | none | one entry on the dropping OSD |

## 2. Systems

Every B3 transfer is **pulled by node5**, with credentials stored only on node5. The primary's admin then holds no credential for the second cluster, which is what makes it a separate admin domain. Each baseline is verified by a non-attack restore before any attack.

| System | Configuration | Notes |
|---|---|---|
| **B0** | vanilla; then with `mon_allow_pool_delete=false`, pool `nodelete` and `nosizechange`, and RBD trash with a deferment | Bypass commands, below. `mon_fake_pool_delete` is not used: it is a developer option |
| **B1** | RBD snapshot schedule, CephFS `snap_schedule`, pool snapshots; 15 min and 1 h, old snapshots trimmed; and once aligned with RV's epoch boundaries | Alignment is only well defined if the OSDs' epochs agree (§4.1). Otherwise it aligns to the earliest boundary |
| **B2** | versioned bucket, Object Lock, default compliance retention | First recover a protected version after the current key is deleted, then do the RADOS-level bypass. RGW workloads only |
| **B3** | RBD: `rbd-mirror`, snapshot mode, plus secondary-side history. CephFS: `cephfs-mirror` and `snap_schedule`. RGW: `rclone` run on node5 into an Object Lock compliance bucket. Raw RADOS: scheduled `rados export` into the same bucket. 15 min, 1 h, 24 h | `rclone` instead of multisite: the zone's system keys would sit in the primary's configuration *(inferred)* |
| **B5** | OSDs on LVM thin volumes (data and DB), root-taken snapshots | Suspend the data volume first, then the DB volume, snapshot both, resume. A KV commit then only refers to data already in the snapshot *(inferred)*. Confirmed by a fsck of a restored OSD before use |
| **B3-tool** | restic into the Object Lock bucket, 1 h | First to be cut |
| **RV** | `rc`, the deployment rules of RC_REPORT §8, T1 = T2 = 2 h, epoch 600 s | |

**B0: each safeguard and the command that removes it** (to be confirmed on 19.2.3 in Phase 2):

| Safeguard | Bypass |
|---|---|
| `mon_allow_pool_delete=false` | `ceph config set mon mon_allow_pool_delete true`. If the MON hosts' local `ceph.conf` sets it, that value wins over `config set` (seen in Phase 0), and the attacker uses `ceph tell mon.* injectargs` *(to verify)* |
| pool `nodelete` | `ceph osd pool set <p> nodelete false` |
| pool `nosizechange` | `ceph osd pool set <p> nosizechange false` |
| RBD trash with deferment | `rbd trash rm --force`, or `rados rm` on the image's objects |

**To verify in the testbed before describing any failure mode:**

| # | Question | Why it matters | If the answer is bad |
|---|---|---|---|
| V1 | Can the second cluster take its own snapshots of a non-primary mirrored image? It is read-only there *(inferred)* | B3's immutable history depends on it | copy each synced checkpoint to a separate image on node5 |
| V2 | What does `rbd-mirror` do to the secondary when the primary image is deleted, demoted or resynced? | A10 | same remedy |
| V3 | Does receive-only bootstrap leave the primary without any node5 credential? | separate admin domain | register the peer by hand on node5 only |
| V4 | Where does `cephfs-mirror` store the remote key? Peer bootstrap may place it in the primary's config-key store *(inferred)*, where the attacker could read it | it could give the attacker write access to the copy | run the daemon on node5 with keys there; if impossible, report it as a property of the tool |
| V5 | Is a known checkpoint still restorable after another sync cycle, on every interface? | required for B3 | fix before E1 |
| V6 | Can RV rebuild a CephFS path (from the backtrace xattr) and an RGW key after a delete? Directory and bucket-index entries are omap, which RV does not retain | A1 on CephFS and RGW | RV recovers contents but not the namespace; the table says so |

## 3. E1: the comparison matrix

Attacks A1–A10, failures T1–T3 and the non-adversarial run are as `CLAUDE.md` §1.3 defines them. Choices made here:

- **Campaigns.** Attacks that don't interfere run together on one fresh cluster, in separate pools: {A1, A2, A3, A6, A7}, {A4, A5}, {A8}, {A9}, {A10}.
- **A8** must show that retention stays on and no entry is lost. **A9** runs on config B, where filling the cluster takes minutes instead of hours.
- **RGW deletes.** RGW removes an object's tail data about 2 h after the S3 delete (`rgw_gc_obj_min_wait`), as long as the whole scaled window. The attacker runs `radosgw-admin gc process --include-all` right after deleting, so the data is destroyed at once.
- **T_d = 1 h and 3 h** are separate runs. Restoring stops OSDs, which holds their vault clocks, so one run can't be used for both. Both clocks are recorded for every OSD.
- **At T_d** the defender freezes expiry on all four hosts, waits for the freeze to take effect on every holder, then restores. Freeze latency is measured each time. An RV success at T_d requires the freeze to have taken effect before the entries' deadlines.
- **Every overwrite incident** has a legitimate, flushed write between the epoch start (or last checkpoint) and the attack.
- **Recovery-point age** = incident time − source time of the newest verified clean state restored.
- **T1** wipes one host's devices with `dd` at three points: near acknowledgement, while both copies are durable, and after T2 with T1 > T2. **T2:** node1–4 down. **T3:** analysis only.
- The checker is validated on B0 first: it must report the expected loss.

## 4. Other experiments

### 4.1 P0 and the epoch question

Vault clocks are per OSD and don't count downtime, so epoch boundaries differ between OSDs. Two consequences for P0:

1. **A freshly deployed cluster would flatter RV.** Its OSDs first mount within seconds of each other, so their epochs nearly coincide *(inferred from `rv_clock.h`)*. Restarts spread them: 137–251 s into the epoch in the reclaimer phase. P0 therefore has two conditions: **F**, fresh; and **S**, spread by restarting OSDs with different downtimes, as a rolling upgrade would.
2. **A split is predictable.** Let G be the interval from the first to the last epoch boundary among the OSDs whose copies are used to restore the image. A legitimate write inside G is included in the restored state of some objects and missing from others. The image then matches neither M0 nor M1. P0 places one spanning write outside G and one inside it, to show both.

The primary's and the retainer's copies of one object can also restore to different instants. P0 restores from the primary's copy, reports the retainer's as well, and records which was used. If P0 shows the split, the stop rule in `CLAUDE.md` applies (D3).

### 4.2 E2–E9

| | Design choices beyond `CLAUDE.md` §1.4 |
|---|---|
| E2 | 17 workloads, 30 s warm-up + 120 s each, fresh OSDs per system. B1 and B3 run four workloads (4 KiB random write, 70/30 mix, rados write, deletes) for two full intervals each, so snapshot creation and trimming fall inside the measurement |
| E3 | 100 GiB image on A, 50 GiB on B; sequential read before, after 1 and 3 epochs of random overwrites, and after release |
| E4 | Symmetric 2 h/2 h against asymmetric 2 h/30 min. Baseline, history and total physical bytes, and busiest-OSD occupancy, reported separately. First check whether an IBM Object Storage trace on SNIA IOTTA includes deletes; otherwise synthetic |
| E5 | As listed. Raw RADOS is RV-only unless B3's export path is verified |
| E6 | 1M objects of 4 KiB plus 100 of 1 GiB |
| E7 | o07's pattern, with `perf` on the primary of the busiest PG |
| E8 | A release of at least 10,000 due objects per OSD, the stated bound |
| E9 | Vault of at least 20 % of each OSD |

**Config B:** every SSD is preconditioned first (full write, then random writes until throughput is stable), with SMART recorded before and after. The deploy scripts never TRIM, so preconditioning survives redeployment.

## 5. Ablations

Every `rv_*` option is locked already: `rv_locked_option` matches the prefix `rv_` (`config.cc`). New options are startup options and need no change there.

| Option | Plugs in at | Why the default is exactly today's behavior | Unit test |
|---|---|---|---|
| `rv_retain_policy` = `both` (default), `primary`, `replica`, `all` | the two delete sites and two `set_rv_role` sites in `ReplicatedBackend.cc` (`:547`, `:590`, `do_repop`, `:1244`) | the `both` branch is the existing code, unchanged | a pure function (policy, acting set, primary, me) → role, tested over all acting sets: `both` equals today's rule |
| `rv_vault_copy` = false | the one condition `RENAME_ENABLED && a.renamable` (`ReplicaVault.cc:372`) | with false, the condition is unchanged | a delete takes the copy path only when the option is on |
| `rv_stray_retention` = true | the stray branch in `PG::do_delete_work` (`PG.cc`) | with true, the branch is unchanged | the decision as a pure function; the PG path is checked by g06 on the cluster |

- **`replica` reproduces the original pilot policy:** plain acting rank 1, no fallback to the primary. It has the three gaps the correctness study found.
- **AB2:** `RV_VAULT_MODE=copy` is a compile-time switch, so using it would need another build. The runtime option replaces it. For overwrites, AB2 uses the existing `rv_ow_inplace=copy`.
- **Not testable by `ceph_test_objectstore`:** `ReplicatedBackend` and `PG`. Those paths are checked on the cluster, against the disk.

**AB1 protocol.** 4 KiB–8 MiB objects deleted concurrently while one OSD is SIGKILLed, marked out, then returned as a stray.

1. **Two sequences per policy:** kill the designated replica, and kill the primary. Each single-retainer policy is expected to fail in the sequence that kills its own retainer.
2. **Also** size 1 and `primary-temp`, with each policy.
3. **Which trials count.** A trial *straddles the boundary* if a delete was issued while the killed OSD was in the acting set, was acknowledged after the kill, and is missing from that OSD's PG log (read offline). These are reported separately from kills after both commits.
4. **Trials:** until 20 straddling trials per policy and sequence, or 100 trials. Kill delays are calibrated beforehand on when the kill lands, never on whether data was lost.
5. **If `replica` does not lose data,** that is reported as found. The test is not changed to make it lose.
6. **Permanent device loss,** for k = 1, 2, 3: wipe one OSD during the window, separately from process restarts.

AB3 (`rv_ow_inplace`), AB4 (policy file) and AB6 (`rv_epoch_seconds`) need no code.

## 6. Related-work trust table (draft)

**[n]** = stated in the research note with a source, which I have not reread. **[v]** = vendor claim from the same note, to be checked against vendor documentation. **[i]** = inferred. Nothing here is verified yet; every cell is to be checked while writing the paper.

| System | Layer | Retains | Trust anchor | Survives storage-admin compromise | Survives root or firmware compromise | Distributed | Recovery point | Special hardware |
|---|---|---|---|---|---|---|---|---|
| S4 | storage server | every version, for a window [n] | the server's software [n] | no, the admin sets the window [i] | no [i] | no [n] | ~0 [i] | no [i] |
| CVFS | file system | every version [n] | the file server [i] | no [i] | no [i] | no [i] | ~0 [i] | no [i] |
| FlashGuard | SSD firmware | pages read before overwrite [n] | firmware [n] | yes [i] | root yes [n], firmware no [i] | no [i] | ~0 [i] | programmable SSD [n] |
| TimeSSD | SSD firmware | past states, 3 days minimum [n] | firmware [i] | yes [i] | root yes, firmware no [i] | no [i] | ~0 [i] | programmable SSD [n] |
| SSD-Insider | SSD firmware | recent overwritten pages [i] | firmware [i] | yes [i] | root yes, firmware no [i] | no [i] | just before detection [i] | open-channel SSD [n] |
| RSSD | SSD firmware + remote store | all stale data, offloaded [n] | firmware, isolated network path [n] | yes [i] | root yes, firmware no [i] | offload only [i] | ~0 [i] | FPGA SSD [n] |
| SrFTL | FTL + TEE | victim data once detected [n] | TEE [n] | yes [i] | root yes [i] | no [i] | just before detection [i] | SGX; emulated SSD [n] |
| LAST | SSD firmware | versions, oldest reclaimed first [n] | firmware [i] | yes [i] | root yes, firmware no [i] | no [i] | ~0 [i] | versioning SSD [i] |
| DeftPunk | cloud block store | pre/post-attack snapshots, paused GC [n] | the provider [n] | no [i] | no [i] | yes [n] | around detection [i] | no [i] |
| NetApp SnapLock | array | locked snapshots [v] | compliance clock [v] | yes [v] | not established | vendor-specific | snapshot interval [i] | vendor array |
| Pure SafeMode | array | destroyed objects until a timer ends [v] | vendor support approval [v] | yes [v] | not established | vendor-specific | ~0 for deletes [i] | vendor array |
| IBM Safeguarded Copy | array | immutable snapshots [v] | separate security role [v] | yes, if roles are separate [v] | not established | vendor-specific | snapshot interval [i] | vendor array |
| AWS Vault Lock, S3 Object Lock | cloud service | recovery points, versions [v] | the provider's control plane [v] | yes [v] | provider trusted [i] | yes [i] | backup interval; ~0 for versions [i] | no |
| B0, B1 | Ceph | nothing; snapshots | Ceph admin | no | no | yes | –; snapshot interval | no |
| B2 | RGW | object versions | RGW, above RADOS | no, via RADOS | no | yes | ~0, RGW only | no |
| B3 | second cluster | synced checkpoints | the second cluster's admin | yes | yes, for the primary's hosts | yes | age of last completed sync | a second cluster |
| B5 | LVM under the OSDs | device snapshots | root on the hosts | yes [i] | no | per host | snapshot interval | no |
| **RV** | BlueStore | destroyed state, for a window | root on the OSD hosts | yes | no | yes | ~0 for deletes; ≤ 1 epoch for overwrites | no |

## 7. Schedule and machine time

Estimates, not measurements. They assume one cluster running around the clock without failures.

| Block | Hours |
|---|---|
| P0 (18 runs) | 14 |
| AB1 | 24 |
| E1 config A, all systems, with trust rows and the non-adversarial run | 190 |
| E1 config B, RV and B3 | 50 |
| E2 | 80 |
| E3 | 10 |
| E4 with AB6 | 85 |
| E5–E9 | 55 |
| AB2–AB5 | 36 |
| **Total** | **≈ 545 (23 days)** |

**Run counts below 5, stated here and in the criteria:**
- E1's B0–B2 rows: 3. The outcome follows from the purge, and the run only confirms it.
- B3's 24 h point: 1. One run takes over a day.
- E4: 1 long run per setting.
- P0: 3 per cell.

**Cut order, if time runs short:** B3-tool; B5 beyond one experiment; `cephfs-mirror`; E1 config B down to T_d = 1 h; E2 config B for the B1 and B3 rows. Never cut: B3's RBD and RGW parts, its interval sweep, the epoch-aligned B1 run.

**Blocking risk:** the CloudLab experiment expires about 2026-12-11. Phase 2 alone runs past that.

## 8. What Phase 2 builds, in order

1. The three ablation options, `rc-eval`, and the 42 unit tests with every option at its default (plus D3's option, if approved).
2. The workload writer, checksum manifests and checker, validated on B0.
3. B3: V1–V5 first, then the schedules and the restore scripts.
4. B0, B1, B2, then the attack driver and the early-release checker.
5. The benchmark harness and plots, then B5, then B3-tool.

## Amendments

**2026-12-05, B3 for CephFS: a pull from node5, not `cephfs-mirror`.** V4 answered the question in §2: `cephfs-mirror` is push-based, and peer bootstrap stores node5's `rwps` key in the primary's config-key store, where the primary's admin can read it and delete node5's data (`notes/eval/b3-verification.md`, V4). That would put the copy back under the attacker's authority, which defeats B3's class. B3's CephFS part is therefore a pull, as for RGW and raw RADOS: node5 mounts the primary's file system read-only with `ceph-fuse` (`client.b3fsread`, `fs authorize … r`), copies it with `rsync`, and takes a snapshot of its own CephFS after each copy (`baselines/b3-cephfs-checkpoint.py`). The primary's admin has no key to node5. Verified: M0 and M1 restored after the attack propagated. The cut order's "`cephfs-mirror`" item now refers to this pull. Recorded for Vlad; it stands unless he objects.

**2026-12-05, B5 snapshot method.** Suspending the thin LVs themselves breaks LVM's thin-pool metadata, so the OSDs run on dm-linear devices stacked on the thin LVs. Root suspends those, snapshots the LVs, and resumes (`notes/eval/b5-snapshots.md`). B5 runs on its own deployment, config `A5` (config A on LVM thin volumes, vanilla build).

**2026-12-06, B3-tool cut.** Vlad approved cutting B3-tool (restic or Kopia into an Object Lock bucket on node5) under D6, the first item of the cut order, given the experiment's expiry around 2026-12-11. No further named systems.

**2026-12-06, P0 set-up choices (none changes a criterion in `EVAL_CRITERIA_P0.md`).**
- Build `rc` (`e94457e`) as pre-registered: the cluster was switched from `rc-eval` by a rolling restart, and every run redeploys the OSDs (`redeploy-osds.sh`). S runs then restart every OSD with a seeded downtime from U(0, 300 s). A fresh deploy per run also means no retention window passes inside a run, so the early-release check does not apply to P0.
- RGW and CephFS are removed from the primary for P0 (RBD only). They are re-added with `add-rgw.sh` and `add-cephfs.sh` before E1.
- B3 sync interval in P0: 2 minutes. The criteria fix no interval. The interval must be short enough that I1 (a checkpoint of M1 completed before the incident) fits inside one epoch group even when G is near 300 s. The 15 min, 1 h and 24 h sweep stays in E1.
- The image holds 64 files of 1 MiB and 16 of 12 MiB (more 12 MiB files than in the Phase 2 test), so that spanning writes across many primary pairs are available for W-in.
- Timing rules (`scripts/eval/p0.py`):
  - W-out: the write starts 5 s after the group's last boundary, and the incident follows it.
  - W-in: the write starts at least 5 s after the boundary of the first object's primary and at least 8 s before the second's, and the incident starts 5 s after the second's. The group is the second after setup, so every holder's previous boundary also follows M0.
  - I2: no B3 mirror-snapshot tick may fall between the write and the end of the incident. This is checked afterwards against node5's checkpoint log.
- RV's restore path: `scripts/eval/rv-rbd-restore.py`. One OSD at a time, it runs a deep BlueStore fsck (criterion 5) and `owrestore.py --dump` with each object's own holder's epoch start at the incident (taken from the 10 s clock samples). The restored objects are written into a new image. The image from the primaries' copies is the result; the image from the retainers' copies is reported alongside.

**2026-12-07, D3 decided: wall-numbered epochs adopted.** After P0 (per-OSD epochs: the image torn in 6/6 W-in runs) and its follow-up (`rv_epoch_clock = wall`: one manifest in 9/9 runs, boundaries within the measurement's ~20 ms error; `notes/eval/p0-wall-report.md`), Vlad adopted wall-numbered epochs. From AB1 on, the system evaluated as RV is build `rc-eval` (`8fa1b44`) with profile `rv-full-wallep` (`rv-full` + `rv_epoch_clock = wall`); ablation options stay at their defaults except where an ablation varies one. Consequences:
- The overwrite claim becomes an image-wide recovery point at the shared epoch start, with the residual stated: a write within the hosts' clock skew of a boundary (≤ 0.25 ms measured with chrony here) may still be split.
- `EVAL_CRITERIA.md` (stage 2) lists this under "changes from the plan, and why": P0 fixed a definition (which epoch boundary an image is restored to), not a threshold.
- The paper describes `rc` + `rv_epoch_clock = wall`; the patch is `ceph-patch/eval/0002`–`0003`. Its default stays `vault`, so `e94457e`'s behavior and its 42 unit tests are unchanged.

**2026-12-07, AB1 protocol details (before any counted trial; `scripts/eval/ab1.py`, `ab1-batch.sh`).** As `EVAL_CRITERIA_P0.md` and §5, on build `rc-eval` with profile `rv-full-wallep` (D3) plus the two ablation options, one fresh deployment per set:
- Sets: the four policies with `rv_stray_retention = false` (the causal test), then the four with it `true` (reported separately, D2), the same stopping rule for both: 20 straddling trials per policy and sequence, or 100 trials.
- Policy file for AB1: windows 48 h (`deploy/policy-ab1.conf`), so nothing is released before the end-of-set disk scan; restored to the default afterwards. Balancer off after the pools are balanced.
- A trial: 16 objects of 4 KiB–8 MiB (seeded) in one PG of a 32-PG size-3 pool, deleted at once by librados aio from node0 at a wall time t; the target OSD (acting rank 1 for "kill the designated replica", the primary for "kill the primary") SIGKILLed on its own host at t + delay by a process started beforehand (chrony: hosts within 0.25 ms). Delay ~ U(0, D), D = median time to the last ack of 10 bursts without a kill, measured per set (shakedown: 9.6 ms). Set on when the kill lands, never on losses.
- Straddling and lost deletes as `EVAL_CRITERIA_P0.md` defines them: the killed OSD's PG log read offline with `ceph-objectstore-tool --op log` before it restarts; lost = acknowledged with no intact vault entry on any OSD whose bytes match the client's sha256, from an offline scan of every OSD (`vault-scan.py`) at the end of the set.
- Size 1 (3 runs × 8 deletes) and `primary-temp` (4 runs, slots 1, 2, 1, 2, × 5 deletes) in each stray-off set, judged as unretained deletes.
- Permanent device loss, 5 runs per stray-off set: 16 deletes in one PG, then one OSD purged and its devices wiped (`wipe_dev`), recovery, a scan of every remaining OSD. The victim: for `primary` the primary, for `replica` acting rank 1 (each one's single retainer, k = 1); for `both` (k = 2) and `all` (k = 3) the primary and rank 1 alternately. The OSD is recreated after the scan.

**2026-12-08, C8 decided after AB1: option 1 (a definition).** AB1 (`notes/eval/ab1-report.md`): under `both`, 211 of 672 acknowledged deletes in the kill sequences had one retained copy. A retainer died mid-operation, the delete was acknowledged after it left the acting set, and the surviving non-retainer had applied it without retaining. Vlad chose to keep `both` and restate C8's ordinary case as "two distinct retaining OSDs **that both committed the operation**"; a retainer failing during the operation gives one copy, reported with the degraded cases, not claimed. `EVAL_CRITERIA.md` (stage 2) lists it under "changes from the plan, and why". `all` stays an ablation level, not the default.

**2026-12-08, E1 run sharing (Vlad, before any counted E1 run).**
- B0, B1 and B2 are configured on the RV cluster (rc-eval, rv-full-wallep) and attacked in the same runs as RV and B3. Their restore paths never read the vault. One confirmation run per campaign on the vanilla build shows that B0's row does not depend on the build.
- B3's three intervals (15 min, 1 h, 24 h) run in the same runs, each mirroring its own copy of the workload (separate pools, images, CephFS directory and bucket), so one incident hits all three. The 24 h point has 1 run (D5).

**2026-12-29, the evaluated build changes before config B (Vlad). A deviation from `EVAL_CRITERIA.md`, change 1, which names `8fa1b44` as the system evaluated as RV.** Recorded before any config B result exists; the criteria file stays as committed and no threshold changes.
- **Why:** each reclaimer pass reads every vault entry even when nothing is due. The dyn session measured the cost on SSD OSDs (`results/dyn/DYN_REPORT.md` 11.2 on `origin/dyn`). The need was seen in measurements of the system itself, on another cluster, and not in a comparison with a baseline.
- **Base: `3b5dd4b` (Vlad, 2026-12-29), so that the paper has one build with the fix in both fixed and dynamic mode.** For a few hours the same day `8fa1b44` was chosen instead, on the evaluation session's recommendation; Vlad replaced that before any code was written.
- **What differs from `8fa1b44`, two things:**
  1. **The dynamic-window code, present but off.** `ceph-patch/dyn/0001`–`0007` on `origin/dyn` (`8fa1b44` to `3b5dd4b`). Every pool stays in fixed mode. The dyn session's evidence that fixed mode is unchanged is in `results/dyn/DYN_REPORT.md` 2 and 10 (unit tests, regression, no control objects on disk); it also reports a pass over 10,000 items as about 0.05 s slower than on `8fa1b44` (5.4). Its figures, not checked here.
  2. **The reclaimer fix, on.** Being designed by the dyn session; no code yet. Its option is on in the config B profile.
- **Config B profile:** `rv-full-wallep`'s settings, plus the fix's option on and the release throttle that comes with the build. The policy file has no `mode = dynamic`, so every pool is in fixed mode. Commit, binary checksums, option lines and throttle values are entered here when the build arrives, before its first run.
- **On the fixed build:** E1, E2 and E3 on config B, E5–E9, AB2, AB3. They wait for it. Before config B, one confirmation run each of E1 campaigns 1–3, to show that retention and restore still work. They use config A's disk layout, before the SSDs are preconditioned, so they compare directly with the earlier E1 runs.
- **On `8fa1b44`:** everything measured on config A so far, E4, AB4 and AB5 (after E4). Config A is not rerun. The report names the build of every result.

**2026-12-29, what the report must say about release and overhead (Vlad).**
- **Backlog on config A (E2, `8fa1b44`):** up to 1.09 million overdue objects on one OSD, about 11 h to drain. They are released late, never early.
- **C3 is narrowed:** the window bounds the vault only while entries come due no faster than they are released: about 27 objects/s per OSD at the current throttle (30 objects, then 1 s).
- **Overhead of full RV is not bounded with `rv-noow`,** whose vault is smaller. Report also `rv-nodefer` against `vanilla-nodefer`: 89 % on random write, 98 % on the mix, 91 % on deletes. That gap includes every ReplicaVault cost, not only scanning.
