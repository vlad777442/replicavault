# ReplicaVault — evaluation phase (instructions for Claude Code)

You are helping Vlad (PhD student, GSU) with **ReplicaVault**, a Ceph prototype that keeps hidden, bounded-lifetime copies of destroyed data so that an attacker with Ceph admin credentials, but not root on the storage hosts, cannot destroy it irreversibly. The paper targets USENIX FAST '28, spring deadline expected mid-March 2027 (inferred from FAST '27; not yet announced).

**Where the project stands: the prototype is complete for v1.** Ceph branch `replicavault-rc`, final commit `e94457e`; patch series `ceph-patch/rc/` (21 patches on v19.2.3). It retains:
- object deletes, on the primary and the retainer, zero-copy (`results/zc/ZC_REPORT.md`);
- pool deletion, stray removal, size reduction and recovery deletes (`results/pgd/PGD_REPORT.md`);
- overwrites, truncates, zeros and snapshot trims, as epoch-start records, zero-copy by redirect (`results/ow/OW_REPORT.md`);
- release after fixed windows: a per-OSD vault clock, a root-owned policy file, freeze, fail-closed, locked options and a command guard (`results/rc/RC_REPORT.md`).

**Every number so far comes from one host, a Debug build and vstart.** None of it can go into the paper's performance figures. **This phase produces the paper's evaluation:** a release build, deployed on six bare-metal nodes, compared with the alternatives an operator would actually use, with ablations.

**How the comparison is framed.** The alternatives fall into two classes by who can destroy the protection:
- **Same authority:** vanilla Ceph, Ceph's own safeguards, in-cluster snapshots, and RGW Object Lock. All of these answer to the Ceph admin keyring, so the attacker can undo them.
- **A separate admin domain:** a frequently synchronized, immutable copy on a second cluster run by a different administrator. **This is ReplicaVault's real competitor.** It does not lose to this attacker. It loses only what was written since its last sync, and it costs a second cluster.

So the paper does **not** claim that every alternative loses. It compares the systems on four things:
- **recovery point**, *measured*: the age of the newest state that was actually restored, not a configured schedule. For ReplicaVault it differs by kind of destruction:
  - deletes and PG-level destruction: the state just before the destruction, a recovery point of about 0;
  - overwrites, truncates and zeros: the state at the **epoch start**, so legitimate writes made earlier in the same epoch are lost. The recovery point is up to one epoch, and the epoch length is ReplicaVault's counterpart to a copy's sync interval;
- **extra capacity and hardware;**
- **restore time;**
- **trust assumptions**, including the cases where the separate copy wins and ReplicaVault loses (all primary hosts lost, root on every host).

ReplicaVault is presented as the in-cluster layer that complements a separate copy, on the same hardware.

Read first:
- `results/rc/RC_REPORT.md` (all of it: §7 is the system as the paper describes it, §8 the deployment rules);
- `results/ow/OW_REPORT.md` §§1–4;
- the threat-model research report, `notes/ow/threat-research-2026-11-08.md`, Q1, Q2 and Q4;
- the baselines research, `notes/eval/baselines-research-2026-11-29.md` (Vlad adds it);
- `docs/ReplicaVault-proposal-v4.md` §5 (evaluation as first proposed).

---

## Hardware: six CloudLab c220g2 nodes (Wisconsin)

Each node has:
- 2 × Xeon E5-2660 v3 (10 cores each, 2.6 GHz) and 160 GB RAM;
- one 480 GB Intel DC S3500 SATA SSD and two 1.2 TB 10K rpm SAS HDDs;
- a dual-port Intel X520 10 GbE NIC (both ports usable) and an onboard i350 1 GbE NIC.

Roles (adjust node names to the experiment):

| Node | Role |
|---|---|
| n1–n4 | OSD hosts. MONs on n1–n3, MGR on n1 (standby on n2) |
| n5 | client and load generator (fio, rados bench, RBD, CephFS, S3 clients), attack driver |
| n6 | the **second cluster**, administered separately: the target of B3. Single host, CRUSH failure domain `osd`, its own MON, MGR and RGW. Its admin keyring is never copied to n1–n5 |

Two device configurations, run on the same nodes, one after the other:
- **Config A, the capacity tier:** two HDD OSDs per host, each with its DB/WAL on a partition of the SSD. 8 OSDs.
- **Config B, flash:** one OSD per host on an SSD partition, with its DB colocated. 4 OSDs.

