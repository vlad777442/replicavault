# ReplicaVault: Bounded Recovery After Authorized Destruction in Replicated Object Storage

**Research proposal — paper three · Revision 5, November 2026**
Vladislav Esaulov, advised by Lipeng Wan, Georgia State University

Revision 5 replaces revision 4. Since revision 4, three more studies built the rest of version 1: PG-level destruction (October 22 – November 2), overwrite retention (November 8–13), and the reclaimer with fixed windows (November 14–26). Overwrites, which revision 4 called a stretch goal, are now covered. The evaluation plan (§5) is rewritten around the comparison a reviewer will ask for: a separately administered copy. Appendix C lists every change.

---

## 1. Summary

Replication protects data against hardware. It does not protect data against the storage system itself. When an operation is *authorized* (a `rados rm`, a pool deletion, a size reduction, an overwrite) Ceph applies it faithfully to every replica. The redundancy that took three times the capacity to buy is destroyed in the same instant as the data it protected.

These operations are exactly what an attacker performs after stealing administrative credentials, and what a mistaken operator or a misbehaving automation agent issues by accident. Ceph's existing safeguards answer to the same administrator: pool flags, the pool-deletion guard and snapshots can all be reversed, and RGW Object Lock is enforced in the gateway, so anything that talks to RADOS directly bypasses it.

ReplicaVault separates **logical destruction** from **physical reclamation**:

- A destructive operation completes normally. Every replica agrees on the result, clients see normal semantics, the PG log records it, and peering treats it as authoritative.
- On two OSDs, the primary and one retaining replica, the destroyed data is not freed. In the same transaction, BlueStore moves it into a **vault** outside every placement group:
  - for a deleted object, its onode;
  - for a deleted pool, its PG collections, which are retired in place;
  - for overwritten bytes, an **epoch-start record** that holds the replaced extents.

  The blocks stay where they are; nothing is copied in the common case.
- A **reclaimer inside each OSD** releases a vault entry only after its retention window expires. The window comes from a root-owned policy file and is measured on a per-OSD vault clock that no wall-clock or NTP change can advance. No Ceph command can shorten a window or release an entry.
- Restore writes the data back as new objects, never rolling history backward.

Detection of an attack no longer has to succeed before the damage is done, only before the window closes.

Six studies on Ceph v19.2.3 built and tested version 1 (§6). The work rests on three hypotheses:

- **H1 (overhead).** Retention costs metadata, not data, in the common case: deletes, pool deletions and overwrites run at vanilla speed, with costs proportional to object count and omap, not bytes. The remaining costs are a fragmentation penalty for sequential reads after random overwrites (the price of redirect) and slower snapshot trimming.
- **H2 (coverage).** For destruction issued through Ceph's command surface, whenever detection occurs within the window (measured in vault time), ReplicaVault restores:
  - every deleted object and destroyed PG to its state just before the destruction, a recovery point of about 0;
  - every overwritten, truncated or zeroed object to its state at the start of the epoch, a recovery point of at most one epoch. Legitimate writes made earlier in the same epoch are lost, and the epoch length is the dial.

  Retained state survives the permanent loss of any one OSD: for the whole window with symmetric windows, and until T2 with asymmetric ones. No Ceph command can turn retention off or release early.
- **H3 (affordability).** Under realistic churn, retention holds a bounded share of capacity: the bytes destroyed within one window, on two OSDs. That is less than the alternatives need for comparable protection, and it returns after release.

---

## 2. Motivation

### 2.1 Replication multiplies data, not history

Three-way replication turns one object into three copies, one delete into three deletes, and one overwrite into three overwrites. Neither replication nor erasure coding provides a way to undo an operation the system accepted as legitimate. That job is left to snapshots, versioning and external backups. These cost capacity, need management, and, inside Ceph, are controlled by the same authority an attacker would hold.

### 2.2 Ceph's safeguards answer to the attacker

| Safeguard | How an administrator removes it |
|---|---|
| RGW Object Lock and versioning | Enforced in the gateway; direct RADOS operations, or deleting RGW's pools, bypass it |
| Pool `nodelete` / `nosizechange` flags | `ceph osd pool set <pool> nodelete false` |
| `mon_allow_pool_delete = false` | `ceph config set mon mon_allow_pool_delete true` |
| Pool and self-managed snapshots | `rmsnap` / `rbd snap purge`; the snap trimmer then reclaims the data |
| RBD trash | `rbd trash rm` / `purge` by the same administrator |
| External backups | Effective, but outside the cluster, with their own cost and recovery-point gap |

### 2.3 Who holds the admin keyring

- **Attackers with stolen credentials.** Ransomware operators now aim first at recovery denial: they map and delete backups and storage before encrypting (Mandiant M-Trends 2026). Backups are targeted in most attacks (94–96 % in the 2024 Sophos and Veeam surveys).
- **Human operators making mistakes.** The wrong pool deleted, the wrong size reduced, a cleanup script run against the wrong cluster.
- **Automation and AI operations agents.** Agents that operate infrastructure with administrative credentials, including LLM-driven Ceph agents such as CephMaestro, can issue destructive commands through a model error, a misread instruction or prompt injection. A documented case: an AI coding agent deleted a production database during an explicit code freeze in July 2025 (AI Incident Database / MIT AI Risk Repository; verify before citing).

