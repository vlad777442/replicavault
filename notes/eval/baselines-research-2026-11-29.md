# Baselines for ReplicaVault at FAST '28: What to Compare Against and How to Frame It

ReplicaVault's real competitor is a separately administered, frequently synchronized, immutable copy (your B3). Build it the way Ceph operators actually build it, sweep its sync interval, and make it the centerpiece of the evaluation. The in-cluster baselines (B0, B0+, B1, B2) belong in a coverage matrix, where they show that every Ceph-native safeguard answers to the attacker. They should not be presented as competitors. Academic systems (S4, FlashGuard, TimeSSD, RSSD, SSD-Insider, LAST, DeftPunk) should be discussed, not run: none has public code that targets Ceph, and most need SSD firmware. Do add two internal comparison points that reviewers will otherwise demand: a copy-based vault (already built) and a "per-OSD/single-retainer" design that stands in for lifting device-level retention into a replicated store.

## TL;DR

- **Keep B0/B0+/B1/B2 as one "same-authority" class and make B3 the real comparison.** Rebuild B3 as operators do it: rbd-mirror snapshot mirroring, cephfs-mirror and RGW sync/Object Lock to a second cluster under a separate admin. Sweep its interval (15 min, 1 h, 24 h) and fold B4 into that sweep. Measure B3's normal-operation cost as well, not just its coverage.
- **Reframe claim C1.** "Each baseline loses data in at least one attack" will read as designed to win, because B3 loses only the data written since its last sync. Present a Pareto comparison instead: recovery point × extra capacity/hardware × restore time × trust assumptions. Be explicit about where B3 beats ReplicaVault: host root compromise, orchestrator compromise, physical loss.
- **Deadline:** the FAST '28 page (Feb 28–Mar 1, 2028, Seattle) has no Call for Papers yet. FAST '27 used a spring deadline of March 17, 2026 and a fall deadline of September 15, 2026. A mid-March 2027 FAST '28 spring deadline is a reasonable expectation, but it is not confirmed.

## Key Findings

### 1. Venue and deadline status (verified vs. inferred)