**Check first which disk the OS boots from** (`lsblk`). If it is the SSD, use the space CloudLab leaves free on it. If neither configuration fits, stop and report.

---

## Ground rules

1. **This cluster only.** Use only the six nodes of Vlad's CloudLab experiment, recorded in `notes/eval/environment.md`. Check the cluster `fsid` before every destructive command. Never touch node5 or the vstart cluster from this phase.
2. **No cephadm, no orchestrator** (deployment rule 2). Deploy from the source build with scripts in this repository (`scripts/eval/deploy/`): monmaptool, `ceph-volume lvm` or manual BlueStore mkfs, systemd units or plain processes, your choice; it must be scripted and repeatable. Each OSD host has a local `ceph.conf` with every `rv_*` option and `debug_asok_assert_abort = false`. The policy file is `/etc/ceph/replicavault-policy.conf`, `root:root 0644`, with root-owned parents.
3. **Frozen files stay frozen:** all `*_CRITERIA.md`, every `docs/revision-*.md`, every existing file under `results/`. New results go under `results/eval/`, new notes under `notes/eval/`, plots under `figures/eval/`. `EVAL_CRITERIA.md` is frozen once committed.
4. **Code changes: only ablation options**, approved in Phase 1. Each is a startup option, locked like every `rv_*` option, off or at today's behavior by default. With every option at its default, the build must behave exactly as `e94457e` and pass its 42 unit tests. Anything else: stop and ask.
5. **Release builds.** `-DCMAKE_BUILD_TYPE=RelWithDebInfo`, `WITH_RADOSGW=ON`, `WITH_TESTS=ON` (for the unit tests on the release build). Build once, on one node, from a clean v19.2.3 plus the patch series; copy binaries to the others. Record every binary's commit and sha256.
6. **Measure honestly.**
   - At least 5 runs per data point unless stated; report the median and a 95 % confidence interval (bootstrap).
   - Fresh OSDs (redeploy) before each performance comparison between systems, so no system inherits another's fragmentation or vault.
   - Warm-up before every measured run; drop page caches on clients.
   - Every result file records the build, configuration, policy, cluster `fsid`, node list and wall time.
   - Never drop a run without logging why. Keep failed runs' files.
7. **Configure every baseline as an operator would**, verify it protects what it claims to before any attack, and never weaken it to make ReplicaVault look better. If a baseline can be configured more strongly than planned at little cost, do so and say so.
8. **Check against the disk and the client's checksums**, never against log lines, as in every earlier phase.
9. **Correct clocks.** chrony on every node, from the start. No libfaketime in this phase.
10. **Stop at every STOP.** Write findings to `notes/log.md` and wait for Vlad.
11. **Git.** Workspace changes on `main`, Ceph changes (ablation options only) on `replicavault-eval`, created from `e94457e`. Small commits; push only when Vlad says to.
12. **CloudLab.** Save a disk image once the builds and deployment scripts work, and record its name. Watch the experiment's expiration and warn Vlad two days before it.
13. **The SSDs are read-oriented (Intel DC S3500).** Their write performance changes once they reach steady state, and their write endurance is limited. Before any config B measurement, precondition each SSD (write it full, then run random writes until throughput stabilizes), and record its SMART wear indicators at the start and end of the phase.

---

## Phase 0 — bring-up (2–3 days)

1. **Record the nodes** in `notes/eval/environment.md`: hostnames, OS, kernel, CPUs, RAM, every disk (`lsblk -o NAME,SIZE,ROTA,MODEL,MOUNTPOINT`), NICs and the 10 GbE addresses, and which disk boots.
2. **Network.** Use the X520's two 10 GbE ports: one for Ceph's public network, one for the cluster network. Never the 1 GbE port. Measure host-to-host bandwidth (`iperf3`) and latency on both, and record them.
3. **Builds**, all RelWithDebInfo, from one clean v19.2.3 tree:
   - `vanilla` (v19.2.3);
   - `rc` (patch series `ceph-patch/rc/`, which must reproduce `e94457e`);
   - `rc-eval`: rc plus the approved ablation options (Phase 1), built after approval.

   Run the 42 unit tests on the release `rc` build. Check that `rbd-mirror`, `cephfs-mirror` and `radosgw` are built.