None of them needs root on the storage hosts. ReplicaVault is designed for exactly that gap.

### 2.4 Deletion and overwrites

The ransomware behavior that dominates current reports writes **in place**: full or *intermittent* encryption, which encrypts only part of each file for speed (SentinelLabs 2022; CISA AA24-109A on Akira), increasingly at the hypervisor datastore level. On RBD, all of it reaches RADOS as overwrites, not deletes. Delete retention alone would leave virtual machine disks, Ceph's main block workload, unprotected. Version 1 therefore retains both: destruction by deletion (backup and pool wiping, operator error, agents) and destruction by overwrite (encryptors). No published data says what share of attacks uses each pattern, and the paper says so.

---

## 3. Threat model and scope

### 3.1 Attacker

| Capability | In scope? |
|---|---|
| Any librados operation: `rm`, `writefull`, `write`, `truncate`, `zero`, omap and xattr operations | Yes |
| Any monitor or manager command: pool delete, size changes, flags, `config set`, `osd lost`, `force-create-pg`, `mark_unfound_lost` | Yes |
| Every OSD command: `ceph tell`, including every admin-socket command, since all of them are reachable through `tell` with Ceph credentials alone | Yes |
| Shaping placement: marking OSDs out, lost or destroyed; `pg-upmap-items`, `pg-temp`, `primary-temp` | Yes |
| Spoofing the time source (NTP) | Yes |
| Filling the cluster (capacity exhaustion) | Yes, for availability only |
| Orchestrator access (cephadm, Rook/Kubernetes) | **No**, see below |
| Root on OSD hosts, raw device access, physical destruction, modified OSD binaries | **No** |

**The orchestrator exclusion is essential, and it is a stated deployment precondition.** In a default cephadm deployment, Ceph admin credentials *are* root: cephadm stores its SSH private key in the monitors' config-key store, and cephadm's own error message tells administrators to read it back with `ceph config-key get mgr/cephadm/ssh_identity_key` (`src/pybind/mgr/cephadm/module.py:1194, 1759` at v19.2.3). Custom container specs also accept `privileged` and host `bind_mounts`. ReplicaVault therefore requires a deployment where Ceph credentials cannot drive the orchestrator: no cephadm, or its key removed from the hosts outside maintenance windows. In Rook, Ceph credentials and Kubernetes control must belong to separate principals.

### 3.2 Defender and trusted computing base

The defender retains root on the storage hosts through an out-of-band channel. The trusted computing base is:
- the OSD binary;
- the host operating system and root;
- the local `ceph.conf` on each OSD host;
- the root-owned retention policy file.

Recovery is performed from the hosts, after the compromised credentials are revoked.

### 3.3 Operations covered

- **Version 1 (built and tested):**
  - object deletion, including deletes applied through recovery;
  - pool deletion, size reduction and stray-PG removal;
  - `mark_unfound_lost delete`;
  - overwrites, truncates and zeros of object data;
  - snapshot trimming.
- **Out of scope, and stated as limitations:**
  - omap and xattr overwrites (they live in RocksDB, not in blocks; RGW bucket indexes and CephFS directory objects are affected);
  - erasure-coded pools;
  - corruption that stays undetected for longer than the window;
  - availability under capacity exhaustion (the design fails closed: nothing is released early, and writes stop);
  - the retainer gap for FULL_FORCE and MDS-claimed writes (§4.7), which costs availability, not retained data.

---

## 4. Design

### 4.1 The contract

For a destructive operation on object *O*:

1. The operation takes effect immediately on every replica, with normal semantics; the PG log records it, and peering and recovery treat it as authoritative.
2. Two OSDs, the PG's primary and one retaining replica (acting rank 1), each retain the destroyed state until their windows expire:
   - for a delete, *O*'s data, xattrs and omap;
   - for an overwrite, truncate or zero, *O*'s state at the start of the current **epoch**: its size, its existence and the bytes replaced.
3. The vault is never part of a placement group, and can never become authoritative: peering, backfill, recovery, scrub, stray removal and PG split and merge never see it.
4. **Durability**, stated per case:
   - **Ordinary replicated operations with two distinct retaining OSDs on different hosts.** The client's acknowledgement comes only after every replica has committed, and each retainer's vault operation commits in the same transaction as the operation itself. So at acknowledgement both copies are durable, and the retained state survives the permanent loss of either. With symmetric windows this holds for the whole window; with asymmetric windows (T1 > T2), until T2, after which one copy remains.
   - **Degraded operations with one eligible holder** (size 1, or an acting set of one): one copy, on the primary.
   - **PG-level destruction.** There is no client acknowledgement of a PG's removal: the monitor acknowledges the command, and each holder retires its PG when it processes the new map, in the transaction where vanilla Ceph would start removing it. The data is never freed, and every holder keeps it.
   - **Strays:** one copy on the dropping OSD, of data that is live elsewhere, unless that OSD was declared lost.

   **Epochs are per OSD.** Each OSD's vault clock sets its own epoch boundaries, and their phases differ (by up to minutes in the reclaimer study). An RBD image spans objects on many OSDs, so its restored "epoch-start" state may combine object states from slightly different instants. Whether ReplicaVault gives an image-wide recovery point, or only a per-object one, is the first question the evaluation's pilot answers (§5.4, P0). A candidate fix keeps expiry on the vault clock but numbers epochs from the wall clock, never backward and at least once per epoch of vault time.