- **Verified.** The FAST '28 conference page exists: February 28–March 1, 2028, Grand Hyatt Seattle. The program co-chairs are Ali R. Butt (Virginia Tech) and Danny Harnik (IBM Research), and the program committee is "TBA". The page was last modified November 23, 2026 and has no Call for Papers or dates.
- **Verified (FAST '27 as a reference).** Two cycles. Spring submissions were due Tuesday, March 17, 2026, 23:59 AoE, with the author response May 18–20 and notification June 4, 2026. Fall submissions were due Tuesday, September 15, 2026, with notification December 8, 2026. The FAST '27 CFP says papers rejected at either FAST '27 deadline "may be resubmitted at either deadline for FAST '28", which implies FAST '28 also has two deadlines.
- **Inference.** If FAST '28 copies FAST '27, its spring deadline falls around mid-March 2027. That matches the proposal's assumption. The author-response window would then be around mid-May 2027, which is when baseline objections arrive. Plan to have the B3 sweep and the overhead comparison finished before submission, not added during rebuttal.
- Note one internal inconsistency to resolve before writing. Proposal v4 (§2.4, §3.3) lists overwrite retention as a *stretch goal*, but the evaluation plan includes A6 (in-place encryption) and A7 (overwrite/truncate/zero) as covered attacks. If overwrite retention is in v1, update the claims. If it is not, A6/A7 become cases where ReplicaVault also loses, and you must say so.

### 2. The single most important structural point: two trust boundaries, not one

Every baseline either sits inside the cluster admin's authority or outside it.

| Class | Baselines | Who can destroy the protection | Why it loses to the threat model |
|---|---|---|---|
| Same authority | B0, B0+, B1, B2 | Ceph admin keyring | Guards can be unset, snapshots purged; RGW Object Lock is bypassed by direct RADOS/pool operations |
| Separate admin domain | B3, (B4) | Second cluster's admin, or root on its hosts | Doesn't lose to the attacker; loses only data written since the last sync (recovery point), and costs a second cluster |
| Separate reclamation authority on the same hosts | ReplicaVault | Root on the OSD hosts / orchestrator | Loses to root/orchestrator compromise; recovery point ≈ 0 for acknowledged destruction |

This is the frame a FAST reviewer will reach for on their own. If the paper doesn't present it, a reviewer will write "the only fair baseline is B3, and B3 doesn't lose data to this attacker". Treat ReplicaVault and B3 as different points on a trade-off curve. Do not present B3 as one more loser.

## Details

### 3. Critique of the current baseline set

**B0 (vanilla defaults).** Necessary as the reference row. Never call it a "competitor". It loses everything by construction.

**B0+ (vanilla with Ceph's own guards; attacker disables them first).** Keep it, but merge it with B0 in the coverage table, since under the threat model it ends identically. Its value is qualitative: for each attack, list the exact command that removes the guard (e.g., `ceph config set mon mon_allow_pool_delete true`, `ceph osd pool set <p> nodelete false`, `rbd trash purge`). That is the evidence for contribution 3, the inventory of destructive paths. Be careful with `mon_fake_pool_delete`: it is a developer/testing option, not an operator safety setting. A reviewer who knows Ceph may call its inclusion misconfigured. Either drop it, or label it explicitly as "the closest existing deferred-pool-delete knob" and show that it is admin-reversible. Also show B0+ in a *non-adversarial* setting (operator error, a misbehaving agent that does not know to unset guards), where it does help. That is honest, and it pre-empts "you only tested an adversary who knows Ceph".

**B1 (scheduled snapshots).** This is the strawman risk. No operator believes in-cluster snapshots survive an admin compromise, and A2 (purge snapshots, then delete) defeats B1 trivially. B1 is still worth keeping for two reasons:
- It is the natural *overhead and capacity* comparison. Snapshots at a matched frequency use the same clone machinery and also pay snap-trim cost. "ReplicaVault costs less than hourly snapshots and protects against more" is a strong, fair claim.
- It covers the non-adversarial and AI-agent case: an agent that runs `rbd rm` without first purging snapshots.

Alibaba's OSDI '24 DeftPunk paper is a good external anchor for B1's weaknesses. It reports that periodic snapshot protection costs "can easily 2.5 times more than the monthly rental of the VD, assuming VD is under normal traffic and snapshots are taken on hourly basis", and that minute-level snapshots still lose significant data. By contrast, it puts DeftPunk's own recovery storage overhead at "around 150MB on average, much less than the periodical snapshots". Cite these rather than asserting them yourself.

**B2 (RGW versioning + Object Lock compliance).** A fair and necessary baseline, because it is what a Ceph shop would point to first. IBM Storage Ceph 7.0's Object Lock is certified by Cohasset for SEC/FINRA WORM, so reviewers may assume it solves the problem. Run it in the realistic configuration (versioned bucket, compliance mode, default retention), then show the RADOS-level bypass: deleting the RGW data pool, or `rados rm` on the bucket data objects. Also include the "split RGW admin from RADOS admin" deployment that some vendors recommend. It narrows the attack only if the RADOS keyring is not stolen, which is exactly the threat model. B2 applies only to RGW workloads; say so in the table instead of marking B2 "N/A" in the other rows.

**B3 (separately administered immutable copy).** This is the right idea but under-specified. The current plan (rbd export-diff and object sync to an Object Lock bucket every N minutes) is a reasonable scripted backup. Reviewers will still ask "why not the tools operators actually use?" Recommended realistic configuration, per interface:
- *RBD:* rbd-mirror in snapshot mode to the second cluster, with `rbd mirror snapshot schedule add` at the interval (Ceph docs: snapshot-based mirroring needs Octopus or later and supports schedules in m/h/d/w). Snapshot mirroring is only crash-consistent and is not, by itself, immutable history. Mirrored deletes and resyncs can propagate, so on the secondary, add scheduled snapshots that the primary's admin cannot remove. *Verify in your testbed* how image deletion on the primary propagates to the non-primary (deferred trash behavior); I did not confirm it from documentation.
- *CephFS:* cephfs-mirror snapshot mirroring plus `snap_schedule`. An open Ceph design PR (#71686, September 2026) says mirroring today uses cluster-wide credentials and proposes path-jailed per-subvolume keys. That is useful evidence that separating the backup admin is still an open operational problem in Ceph.
- *RGW:* multisite sync to an archive zone, or bucket replication or rclone into an Object Lock compliance bucket on the second cluster. IBM Storage Ceph 7.0 previewed an "object archive zone that keeps every version of every object".
- *Backup-tool variant (one is enough):* restic or Kopia (or Velero if you use Kubernetes) writing to MinIO or RGW with Object Lock compliance mode on the second host. This is what many self-operated shops run, and a reviewer from industry will recognize it.

Sweep the interval (15 min, 1 h, 24 h). That turns B3 into a recovery-point curve and **absorbs B4**.

**B4 (daily full mutable backup).** Drop it as a separate system, or make it the 24 h point of the B3 sweep. Under your threat model the attacker lacks the second cluster's keyring, so "mutable vs. immutable target" makes no difference to coverage. It only matters if the attacker also compromises the backup admin, which you have excluded. Keeping B4 separate invites "strawman" comments for no analytical gain.

**What is missing:**
1. **Normal-operation cost of B3** (source-side CPU and network for mirror snapshots and diff export, snapshot-trim churn, and the second cluster's capacity). Without it, the comparison is coverage-only, which is exactly the designed-to-win look.
2. **A copy-based vault** (your pilot design) as the "naive" baseline in E2 and C5. You already have it; it makes contribution 2 (zero-copy) measurable. Your own data already show the copying vault is 33× slower at 128 MiB.
3. **A per-OSD / single-retainer design** as the stand-in for "take FlashGuard/TimeSSD-style retention and put it under each OSD". Your correctness study already measured this: 164 of 320 acknowledged deletes were lost with a single retainer that crashes and returns as a stray, and 24/24 and 25/25 deletes went unvaulted under size-1 and primary-temp. Present this as Figure E. It is the strongest answer to "isn't this just S4/TimeSSD in Ceph?"
4. **Retention-off and window-0 ablations** of ReplicaVault itself, already partly planned in E2 and C7.

### 4. Academic systems: run, re-implement, or discuss?

None of these can realistically run on Ceph/BlueStore. A FAST reviewer will expect them in related work with a precise delta, plus the single-retainer ablation as the quantitative stand-in. They will not expect a head-to-head.

| System | Venue | What it protects / below which privilege | Code / testbed | Recommendation |
|---|---|---|---|---|
| S4 self-securing storage | OSDI 2000 | Versioned history pool on a storage server; distrusts client OS; guaranteed "detection window" | No public code; compared against FreeBSD and Linux NFS for performance; a 10 GB history pool gives a projected 50–470-day window | Discuss. Closest conceptual ancestor (single server, keeps every version, admin sets window). Borrow its "detection window" metric |
| FlashGuard | CCS 2017 | Retains invalid pages read before overwrite in SSD firmware, below a root-level attacker | Real 1 TB programmable SSD; one baseline (unmodified SSD); no public code found | Discuss |
| Project Almanac / TimeSSD | EuroSys 2019 | Time-travel SSD; the authors report it "can retain all the storage states for eight weeks, with negligible performance overhead", with a guaranteed retention lower bound (three days by default) adapted to the workload | Programmable SSD; no public code found | Discuss |
| SSD-Insider (and ++) | ICDCS 2018 | In-SSD I/O-pattern detection plus rollback | In-house open-channel SSD; no public code found | Discuss (detection literature) |
| RSSD | ASPLOS 2022 | Retains all stale data; offloads to remote storage over hardware-isolated NVMe-oE; defends GC, timing and trimming attacks | Cosmos+ OpenSSD FPGA + Amazon S3; baselines: LocalSSD, LocalSSD+Compression, regular SSD, plus FlashGuard for recovery; no public code found | Discuss prominently. Its GC attack is your A9/capacity-exhaustion attack, and its trimming attack maps to BlueStore discard. Its offload is architecturally a B3 |
| SrFTL | MSST 2024 / ACM TOS | Semantic, TEE-based detection in the FTL that suspends deletion of victim data | FEMU on QEMU-SGX; **code public** (github.com/FICS/SrFTL); baselines: MimosaFTL (re-implemented), Clean-SSD, SrFTL-noEnclave | Discuss |
| LAST (retention-aware versioning SSD) | CCS 2025 | Ordered GC that reclaims the longest-retained versions first; 1.5% latency overhead; history up to 126.4 days (avg 52.6) | Abstract only; no public code found | Discuss. Directly relevant to your expire-oldest vs. fail-closed policy choice |
| DeftPunk | OSDI 2024 | Cloud block store (Alibaba EBS on an append-only DFS): two-layer detector, pre/post-attack snapshots, GC pausing, undo-redo recovery | Production EBS; dataset public, code not released; three baselines (SSD-insider++, WaybackVisor, RanSAP) | Discuss prominently. It is the only *distributed* store that exploits delayed GC for recovery, but it trusts the provider and needs detection first. Your delta: detection-agnostic, admin-adversarial, self-operated |
| SxSSD | arXiv 2026 | Software-defined SSD on FEMU; re-implements FlashGuard as a policy | Artifacts stated public | Optional cite |
| CVFS | FAST 2003 | Comprehensive versioning file system | — | Discuss |

**Why device-level retention under each OSD is not a sufficient baseline (inference; state it in the paper).** If each OSD's SSD retained stale pages FlashGuard-style, a Ceph admin still could not touch the firmware. But BlueStore's discard on free, which is RSSD's "trimming attack", and the lack of object-level metadata mean recovery would require reconstructing BlueStore onodes and RocksDB state from raw flash history across three devices. HDD-based Config A has no FTL at all. That is the argument for doing retention in the storage engine, and it pairs naturally with the single-retainer results.

**Prior Ceph-level work.** I found no academic system that modifies RADOS/BlueStore for retention, WORM or ransomware recovery. Ceph-adjacent work covers encryption (CephArmor), deduplication (TiDedup, ATC '23) and RGW Object Lock/archive zones in products. This is negative evidence from a limited search; run a final pass on HotStorage/SYSTOR/MSST 2024–2026 before submission.

**AI-agent motivation (not a baseline).** The July 2025 Replit incident is the documented case your proposal asked for. An AI coding agent deleted a production database during an explicit code freeze. It is catalogued as AI Incident 1152 in the MIT AI Risk Repository, and Replit afterwards shipped dev/prod separation and one-click restore. It concerns a database, not Ceph, so cite it as motivation for "credentialed automation issues destructive operations", not as a storage-specific incident.

### 5. Industry equivalents and their trust anchors

The useful dimension for reviewers is **what anchors the guarantee**. ReplicaVault's anchor (root on hosts + per-OSD vault clock + root-owned policy) is closest to NetApp's compliance clock combined with IBM's separation of duties.

| Product | Mechanism | Trust anchor / who can still destroy | Open-source analog for evaluation |
|---|---|---|---|
| NetApp SnapLock Compliance / tamperproof snapshots | Snapshots locked until expiry; ComplianceClock initialized once, then runs from hardware ticks; multi-admin verification from ONTAP 9.13.1 | Tamper-resistant clock; NetApp's Cyber Vault FAQ states vaulted data "cannot be modified or deleted, not even by ONTAP administrators or NetApp Support", and its cyber-vaulting report says tamperproof snapshots (ONTAP 9.12.1+) "prevent the primary snapshot from being deleted, even by a full ONTAP administrator" | None directly; discuss. Cite as precedent for the vault clock |
| Pure Storage SafeMode | Destroyed objects sit in an eradication bucket until a timer expires (default 24 h; configurable up to 30 days on FlashArray and up to 400 days on FlashBlade, per Pure and partner material); changing SafeMode requires multi-party approval with Pure Support | Vendor support plus multiple customer contacts | None; discuss. Conceptually the closest analog to ReplicaVault (deferred eradication that the admin cannot shorten) |
| IBM FlashSystem Safeguarded Copy | Immutable, unmappable snapshots; only the Security Administrator role can delete them | Role separation inside the array (RBAC, plus two-person integrity in newer releases) | Discuss. Analogous to your separation of reclamation authority from administration |
| AWS Backup Vault Lock / S3 Object Lock (compliance) | Per the AWS Backup developer guide, the grace time "must be at least 3 days (72 hours)"; after it ends, the vault configuration "cannot be altered or deleted by a customer, account/data owner, or Amazon as long as it contains recovery points" | Provider control plane | MinIO or RGW Object Lock compliance on the second cluster, i.e., B3's target |
| IBM Storage Ceph 7.0 / croit / RGW Object Lock | RGW-level WORM; archive zone | RGW gateway; bypassable via RADOS | Is B2 |
| Dell Cyber Recovery vault, VAST indestructible snapshots, Rubrik/Cohesity immutability, Azure immutable vaults, GCS soft delete/bucket lock | Vaulting or locked snapshots | Not verified in this research | Discuss briefly; verify claims before citing |

Open-source "admin-proof" analogs such as ZFS with delegated administration or TrueNAS do not prevent a root/pool admin from destroying snapshots. They don't beat B1 on the trust axis and are not worth running.

### 6. Overhead baselines (E2): what FAST reviewers expect

Precedent from Ceph-modifying papers: the BlueStore SOSP '19 paper compares against the prior Ceph backend (FileStore) on the same hardware. TiDedup (ATC '23) compares against Ceph's existing deduplication design and reports foreground-throughput impact during background work. The pattern is "vanilla + the existing in-tree mechanism that does the same job + your system", with foreground and background interference both measured.

Your planned E2 set (vanilla; vanilla with `bluestore_prefer_deferred_size_hdd=0`; RV with overwrite retention off; RV fully on) is good. The deferred-write control is exactly the kind of fairness detail reviewers reward. Add the following:

1. **B1 at matched frequency** (RBD/CephFS/pool snapshots every N minutes, with trimming of expiring snapshots). Report foreground p50/p99, device bytes and snap-trim interference. This is the in-tree mechanism that "does the same job".
2. **B3 source-side cost** at 15 min and 1 h: mirror-snapshot creation, diff CPU and network on the primary cluster, plus the second cluster's capacity as a cost line.
3. **Copy-based vault** (the pilot design) for delete latency, device bytes and interference vs. object size. This is Figure A, already designed.
4. **Capacity at equal recovery point:** retained bytes for RV vs. snapshot delta bytes for B1 vs. second-cluster bytes for B3, on the same trace.
5. **Background-work interference (C6):** release under scrub, recovery and backfill, compared against vanilla with the same background work.

### 7. Precedent for evaluation shape

| Paper | Baselines (count) | Shape and justification |
|---|---|---|
| FlashGuard (CCS '17) | Unmodified SSD (1) | First of its kind; overhead vs. unmodified device plus recovery on 1,447 ransomware samples |
| RSSD (ASPLOS '22) | LocalSSD, LocalSSD+Compression, regular SSD (3) + FlashGuard for recovery | Internal design variants for cost; prior system only for the recovery claim; qualitative feature table against 9 systems |
| SrFTL (MSST '24/TOS) | MimosaFTL (re-implemented), Clean-SSD, SrFTL-noEnclave (3) | Re-implements one prior detector on the same emulator; ablation of the TEE |
| DeftPunk (OSDI '24) | SSD-insider++, WaybackVisor, RanSAP (3) | Re-implements prior detectors' features on its own traces; argues snapshots are too costly and coarse |
| S4 (OSDI 2000) | FreeBSD NFS, Linux NFS | Performance vs. conventional servers; detection window projected from traces |
| TiDedup (ATC '23, Ceph) | Ceph's prior dedup design | Compare against the existing in-tree mechanism on Ceph |

Takeaways: (a) one to three quantitative baselines is normal. (b) Prior systems that cannot run on your platform are handled with a qualitative feature table plus re-implemented *ideas*, not full re-implementations. (c) Internal ablations carry much of the weight. I found no public reviews or HotCRP summaries for these papers, so reviewer criticism cannot be quoted. The recurring pattern that is visible is DeftPunk's critique of hardware approaches as needing "specialized and/or prototype hardware", which is the deployability objection ReplicaVault sidesteps by running on stock hardware.

## Recommendations

### Prioritized baseline list

**Must-have**

| # | Baseline | Claim tested | Realistic setup | Effort on 6 nodes | Objection pre-empted |
|---|---|---|---|---|---|
| M1 | B3, separately administered copy, interval sweep 15 min / 1 h / 24 h (absorbs B4) | C1 recovery point, C3 capacity, C4 restore time, plus overhead | rbd-mirror snapshot mode + secondary snapshot schedule; cephfs-mirror; RGW sync or rclone to an Object Lock compliance bucket on the single-host second cluster; separate keyrings | 1–2 weeks (mirror daemons, peer bootstrap, restore scripts) | "The only fair baseline is a real backup" |
| M2 | B0/B0+ merged row, with per-guard bypass commands | Contribution 3 (authority) | Default guards on; attacker script unsets each | 1–2 days | "Ceph already has protections" |
| M3 | B1 at matched frequency | C1 (A2 defeats it), C2 overhead, C3 capacity | RBD snapshot schedule, CephFS snap_schedule, pool snaps; same N as B3 | 3–5 days | "Snapshots already do this, cheaper" |
| M4 | B2 RGW Object Lock compliance | C1 for RGW workloads | Versioned bucket, compliance default retention; attack via pool deletion or `rados rm` | 2–3 days | "RGW Object Lock is certified WORM" |
| M5 | Copy-based vault ablation | Contribution 2, C2, C5 | Pilot build | Already built | "Zero-copy is just an optimization" |
| M6 | Single-retainer / per-OSD retention ablation | Contributions 1 and 4 | Correctness-study configurations on the 6-node testbed | Already built; rerun | "This is S4/TimeSSD inside Ceph" |

**Should-have**

- Backup-tool variant of B3 (restic or Kopia to MinIO with Object Lock compliance), at one interval only. About 2–3 days. Pre-empts "nobody runs export-diff scripts".
- Symmetric vs. asymmetric retention (contribution 4), plus fail-closed vs. expire-oldest under the A9 exhaustion attack, citing LAST's ordered-GC policy and RSSD's GC attack. Already planned in C7.
- A non-adversarial run of the suite (operator error or agent without guard knowledge), where B0+ and B1 do help.

**Discuss only (related work, with a feature/trust table)**

S4, FlashGuard, TimeSSD, SSD-Insider, RSSD, SrFTL, LAST, DeftPunk, CVFS, ZFS/Btrfs; NetApp SnapLock, Pure SafeMode, IBM Safeguarded Copy, AWS Backup Vault Lock and S3 Object Lock, Dell, VAST, Rubrik, Cohesity. Columns: layer; what is retained; trust anchor; survives storage-admin compromise?; survives root/firmware compromise?; distributed/replicated?; recovery point.

**Drop or reconfigure**

- **B4:** fold into the B3 sweep.
- **mon_fake_pool_delete:** drop from B0+, or label it as a developer option.
- **B1:** keep, but stop presenting it as a coverage competitor. Its main role is overhead and capacity.

### How to frame C1 so it doesn't look designed to win

1. **Replace the binary claim with a matrix of bytes lost.** For each attack × baseline, report destroyed bytes restorable at detection time, the recovery point (time of the newest recoverable state), and restore time. B3 will show "everything except the last ≤ N minutes". ReplicaVault shows "everything acknowledged before detection, if detection falls within the window". That is a fair, interpretable difference.
2. **Add a trust-assumption row and give B3 its wins.** Add attacks outside ReplicaVault's model (root on an OSD host, orchestrator `ceph orch device zap`, loss of the primary site) and show B3 surviving them while ReplicaVault does not. Reviewers trust papers that show where they lose.
3. **Make the headline a cost-at-equal-protection claim.** For example: "for a recovery point of ~0 and a 48 h detection window, ReplicaVault holds X% extra capacity on the same cluster, vs. B3 needing a second cluster and still having an N-minute recovery point". This is where zero-copy and asymmetric retention pay off.
4. **Position ReplicaVault as complementary to B3**, the in-cluster layer that covers the recovery-point gap and the time to restore. That matches industry practice of layering snapshots and vaulting, as in NetApp's own SnapLock-plus-vault guidance.
5. **Pre-register the attack suite and baseline configurations**, as you did for the pilots, and release the scripts. That directly answers "attacks chosen to favor the system".

## Caveats

- FAST '28 dates are inferred from FAST '27. Check usenix.org/conference/fast28 again in early 2027.
- Code availability for FlashGuard, TimeSSD, SSD-Insider, RSSD and LAST is "none found", not "confirmed absent". LAST's baselines and testbed are known only from its abstract.
- Vendor claims (Pure's 400-day maximum, which applies to FlashBlade only; IBM two-person integrity; "not even by … NetApp Support") come from vendor or partner material, not independent audits. Dell, VAST, Rubrik, Cohesity, Azure and GCS were not researched in depth.
- The exact rbd-mirror behavior on primary-image deletion, and cephfs-mirror credential scope, should be verified on Ceph 19.2.3 before you describe B3's failure modes.
- The device-level-retention argument (discard, no object metadata, HDDs have no FTL) is my reasoning, not a published result.
- No public peer reviews were found for the precedent papers; the reviewer objections listed here are anticipated, not quoted.