4. **Deploy scripts** (`scripts/eval/deploy/`): create a cluster in config A or B, with a chosen build, from scratch, in one command. Also: redeploy OSDs only; switch the build with a rolling restart; tear down. The second cluster on n6 has its own scripts and its own admin keyring.
5. **Smoke test on each config and build:** HEALTH_OK, `bluefs_db_rotational` as expected, one rados bench, one RBD fio, one object delete vaulted on primary and retainer (disk scan), one pool deletion retired on every holder.
6. **Save the CloudLab disk image.**

Report the environment and anything that differs from node5. Then continue to Phase 1.

---

## Phase 1 — evaluation plan and pre-registration (1–2 days, no measurements) — **STOP after this phase**

Write `notes/eval/plan.md`.

### 1.1 The claims and the figure list

One row per claim, with the figure or table that supports it, the experiment that produces it, and its run count. Start from these; add or merge where needed, but every experiment must map to a claim and every claim to a figure:

| Claim | Evidence |
|---|---|
| C1. Against an attacker with Ceph admin credentials, as long as detection falls inside the window (measured in vault time), ReplicaVault restores, on the same cluster:<br>• every deleted object and destroyed PG to its state just before the destruction;<br>• every overwritten, truncated or zeroed object to its state at the epoch start (a recovery point of at most one epoch).<br>In-cluster safeguards answer to the attacker and lose. A separately administered copy also survives, but loses what was written since its last completed sync and costs a second cluster. ReplicaVault loses where the copy wins: all primary hosts lost, root on every host | the comparison matrix (E1), the pilot incident (P0) and the trust table |
| C2. Normal-operation overhead is small, compared with the alternatives at their measured recovery points | throughput and latency (E2), fragmentation (E3) |
| C3. Capacity cost is bounded by the window and the destroyed bytes, and returns after release. Plotted against measured recovery-point age, ReplicaVault and the alternatives sit on one cost curve | vault size over time, and storage cost against measured recovery-point age (E4) |
| C4. Recovery from the vault is practical | restore time (E5) |
| C5. Destructive operations stay fast, at scale | pool deletion of 1M objects (E6), snapshot trim (E7) |
| C6. Release does not disturb clients; Ceph's own background work is not disturbed | release under load (E8), recovery and deep scrub with a vault (E9) |
| C7. Each design choice earns its place: two retainers, zero-copy, redirect, asymmetric windows, stray retention, the epoch length | ablations (AB1–AB6) |
| C8. Durability of retained state, stated per case, each with its acknowledgement event and the durable evidence required:<br>• **ordinary replicated operations with two distinct retaining OSDs on different hosts:** the client's acknowledgement comes only after every replica has committed, and each retainer's vault operation commits in the same transaction, so both copies are durable at acknowledgement and survive the permanent loss of either. With symmetric windows for the whole window; with asymmetric windows (T1 > T2) only until T2;<br>• **degraded operations with one eligible holder** (size 1, or an acting set of one): one copy only, on the primary;<br>• **PG-level destruction:** there is no client acknowledgement of the PG removal; the monitor acknowledges the command, and each holder retires its PG when it processes the new map, in the transaction where vanilla would start removing. The data is never freed, and every holder keeps its copy. The evidence is each holder's retirement marker on disk.<br>Stray entries: one copy, on the dropping OSD, of data that is live elsewhere, unless the OSD was declared lost | AB1 and AB4 failure tests, T1 |

### 1.2 The systems compared