5. Restore writes new objects; it never rolls a PG log backward.

Invariants checked after every scenario: **no resurrection** (a vault entry never makes destroyed data reappear through normal operation), **no durability loss** (retention never reduces live redundancy), and **no early release**.

### 4.2 Deletes: moving the onode

BlueStore's move-rename is extended to move an onode from a PG collection into a reserved vault namespace of the OSD's meta collection, metadata only:
- the onode key, its extent-map shards and omap keys are rewritten;
- the onode and its blobs are re-homed in memory, reusing PG-split logic;
- space accounting moves from the object's pool to the meta pool;
- nothing is allocated or freed.

The move is queued in the same BlueStore transaction as the PG transaction, ahead of it, so the object is either live and unvaulted, or gone from the PG and present in the vault. Using an ordinary onode as the retention pin means the allocator rebuild after a crash, fsck and repair already protect it, with no on-disk format change.

**Shared blocks.** An object whose blocks are shared with a snapshot clone cannot simply move. A sole-owner test, reusing BlueStore's own reference counting, unshares the blocks in the same transaction when the object is their last owner; otherwise the entry is copied. On an RBD workload whose snapshots had all been purged, this took the copy share from 100 % to 0 %, and `rbd rm` from 57–141 s back to vanilla's 1 s.

**Choosing the retainers.** The primary vaults every destruction, and so does the next OSD in the acting set, ordered primary-first. Both are recomputed for every operation. A single retainer fails in three ordinary cases the correctness study found (size 1, `primary-temp`, and a retainer that crashes and is purged as a stray); having the primary vault too closes all three without a protocol change.

### 4.3 PG-level destruction

- **Pool deletion: retire, don't remove.** Every OSD that holds a PG of the deleted pool writes a marker into the PG's own metadata object and leaves its objects in place. Boot-time enumeration skips retired collections. The cost is O(1) per PG, whatever the pool's size or snapshots. Every holder retains (k = size), because retiring writes no new data and a pool's OSDs cannot reliably tell their role once the pool is gone.
- **Stray removal and size reduction:** each object is vaulted per object on the OSD that drops it. A stray's window is T2 by default, and T1 when the OSD was declared lost after it last updated the PG, which is decidable locally from the OSD map. In that case its copy may be the only one.
- **Recovery deletes** (`mark_unfound_lost delete`): vaulted on every OSD that applies them.

The attack that destroys the only copy on vanilla Ceph (shrink to one replica, declare the OSD lost, force-recreate the PGs) loses nothing.

### 4.4 Overwrites: epoch-start records

Overwritten, truncated, zeroed and snapshot-trimmed blocks are retained once per object per **epoch**, so the vault holds each object's state at the epoch start. Versions written and overwritten within an epoch are not kept, which bounds the capacity by the unique bytes overwritten per epoch.

- **The record.** One vault onode per (object, epoch) in the meta collection holds the epoch-start size, whether the object existed, its holes, and the replaced extents. The record alone decides what to retain, so retention never depends on in-memory state, and a restart neither loses nor over-retains.
- **Redirect.** BlueStore writes some small overwrites in place, through its deferred-write journal. On the first touch in an epoch, ReplicaVault skips that path, so the old blocks are freed and kept zero-copy. Retention then does not depend on configuration an attacker can change (`prefer_deferred_size`, `max_blob_size`).
- **Copy fallback.** Compressed data is copied into the record.
- **Snapshot clones by reference.** When a snapshot clone is trimmed, the blocks it shares with the head or with other clones are retained by reference, without copying.
- **Restore.** An object's epoch-start state is its current content, or its deleted-object entry, overlaid with the epoch's records, newest first.

### 4.5 The reclaimer and the authority over release

- **Where it runs.** Release needs BlueStore transactions, so the reclaimer is a thread inside each OSD. A separate daemon would need a command interface, and every admin-socket command is reachable through `ceph tell` with Ceph credentials alone. The authority over release is therefore not a process, but the root-owned policy file and the vault clock.
- **Policy file.** One root-owned file (`root:root 0644`, every parent directory root-owned and not writable by others) sets per-pool-ID windows **(T1, T2, T3)** for the primary, the retainer and other holders, plus global and per-pool freeze. It is re-read every 30 s; no Ceph command and no non-root signal reloads it. If it is missing, malformed or writable by anyone but root, nothing is released and the OSD raises a cluster warning. Root may lengthen or shorten windows; a shortening is logged as a cluster warning, also across restarts.
- **Vault clock.** Each OSD keeps vault time from the monotonic clock, with a persisted high-water mark and a lease. It never moves backward, holds after every restart, and does not count downtime. Wall-clock and NTP steps have no effect.
- **Expiry.** Entries store when they were retained, never when they expire. An entry's effective expiry is the later of its own expiry and that of every older entry of the same object on that OSD, so a newer entry is never released before an older one that needs it for restore.
- **Locked options and command guard.** In an OSD, every option that affects retention, release, store integrity or code loading (39 options, including every `rv_*` and `bluestore_debug_*` option, `log_file` and `osd_class_dir`) is read only from the local `ceph.conf`: MON values are ignored, and runtime changes are refused. Every command that destroys data or writes the meta collection outside the PG path (11 commands, including `truncobj`, `bench`, `abort` and `assert`) is refused.

### 4.6 Windows

Windows are set per pool by the administrator, as tuples in the policy file. They follow the advisor's design: preset tuples such as (1 h, 30 min, 0) or (10 h, 5 h, 0), and a dynamic setting.

Mapping onto entry kinds:
- object deletes and overwrite records: T1 on the primary, T2 on the retainer;
- retired collections and recovery deletes: T1 on every holder;
- strays: as in §4.3.

**Asymmetric windows (T1 > T2) trade durability for capacity.** After T2 expires, an entry has one copy, with single-copy durability, and the paper reports that tail separately.

**Dynamic windows** are designed to only lengthen, above a fixed floor, never to shorten. The planned signal is the deletion pattern (the cumulative share of a pool destroyed over a long horizon), not the access pattern, which the attacker controls. The reclaimer already provides the three hooks they need: entries store retention time, the effective window is a maximum over rules, and per-pool deletion counters are kept durably.

### 4.7 Capacity, fullness and fail-closed

Vault bytes are allocated space, so they count toward OSD fullness. Nothing in the release decision reads fullness, so pressure can never bring a release forward.

**Retention breaks an assumption behind Ceph's full-cluster handling.** On a FULL pool, Ceph still admits FULL_TRY writes that do not grow an object, because in vanilla Ceph they free what they replace. Under retention, the replaced bytes are kept, so those writes keep growing the store. Testing showed they drive the OSD to BlueStore ENOSPC, where the store can wedge and the OSD no longer starts. ReplicaVault therefore treats a write into existing bytes as growth while retention is on, and refuses it with ENOSPC on a FULL pool and at the failsafe ratio. Deletes stay admitted, as zero-copy moves.

A FULL cluster stays available for reads and deletes. The way out is root's: shorten a window or unfreeze, and release frees the space.

**Remaining gap.** FULL_FORCE writes, and writes claiming the MDS exemption through a client-encoded request ID, skip the pool FULL check. They can still push a *retainer* to ENOSPC: an availability gap, not a loss, since the vault of a wedged store stays readable offline. The fix (the primary consulting its OSD map for FULL acting OSDs) is planned for v2.

### 4.8 Restore

Restore is offline today. The OSD holding the entries is stopped, entries are read with the vault tools, and objects are written back as new objects, into a new pool when the original is gone. Every restore in the studies matched the client's checksums. Online and zero-copy restore are future work. An online tool must flush BlueStore's deferred writes first, because a vault read while the OSD runs can otherwise return stale bytes.

---

## 5. Evaluation

### 5.1 Testbed

Six CloudLab c220g2 nodes (2 × 10-core Xeon E5-2660 v3, 160 GB, a dual-port 10 GbE NIC, one 480 GB SATA SSD and two 1.2 TB 10K SAS HDDs each):

- **Roles:**
  - 4 OSD hosts, with the MONs on 3 of them;
  - 1 client and attack driver;
  - 1 separately administered second cluster, whose keyring the attacker does not hold.
- **Two device configurations,** run in turn:
  - **A:** HDD data with the DB/WAL on the SSD, 8 OSDs;
  - **B:** SSD OSDs, one per host.
- **Builds:** release builds (RelWithDebInfo) of vanilla v19.2.3 and ReplicaVault, deployed by scripts without cephadm, following the deployment rules.

Every earlier number came from one host and a Debug build. Those numbers are indicative only; the paper's figures come from this cluster.

### 5.2 How the comparison is framed

Alternatives fall into two classes by who can destroy the protection:

| Class | Systems | Who can destroy the protection |
|---|---|---|
| Same authority | vanilla Ceph with its safeguards, in-cluster snapshots, RGW Object Lock | the Ceph admin keyring |
| Separate admin domain | an immutable copy on a second cluster, synchronized every N minutes | the second cluster's admin, or root on its hosts |
| Separate reclamation authority, same hosts | ReplicaVault | root on the OSD hosts, or the orchestrator |