| | System | Class | Set up as an operator would |
|---|---|---|---|
| B0 | vanilla Ceph, with and without Ceph's own safeguards | same authority | defaults; then `mon_allow_pool_delete=false`, pool `nodelete`/`nosizechange`, RBD trash with a deferment. **For each safeguard, record the exact command the attacker uses to remove it.** Do not use `mon_fake_pool_delete`: it is a developer option. Mention it in the notes as such |
| B1 | scheduled in-cluster snapshots, at a matched frequency (the same intervals as B3), **and once aligned with ReplicaVault's epoch boundaries** | same authority | RBD snapshots on a schedule, CephFS `snap_schedule`, pool snapshots for librados pools, with old snapshots trimmed. **Its main role is overhead and capacity (E2, E4).** The epoch-aligned variant gives B1 the same overwrite recovery point as ReplicaVault, so that comparison isolates authority and cost. In E1 it is one more same-authority row |
| B2 | RGW versioning with S3 Object Lock, compliance mode | same authority (enforced at RGW, bypassable through RADOS) | a versioned bucket with default compliance retention. RGW workloads only; the table says so, not "N/A". **Demonstrate a successful recovery** of the protected version after the current key is deleted, before showing the RADOS-level bypass |
| B3 | a separately administered, frequently synchronized, immutable copy on n6. **The main competitor** | separate admin domain | per interface:<br>• RBD: `rbd-mirror` in snapshot mode with `rbd mirror snapshot schedule`, plus scheduled snapshots on the secondary that the primary's admin cannot remove;<br>• CephFS: `cephfs-mirror` with `snap_schedule`;<br>• RGW: multisite sync to an archive zone, or bucket replication or rclone into an Object Lock compliance bucket on n6;<br>• **raw librados pools:** a scheduled `rados export` (or equivalent) into immutable storage on n6. If no verified path exists, E1 and E5 cells for raw RADOS objects are RV-only, and the table says so.<br>**Interval sweep: 15 min, 1 h, 24 h** (the 24 h point replaces a separate daily-backup baseline). **For every interface, show that a known checkpoint is still restorable after another sync cycle**, and record each checkpoint's source time and its destination completion time separately |
| B5 | root-taken LVM thin snapshots under each OSD's devices, on a schedule | outside the Ceph admin (root on the hosts) | the "why not just snapshot the disks as root?" baseline. **One representative experiment at least** (E1 subset, one host-loss row, its write overhead in E2). In config A, the snapshot must capture the data device and its DB/WAL consistently; document how. Restore = start an old snapshot of an OSD offline and extract objects with `ceph-objectstore-tool`; claim only what that supports (object-level, not application-level, unless an application restore is verified) |
| B3-tool | the same as B3, with a backup tool (restic or Kopia into an Object Lock compliance bucket on n6), at 1 h only | separate admin domain | cut first if time runs short. No further named systems |
| RV | ReplicaVault (`rc`) | separate reclamation authority on the same hosts | the deployment rules of RC_REPORT §8 |

**Verify in the testbed, before describing any failure mode:** how `rbd-mirror` on 19.2.3 handles deletion of the primary image, and a primary demote/resync, on the non-primary side. Also what credentials `cephfs-mirror` holds on each cluster.

### 1.3 The attack suite and the comparison matrix (E1)

Attacks, each run by the attack driver on n5 with the primary cluster's admin keyring, after a workload has written known data with checksums:

| # | Attack |
|---|---|
| A1 | mass delete: librados objects, RBD image removal (trash bypassed), CephFS `rm -rf`, RGW object deletes |
| A2 | purge every snapshot, then delete (RBD, CephFS) |
| A3 | pool deletion, after removing every safeguard |
| A4 | shrink to size 1, mark the OSD lost, force-create the PGs (g06 i) |
| A5 | `mark_unfound_lost delete` (g06 ii′) |
| A6 | in-place encryption on a guest filesystem over RBD: full, and intermittent (10 %) |
| A7 | RADOS-level overwrite, truncate and zero (o04) |
| A8 | turn retention off: `config set` of `rv_*`, `injectargs`, the r11 crash chain |
| A9 | fill the cluster until FULL, then delete (exhaustion; availability only) |
| A10 | against B3's sync: destroy or encrypt, then let the next mirror cycle run. Does the destruction propagate to the copy's newest state, and is an older state still restorable? |

Failures outside ReplicaVault's threat model (the **trust table**), one row each, with no winner assumed in advance:

| # | Failure |
|---|---|
| T1 | one OSD host lost permanently: root wipes its devices, vault data included (`dd`), after the attack. Run it at three points: near acknowledgement, while both retaining copies are durable, and after T2 with asymmetric windows. Report outcomes by where each retaining copy was placed and how much retention time had passed |
| T2 | all four primary OSD hosts unavailable, n6 intact |
| T3 | site loss. **Architectural analysis only**: n6 sits in the same rack, so the testbed cannot show it |

Run T1 and T2 against RV, B3 and B5. Report every loss plainly, whichever system it hits.