**A separately administered copy is ReplicaVault's real competitor.** It does not lose to this attacker: it loses what was written since its last completed sync, and it costs a second cluster. The paper compares the two on four axes:
- **measured recovery point**, the age of the newest state actually restored, not a configured schedule:
  - for ReplicaVault, about 0 for deletes and PG-level destruction, and up to one epoch for overwrites;
  - for the copy, up to its sync interval plus the time a sync takes to complete;
- **extra capacity and hardware;**
- **restore time;**
- **trust assumptions**, with one row per failure domain and no winner assumed:
  - one host lost permanently: ReplicaVault's second copy is on another host, so it is expected to survive while both copies are durable; root-taken disk snapshots on that host die with it;
  - all primary hosts lost, the second cluster intact: the copy wins;
  - site loss: analysis only, since the testbed's second cluster is in the same rack.

ReplicaVault is presented as the in-cluster layer that complements a separate copy, not a replacement for it.

### 5.3 Systems compared

| | System | Role in the evaluation |
|---|---|---|
| B0 | vanilla Ceph, with and without its safeguards (each with the exact command that removes it) | reference row; evidence for the destructive-path inventory |
| B1 | scheduled in-cluster snapshots at matched intervals, and once **aligned with ReplicaVault's epoch boundaries** | mainly overhead and capacity. The epoch-aligned run has ReplicaVault's overwrite recovery point, so it isolates authority and cost. A same-authority row in the coverage matrix |
| B2 | RGW versioning with Object Lock, compliance mode | RGW workloads: a successful recovery of the protected version first, then the RADOS-level bypass |
| B3 | separately administered copy: `rbd-mirror` in snapshot mode with secondary-side snapshots, `cephfs-mirror`, RGW into an Object Lock bucket, and scheduled `rados export` of raw pools, all on the second cluster; **intervals of 15 min, 1 h and 24 h**. Every interface shows a known checkpoint still restorable after another sync cycle | **the main competitor** |
| B5 | root-taken LVM thin snapshots under each OSD's data and DB/WAL devices, taken consistently | the "why not just snapshot the disks as root?" baseline; at least one representative experiment |
| B3-tool | the same as B3 with a backup tool (restic or Kopia into Object Lock), 1 h | cut first if time runs short |
| RV | ReplicaVault | |

The academic systems (S4, FlashGuard, TimeSSD, SSD-Insider, RSSD, SrFTL, LAST, DeftPunk) cannot run on Ceph and are compared in a trust table (§8), not measured. Ablation AB1 (k = 1) stands in quantitatively for per-device retention inside a replicated store.

### 5.4 Experiments

| | Experiment | Claim |
|---|---|---|
| P0 | **A pilot incident, run first**, with an explicit timeline: manifest M0 and an aligned B1 snapshot at the epoch start; a flushed legitimate write giving manifest M1; B3 capturing M1; then in-place encryption before the next epoch, and a repeat with the incident before B3 captures M1. Recovered through ReplicaVault, epoch-aligned B1 and B3, each image must open, pass a guest filesystem check and match one manifest exactly. A legitimate write spanning two objects on different primaries tests whether ReplicaVault's per-OSD epochs give an image-wide recovery point | H2 |
| E1 | **The comparison matrix:**<br>• attacks A1–A10: mass delete; snapshot purge, then delete; pool deletion; size 1 + `osd lost` + `force-create-pg`; `mark_unfound_lost delete`; in-place and intermittent encryption on RBD; RADOS-level overwrite, truncate and zero; attempts to switch retention off; capacity exhaustion; destruction propagating through a mirror;<br>• each against every system, measuring restorable bytes at detection time, surviving legitimate writes, measured recovery point and restore time, with separate success criteria for deletes and overwrites;<br>• the trust rows: one host lost (at acknowledgement, while both copies are durable, after T2), all primary hosts lost;<br>• a non-adversarial run, where safeguards and snapshots do help | H2 |
| E2 | overhead, configs A and B: fio on RBD, rados bench, delete rate, CephFS metadata, RGW. Against vanilla, vanilla with `prefer_deferred_size_hdd=0` (the fair write baseline), retention off, and B1's and B3's source-side cost | H1 |
| E3 | fragmentation: sequential reads after random overwrites, across epochs and after release | H1 |
| E4 | capacity over time, and **storage cost against measured recovery-point age**, with every system on one plot: ReplicaVault at several epoch lengths, B1 at its intervals and epoch-aligned, B3 at its intervals. Reported as baseline bytes, history bytes, total physical bytes across both clusters, and peak occupancy of the busiest OSD | H3 |
| E5 | restore time: RBD image, pool, objects, pre-encryption state; RV against B3 | H2 |
| E6 | deleting a pool of 1M objects: wall time and RocksDB growth | H1 |
| E7 | snapshot trim cost, profiled | H1 |
| E8 | client latency during a large release | H1 |
| E9 | recovery, backfill, deep scrub and OSD start with a large vault | H1 |
| AB1 | **The causal test for two retainers, run early:** reproduce the correctness study's 164-of-320 sequence with the original single-replica retainer, then change only the retainer policy (primary alone, replica alone, both, every holder); then permanent device loss for k = 1, 2, 3, distinguished from a process restart | design choice |
| AB2–AB6 | zero-copy against copy; redirect against copy mode; symmetric against asymmetric windows, with the long-window holder lost after T2; stray retention on and off; epoch length (5, 10, 30 min) against overwrite recovery point and record capacity | design choices |

**Pre-registration, in two stages.** The pilot P0 and AB1 are pre-registered first. The full matrix is pre-registered after them and before any E1 run, because they establish which acknowledgement and epoch boundaries the implementation provides; they may fix definitions, never thresholds. Only the guarantees are pass/fail:
- coverage inside the window, measured in vault time, with separate criteria for deletes (state just before the destruction) and overwrites (state at the epoch start). Coverage counts only if the defender's freeze took effect on the required holders before their deadlines; the freeze latency, and so the detection margin an operator needs, is measured;
- durability per case (§4.1, item 4);
- no early release, checked against an independent manifest of expected entries, recording each entry's last observed presence, first observed absence and deadline;
- release within the stated bound after expiry;
- the capacity bound under failures;
- clean fsck.

Recovery-point age is the incident time minus the source time of the newest verified clean state, not the detection time.

Performance and every baseline's results are report-only, with their expected direction written down in advance.

---

## 6. Evidence so far

Everything below ran on Ceph v19.2.3, from patch series that rebuild each prototype exactly from a clean checkout. Pass/fail criteria for each study were committed before any of its code was written and never edited. Every scenario ran on unmodified Ceph first. All numbers come from one host, mostly a Debug build, and are indicative only.

| Study | Dates | Result |
|---|---|---|
| Pilot | Sep 25–26 | A replica can hold hidden pre-delete data without disturbing peering, backfill, recovery or scrub: 12 scenarios, 75 runs, 646/646 vault checks intact |
| Correctness | Sep 28 – Oct 2 | Three ways a naive design loses acknowledged deletes, found and fixed. With one retainer that crashes and returns as a stray, **164 of 320 deletes were lost**; with the primary also vaulting, **0 of 320** |
| Zero-copy | Oct 3–6 | Deletes move the onode, metadata only. Delete latency and device bytes match vanilla from 4 KiB to 128 MiB; the copying vault was 33× slower at 128 MiB. 30/30 allocator-rebuild runs after crash and disk fill left no vault block on the free list |
| PG-level destruction | Oct 22 – Nov 2 | Pool deletion by retired collections: every object intact on every holder, at vanilla speed (3,000 objects: 16–19 s against 17 s; 100k objects: 408/444 s against 432/477 s). The attack sequences that destroy the only copy on vanilla: **15/15 lost on vanilla, 0/15 on ReplicaVault**. Snapshot copy share 100 % → 0 % with the sole-owner unshare |
| Overwrite retention | Nov 8–13 | Every touched object restored exactly to its epoch-start state, including under crashes, with zero-copy carrying 97–100 % of retained bytes (compressed data and clones excepted). The attacker's config settings did not defeat it. Cost: sequential reads 35 % slower after random first touches (HDD) |
| Reclaimer, fixed windows | Nov 14–26 | No entry of any kind was released early, under ±3-day clock steps, restarts, policy tampering, `rv_*` changes through Ceph, and a real FULL cluster. Crash mid-release resumed cleanly 10 times. A 223 GiB vault was released (337.6 GiB freed) with no visible client-latency effect. Snapshot-clone retention by reference: copy share 0 % (OW: 100 %). Attacks on the retention settings: none succeeded |

Two lessons carry into the evaluation:
- "retained" is checked against the disk and the client's checksums, never against logs;
- crash timing scales with the operation, and every crash run records whether its kill landed mid-operation.

Two pre-registered conditions were not met as written, and are stated in the paper:
- over-retention after a failure is bounded by one object's size *at the takeover*, not at the epoch start (fixing it needs a role handover in replication messages, v2);
- snapshot trimming is 3.6× slower than baseline in the Debug build (to be profiled on the release build).

---

## 7. Contributions

The idea: **in a replicated store, replicas can agree that data is destroyed while the storage engine beneath them keeps it, out of the administrator's reach. Doing that correctly requires deciding which replicas retain, how retention is ordered against the operation, when an operation may be acknowledged, and who may release what is retained.**

1. **Correct delayed reclamation in a replicated object store.** Destruction stays authoritative under peering, backfill, recovery and scrub, while designated OSDs retain the destroyed state. The correctness conditions (which OSDs retain, ordering, acknowledgement) tolerate any single OSD failure, and are demonstrated by systematic failure and placement injection, including three failure modes of naive designs.
2. **Zero-copy retention inside a general-purpose storage engine,** for deletes (onode moves), pool deletion (retired collections) and overwrites (epoch-start records with redirect). Retention costs metadata, not data, in the common case. Because the retention pins are ordinary BlueStore objects, crash recovery, allocator rebuild and fsck protect them with no on-disk format change.
3. **Separation of the authority over release from storage administration:** a reclaimer whose authority is a root-owned policy and a monotonic vault clock, locked options and a command guard. This comes with an inventory of every destructive path reachable from Ceph's command surface and how each is closed, including a failure mode it uncovered in Ceph's full-cluster handling under retention.
4. **Per-replica windows,** with their capacity and durability trade-off characterized, and the comparison against a separately administered copy as a trade-off curve.