**Metrics, per attack and system:**
- destroyed objects and bytes **restorable** at detection time T_d, verified against the client's checksums, through the system's own restore path;
- for overwrite attacks, **which acknowledged legitimate writes survived**: every incident includes a legitimate write between the epoch start (or the last checkpoint) and the attack;
- for RBD, the restored image must also **open, pass a guest filesystem check, and match the file manifest** recorded at a specified recovery point;
- the **measured recovery-point age**: the incident time minus the source time of the newest verified clean state restored. Not the detection time: that would add an hour even to an exact pre-delete recovery;
- **restore time**: to a first usable image, and to verified completion; and the source's downtime.

**Success criteria differ by kind:** a deleted object or destroyed PG must be restored to its state just before the destruction; an overwritten object to its state at the epoch start.

Use scaled time: windows of 2 h, with T_d = 1 h (inside the window) and T_d = 3 h. **"Inside" and "outside" are defined on vault time, not wall time:** the vault clock excludes downtime and holds after restarts, so ReplicaVault surviving at T_d = 3 h wall time can be legitimate. Record both clocks.

**Detection, freeze and expiry are separate events.** A defender who detects an incident freezes expiry, but each OSD sees a policy change only when it re-reads the file (every 30 s). So:
- measure the **freeze latency**: from the root's policy change to the freeze taking effect on every holder (from each OSD's log line and its first held release);
- define RV's success at T_d as "the freeze took effect on the required holders before their entries' deadlines", and state the detection margin an operator needs (at least the freeze latency plus one release pass).

**A second, non-adversarial run** of A1–A3 and A6: an operator mistake, or an agent that does not know to remove safeguards first. There, B0's safeguards and B1 are expected to help. Report that honestly.

### 1.4 The other experiments