**Not claimed:** ransomware detection; omap and xattr overwrites; protection against root, orchestrator or site compromise. Retaining old data beneath a compromised privilege level is established at the device and single-server level; the contribution is doing it correctly, and without copying, inside a distributed replicated store.

---

## 8. Related work and delta

**Self-securing and time-travel storage.** S4 (OSDI 2000), CVFS (FAST 2003), FlashGuard (CCS 2017), Project Almanac/TimeSSD (EuroSys 2019), SSD-Insider (ICDCS 2018), RSSD (ASPLOS 2022), SrFTL (MSST 2024 / TOS) and LAST (CCS 2025) retain old data beneath a compromised host, on a single server or inside SSD firmware. *Delta:* in a replicated store, retention must coexist with the replication protocol and choose its retainers so that a single failure does not lose what a client was told is retained, which the obvious choices get wrong (§6). Device-level retention under each OSD would also lack object metadata: recovery would mean rebuilding BlueStore state from raw flash history across devices, BlueStore's discards are RSSD's trimming attack, and HDDs have no FTL. RSSD's attacks on retention (GC pressure, slow destruction, trimming) map onto ReplicaVault's exhaustion attack, the waiting-out attack, and discards, and the evaluation runs all three.

**Distributed recovery from ransomware.** DeftPunk (OSDI 2024) recovers Alibaba's cloud block store from ransomware using delayed garbage collection and snapshots on an append-only file system, triggered by detection, with the provider trusted. *Delta:* ReplicaVault is detection-agnostic, treats the storage administrator as the adversary, and runs on a self-operated open-source store.

**Products.** Pure SafeMode (deferred eradication that the administrator cannot shorten without vendor support) is the closest industry analog. NetApp SnapLock Compliance and tamperproof snapshots anchor retention in a tamper-resistant clock, the precedent for the vault clock. IBM Safeguarded Copy separates the roles of storage and security administrators. AWS Backup Vault Lock and S3 Object Lock in compliance mode anchor it in the provider's control plane. *Delta:* each anchors the guarantee in a vendor or provider; ReplicaVault anchors it in host root on a self-operated cluster, and needs no retention committed at write time. Vendor claims are cited as vendor claims.

**Ceph's own mechanisms.** RADOS snapshots, RBD trash, pool flags, RGW Object Lock, and mirroring (§2.2). *Delta:* every one is reversible by the administrator, or, for mirroring, propagates the destruction unless its target is immutable and separately administered (B3).

**Ransomware detection.** *Delta:* ReplicaVault is detection-agnostic. It turns the detection deadline from "before the damage" into "before the window closes".

*Citation status:* verify every venue, figure and vendor claim before submission, and run a final search of HotStorage, SYSTOR and MSST 2024–2026 for Ceph-level retention work. None was found so far.

---

## 9. Venue and schedule

**Primary target:** FAST '28 spring deadline, expected mid-March 2027 (inferred from FAST '27's March 17 deadline; confirm when the call appears). The fall deadline (around September 2027) is a fallback. **Alternatives:** EuroSys 2028, or USENIX Security if the security framing leads.

| Dates | Work |
|---|---|
| Sep 25 – Nov 26, 2026 | **Done:** the six studies of §6 |
| Nov 30 – Dec 4 | Evaluation bring-up on the c220g2 cluster; evaluation plan and criteria pre-registered |
| Dec 7 – Dec 18 | Ablation options, baselines (B3 first), attack driver, harness, plot scripts |
| Dec 21 – Jan 15, 2027 | Experiments: the pilot incident P0 and AB1 first, then E1, E2–E4 with the epoch sweep, the other ablations, E5–E9 (holiday slack) |
| Jan 11 – Jan 22 | Dynamic windows (deletion-driven extension) and the trace simulator, built in parallel with the experiments' tail |
| Jan 18 – Mar 14 | Writing: draft by mid-February, advisor review, artifact, submission |