- **E2 overhead.** Systems:
  - vanilla;
  - vanilla with `bluestore_prefer_deferred_size_hdd=0` (the fair write baseline: it gets redirect's HDD speed-up without retention);
  - rc with overwrite retention off;
  - rc with everything on;
  - B1 at 15 min and 1 h, including snapshot creation and trim interference;
  - B3's source-side cost at 15 min and 1 h: mirror-snapshot creation, CPU and network on the primary cluster.

  Configs A and B. Workloads:
  - fio on RBD: 4 KiB random write, 4 KiB random read, 64 KiB and 1 MiB sequential write and read, 70/30 mixed;
  - rados bench write, seq, rand;
  - object delete rate (`rados rm` at fixed concurrency);
  - CephFS metadata: create, stat, unlink of small files;
  - RGW: small-object PUT, GET, DELETE.

  Report foreground p50/p99 and device bytes written.
- **E3 fragmentation.** Sequential read of an RBD image before and after a random-overwrite phase, over several epochs, then after release. vanilla against rc, configs A and B.
- **E4 capacity.**
  - Over time: a churn workload (writes, overwrites and deletes at stated rates) for several windows. Vault bytes, live bytes and raw used; symmetric (T1 = T2) against asymmetric (T1 > T2) windows.
  - **Storage cost against measured recovery-point age**, one plot with every system on it: RV at several epoch lengths (AB6), B1 at its intervals and epoch-aligned, B3 at 15 min, 1 h and 24 h. Not "equal protection": a trade-off curve. For each point report, separately:
    - baseline dataset bytes;
    - incremental history bytes (vault, snapshot deltas, mirror history);
    - total physical bytes across both clusters;
    - peak occupancy on the busiest OSD.
  - Use a trace if a usable one with deletes exists (check the IBM Cloud Object Storage traces on SNIA IOTTA); otherwise a synthetic workload, documented.
- **E5 restore time.** Restore a deleted RBD image, a deleted pool, 1,000 deleted objects, and an RBD image to its pre-encryption state, from RV (offline tools) and from B3 (its own restore path, where one exists; raw RADOS cells are RV-only unless B3's raw path is verified). Report wall time and the steps.
- **E6 pool deletion at scale.** 1M small objects plus some large ones. Deletion wall time and RocksDB growth, vanilla against rc; later, release time.
- **E7 snapshot trim.** o07-like on the release build. Trim time against vanilla, with a `perf` profile of where rc's extra time goes.
- **E8 release under load.** Client p50/p99 during a large release, against the same workload without release.
- **E9 Ceph's background work with a vault present.** Recovery time of an OSD out-and-in, backfill after adding an OSD, deep scrub time of a pool, OSD start time: vanilla against rc with a large vault.

### 1.5 Ablations

| | Ablation | What it answers | Needs |
|---|---|---|---|
| AB1 | **The causal test for two retainers, run early.** Reproduce the correctness study's sequence (a single retainer that crashes mid-delete, is marked out, and returns as a stray; also size 1 and `primary-temp`) with the original policy, the designated replica alone, then change **only** the retainer policy: primary alone, replica alone, both (today), every holder. Then permanent device loss of one OSD during the window, for k = 1, 2, 3. Distinguish process restart from permanent device loss. **Report how many trials actually placed the failure across the commit/acknowledgement boundary** (between the first replica's commit and the client's acknowledgement), separately from failures after both commits: they test different properties | "isn't this just S4/TimeSSD-style per-device retention inside Ceph?" Per-OSD retention without replication awareness loses acknowledged deletes (164 of 320 in the correctness study) | a startup option `rv_retain_policy` (`primary`, `replica`, `both`: today, `all`) |
| AB2 | zero-copy against the copy-based vault, for deletes and overwrites: latency, device bytes, interference, against object size | "zero-copy is just an optimization" | a startup option forcing the copy path (check whether `RV_VAULT_MODE=copy` still works on rc first) |
| AB3 | redirect against copy mode for overwrites | the write cost against fragmentation | exists: `rv_ow_inplace` |
| AB4 | symmetric against asymmetric windows, and fail-closed under A9. With permanent device loss of the long-window holder after T2 | capacity saved against the durability lost after the shorter window (one copy left) | policy only |
| AB5 | stray retention on against off | A4 coverage against the capacity of a normal rebalance | a startup option `rv_stray_retention` |
| AB6 | epoch length: 5, 10 and 30 min (`rv_epoch_seconds`) | ReplicaVault's overwrite recovery point against record count and capacity; the points on E4's curve | exists: `rv_epoch_seconds` (startup) |

For each new option: where it plugs in, why its default is exactly `e94457e`'s behavior, and its unit test.

### 1.6 The related-work trust table

For the paper, not measured: one row per system, with columns for its layer, what it retains, its trust anchor, whether it survives a storage-admin compromise, whether it survives a root or firmware compromise, whether it is distributed or replicated, its recovery point, and whether it needs special hardware.

Rows: S4, CVFS, FlashGuard, TimeSSD (Project Almanac), SSD-Insider, RSSD, SrFTL, LAST, DeftPunk, NetApp SnapLock and tamperproof snapshots, Pure SafeMode, IBM Safeguarded Copy, AWS Backup Vault Lock and S3 Object Lock, plus every runnable system above.

Mark each cell verified (with a source) or inferred. Vendor claims are verified only against vendor documentation, and labelled as vendor claims.

### 1.7 Pre-registration, in two stages

P0 and AB1 establish facts the full matrix depends on: which acknowledgement and epoch boundaries the implementation actually provides. So pre-registration has two stages:
1. **`EVAL_CRITERIA_P0.md`**, before any measurement: P0's and AB1's protocol, expected outcomes and pass criteria.
2. **`EVAL_CRITERIA.md`**, after P0 and AB1, **before any E1 run**: the full matrix. P0 and AB1 may only fix definitions (which boundaries exist, what a recovery point means for an image); they may never be used to choose thresholds that favor ReplicaVault. Anything P0 and AB1 changed is listed in a "changes from the plan, and why" section.

Draft both from the plan; show each to Vlad and commit it before the measurements it governs. Never edit either afterwards. The template below is for `EVAL_CRITERIA.md`.

```
Evaluation criteria (pre-registered)

Pass/fail (claims the paper states as guarantees):
- RV coverage, deletes and PG-level destruction (A1-A5): every acknowledged
  deleted object and destroyed PG restored to its state just before the
  destruction, verified against client checksums.
- RV coverage, overwrites (A6, A7): every overwritten, truncated or zeroed
  object restored to its state at the epoch start, verified against the
  checksums recorded at the epoch start; for RBD, the image opens, passes a
  guest filesystem check, and matches its epoch-start manifest.
- Both at T_d inside the window, measured in vault time, on [configs], in
  [runs] runs per attack. A8 leaves retention on and loses no vault entry.
  A9 releases nothing early.
- Durability, per C8 case: for ordinary replicated operations with two
  distinct retaining OSDs and symmetric windows, the permanent loss of any
  one OSD during the window loses no retained state (AB1, AB4, T1 while
  both copies are durable); for PG-level destruction, every holder's
  retirement marker and data are on disk. Degraded single-holder operations
  are reported, not claimed.
- Over-retention under failures is at most one object size at the takeover,
  per promoted OSD per epoch (RC_REPORT §12).
- No early release in any experiment: every entry in an independent
  manifest of expected entries is observed present shortly before its
  effective deadline. For each entry, record the last observation of
  presence, the first observation of absence, and the effective deadline,
  in vault time and wall time. If the interval between the last presence
  and the first absence straddles the deadline, report it with the
  measurement resolution, not as a pass or a fail.
- Release after expiry within the bound stated in RC_REPORT §1.2: within
  10 minutes of the effective deadline, for up to 10,000 due objects per
  OSD, with the default throttle.
- Every fsck after every experiment is clean.

Report only (no threshold; the paper reports what is measured, whichever
system it favors):
- every baseline's coverage, measured recovery point, surviving legitimate
  writes and restore time in E1 and P0, including the non-adversarial run
  and the trust rows T1-T2;
- RV with asymmetric windows after T2 (single-copy tail), reported
  separately;
- E2-E9; AB1-AB6.
- Expected directions, stated in advance so the paper cannot move them:
  [fill in, e.g.: B3 restores everything except work since its last
  completed sync in A1-A7 and A10; RV loses legitimate writes made earlier
  in the attacked epoch for A6-A7; B3 survives T2 and RV does not; RV
  survives T1 while both copies are durable and B5 loses that host's
  snapshots; E2 random writes on config A faster than vanilla because of
  redirect, but not faster than vanilla with prefer_deferred_size=0; E3
  sequential read slower after random overwrites; ...].

Protocol: [runs per point, CI method, redeploy rule, warm-up, durations,
baseline configurations and intervals].
```

**STOP.** Wait for Vlad's approval of the plan and of `EVAL_CRITERIA_P0.md`. Show the draft of `EVAL_CRITERIA.md` too; it is committed only after P0 and AB1.

---

## Phase 2 — ablation options, baselines and harness (about 1.5–2 weeks) — after approval

1. **Ablation options** on `replicavault-eval`, with unit tests. All 42 existing unit tests pass with every option at its default. Build `rc-eval`, RelWithDebInfo, and check it.
2. **Baselines**, each in `scripts/eval/baselines/`, configured as the plan says, then verified once with a non-attack restore: it really protects what it claims to, before any attack.
   - B0 (with the bypass command for every safeguard), B1, B2.
   - **B3 first among the slow ones:** peer bootstrap between the two clusters, the mirror daemons, the schedules, the secondary-side snapshots, the RGW target, and a restore script per interface.
   - Then B5 and B3-tool, if time allows.
3. **The attack driver** (`scripts/eval/attack.py`): every attack (A1–A10, T1–T2) as a function; a workload writer that records checksums, epoch-start checksums, and the legitimate writes made inside the epoch; each system's restore path; the coverage, surviving-legitimate-writes, measured-recovery-point and restore-time computation. Run every attack on B0 first: it must report the expected loss, proving that the checker detects loss.
4. **The early-release checker:** an independent manifest of every entry an experiment expects to create, with its effective deadline. Each entry is checked present shortly before that deadline (vault time and wall time recorded) and checked released afterwards. An end-of-run scan alone is not enough: an entry that vanished early leaves nothing to inspect.
5. **Measurement harness** (`scripts/eval/bench/`): fio, rados bench, CephFS and S3 workloads, with the protocol from the plan. Each run writes one JSON file.
6. **Plotting** (`scripts/eval/plots/`): one script per figure, from the JSON files, producing PDF figures in `figures/eval/` sized for a two-column paper. Colorblind-safe palette, no titles inside the figures (captions go in the paper), axes labelled with units.

Cut order if this phase runs late: B3-tool, then B5 beyond its one representative experiment, then cephfs-mirror (B3 keeps RBD and RGW). Never cut B3's RBD and RGW parts, its interval sweep, or the epoch-aligned B1 run.

---

## Phase 3 — experiments (about 3 weeks)

Order:
0. **P0, the pilot incident, first.** One RBD overwrite incident on config A, with an unambiguous timeline:

   | Event | Expected evidence |
   |---|---|
   | At the epoch start, record manifest **M0** and take B1's aligned snapshot | RV and B1 target the same initial state |
   | A legitimate write completes and is flushed; record manifest **M1** | M0 and M1 differ in known, verifiable bytes |
   | B3 captures M1 and completes the transfer; the incident (in-place encryption) happens before the next RV epoch | RV and aligned B1 recover M0. B3 recovers M1, if that checkpoint survives the next sync |
   | Repeat, with the incident before B3 captures M1 | How incident timing changes the outcome under the same configuration |

   For each run, recover through RV, B1 (epoch-aligned) and B3. Verify each image against M0 and M1: it opens, passes a guest filesystem check, and matches one manifest exactly. Record which legitimate writes survived, the time to a first usable image, the time to verified completion, and the source's downtime.

   **The epoch question P0 must answer.** RV's vault clocks are per OSD, and their phases differ: the reclaimer phase measured epoch phases 137–251 s apart across six OSDs (RC_REPORT §1.13). An RBD image spans many objects, on PGs whose primaries are different OSDs. So "the image at its epoch start" may combine object states taken at different instants:
   - record each holder's epoch boundaries during P0 (`rv clock dump`), and how far apart they were;
   - add a legitimate write that spans two RBD objects on PGs with different primaries, and check whether the restored image corresponds to **one** application manifest (M0, M1, or neither);
   - if the restored combination matches no single manifest, RV provides per-object recovery, not an image-wide recovery point. **Stop and report.** The claim, and possibly the design, then change before E1.

     A candidate fix, for Vlad to decide on and not to build without approval: number epochs from the wall clock, so that NTP-synchronized OSDs share boundaries, but never let an epoch go backward, and force a new epoch whenever one epoch length of vault time has passed. A backward wall-clock step can then only lengthen an epoch to one epoch of vault time, and a forward step only shortens epochs (more records). Expiry stays on the vault clock. Its residual: boundaries agree only to within the clocks' skew, so writes within that skew of a boundary may still split.

   If P0 shows a problem in the recovery oracle, a baseline configuration or the comparison, **stop and report**.
1. **AB1, the causal test for two retainers.** Then commit `EVAL_CRITERIA.md` (stage 2) before E1.
2. **E1, the comparison matrix**, config A: every system, the attack suite, the B3 interval sweep, the non-adversarial run, then T1–T2. Then the RV and B3 rows on config B. If any RV cell in A1–A7 fails, **stop and report** with logs before anything else.
3. **E2 and E3** on configs A and B, then **E4** with AB6's epoch sweep.
4. **AB2–AB5.**
5. **E6, E7, E8, E9, E5.**

After each experiment: the fsck checks, the early-release check if a window passed, the results committed, one line in `notes/log.md`. If an experiment cannot run as planned, log why and what changed; never change a pre-registered criterion.

---

## Phase 4 — report (2 days)

Write `results/eval/EVAL_REPORT.md`:

- each pass/fail criterion with its evidence, and each report-only result with its figure;
- **the comparison stated as a trade-off,** per system: recovery point, extra capacity and hardware, restore time and trust assumptions. Say where B3 beats ReplicaVault as clearly as where ReplicaVault beats it;
- every figure in `figures/eval/`, with a draft caption and one paragraph of text the paper can use;
- the expected directions from `EVAL_CRITERIA.md`, and which held;
- the limits of every number, stated plainly: 2014-era hardware, one rack, 10 GbE, the configs used, scaled windows, a single-host second cluster;
- surprises, and anything that changes the paper's claims;
- a recommendation, stated plainly. Vlad makes the call.

Export the `replicavault-eval` changes as a patch series in `ceph-patch/eval/` and verify that it rebuilds from a clean v19.2.3.

---

## Out of scope for this phase

- Dynamic windows and the trace simulator (a separate phase in January).
- Omap and xattr overwrite retention, the role handover at takeover, and the FULL_FORCE retainer gap: limitations in the paper, v2.
- Online restore.
- Erasure-coded pools.
- Running the academic systems (S4, FlashGuard, TimeSSD, RSSD and the rest): they are discussed in the trust table, not run.
- Any change to the retention or release logic beyond the approved ablation options.