**Cut in this order if the schedule slips:**
1. the backup-tool variant of B3;
2. the LVM snapshot baseline beyond its one representative experiment;
3. `cephfs-mirror` (B3 keeps RBD and RGW);
4. dynamic windows in the implementation (keep them in simulation);
5. the TLA+ model (keep the written argument and the scenario evidence);
6. config B for E2–E3 (keep E1's RV and B3 rows on it).

---

## 10. Risks and open questions

| Risk | Status or mitigation |
|---|---|
| Reviewers see "delayed delete" as known | The delta is replication-protocol correctness, zero-copy retention in a general storage engine, authority over release, and the trade-off against a separate copy. Cite S4, TimeSSD, RSSD and DeftPunk directly |
| The comparison looks designed to win | B3 is the main competitor, configured as operators run it, with its interval swept and its wins (root, site loss) shown; the criteria are pre-registered |
| The threat model is judged unrealistic because cephadm confers host access | Stated as a precondition with the code citation (§3.1); the evaluation deploys without cephadm |
| Single-host numbers mislead | All paper figures come from the c220g2 cluster, release builds |
| 2014-era hardware | Config B for flash numbers; a short NVMe run if time allows; limits stated plainly |
| Redirect's fragmentation cost on HDD | Measured (E3), reported as the price of zero-copy overwrite retention, with copy mode as the ablation |
| Snapshot trim slower than vanilla | Profiled on the release build (E7) |
| Omap and xattr overwrites not retained | Stated limitation; affects RGW bucket indexes and CephFS directories |
| FULL_FORCE / MDS-claimed writes can wedge a retainer | Availability only; vault readable offline; v2 fix identified (§4.7) |
| The OSD trusts a client-encoded request ID for the MDS full exemption | Inferred to be a vanilla Ceph issue; confirm on vanilla and disclose privately to the Ceph security team |
| Schedule | Prototype complete; cut list above; December 2027 graduation as a fallback |

**Open questions.**
1. What capacity does ReplicaVault need, against B3's second cluster, at equal protection on a realistic trace (E4)?
2. How long must windows be? Detection delay is a median of 14 days globally (M-Trends 2026) but 4 days in ransomware cases (Sophos); the evaluation reports coverage against window length.
3. Does a deletion-driven dynamic window catch slow destruction without false extensions on normal workloads (simulation)?

---

## Appendix A — Relation to the original plan

This proposal follows the plan Lipeng Wan shared in September 2026, with these changes:
- the threat model excludes orchestrator access explicitly, as a deployment precondition;
- PG-level destruction and overwrites are in scope;
- capacity exhaustion fails closed;
- erasure-coded pools are out of scope;
- per-replica windows take the form of the advisor's preset tuples, with dynamic windows only lengthening.

## Appendix B — Relation to prior work in this dissertation

JANUS made cross-facility data movement resilient to loss. CephMaestro showed that an LLM agent can operate a Ceph cluster, which also means an agent can destroy one. ReplicaVault bounds the damage any holder of Ceph credentials (attacker, operator or agent) can do irreversibly.

## Appendix C — Changes in revision 5

Relative to revision 4:
- **Scope (§§1, 2.4, 3.3):** overwrites, truncates, zeros and snapshot trims are in version 1, not a stretch goal. Omap and xattr overwrites are the stated gap.
- **Threat model (§3.1):** the cephadm key path is cited from source; every admin-socket command counts as reachable through `ceph tell`; NTP spoofing and capacity exhaustion are listed.
- **Design:**
  - PG-level destruction uses retired collections, not per-object moves (§4.3);
  - overwrite retention uses epoch-start records with redirect (§4.4);
  - the reclaimer is a thread inside each OSD, not a separate daemon, and its authority is the policy file and the vault clock (§4.5);
  - windows are per-role tuples, and the promotion of the primary's window through commit tracking is dropped (§4.6);
  - fail-closed relies on Ceph's full handling plus a new FULL_TRY rule, not a per-OSD vault budget that refuses operations (§4.7);
  - restore is offline (§4.8).
- **Evaluation (§5):** rewritten around the trade-off against a separately administered copy, with a new testbed layout, new baselines, a trust table, storage cost against measured recovery-point age, and new ablations.
- **After an external review (November 29):**
  - H2 and the contract state recovery points separately for deletes (about 0) and overwrites (up to one epoch), and durability precisely (both copies durable at acknowledgement; single-copy after T2 with asymmetric windows);
  - "equal protection" is replaced by a cost curve against measured recovery-point age, with an epoch-aligned B1 run and an epoch-length sweep;
  - the trust rows are split by failure domain, with no winner assumed;
  - B3 gains a raw-RADOS path and a check that checkpoints survive the next sync;
  - a pilot incident (P0) and the causal two-retainer test (AB1) run first;
  - early release is checked against a manifest before each deadline.
- **Testbed (December 4):** the evaluation runs on six CloudLab c220g2 nodes instead of d430s (more cores and memory, a larger SSD, 10K SAS HDDs, two 10 GbE ports for separate public and cluster networks).
- **After a second review (November 29):** durability is stated per case (two distinct retainers, a single holder, PG-level destruction, strays); P0's timeline is explicit, and it tests whether per-OSD epochs give an image-wide recovery point; detection, freeze and expiry are separate events, with the freeze latency measured; pre-registration has two stages; recovery-point age is defined from the incident time.
- **Evidence (§6):** adds the PG-level, overwrite and reclaimer studies.
- **Contributions, related work, schedule, risks (§§7–10):** updated to match.