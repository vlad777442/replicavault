# Simulator model (S2) — for Vlad's approval

Date: 2026-12-10. Status: **approved by Vlad on 2026-12-10, with all decisions of §9 as recommended.** Not yet run on any trace. No trace is downloaded yet (`TRACES.md` §0), so nothing here was tuned to data.

The model says, as a function of a trace, what each system retains, what that costs in physical bytes, and what recovery point it gives. Every rule about ReplicaVault cites the report or code it comes from. Every simplification is marked **[S]** and listed again in §7.

Sources:
- RC = `results/rc/RC_REPORT.md`; OW = `results/ow/OW_REPORT.md`; P5 = `docs/ReplicaVault-proposal-v5.md`; PLAN = `notes/eval/plan.md`; B3V = `notes/eval/b3-verification.md`.
- Ceph line numbers are v19.2.3 (fetched from github.com/ceph/ceph at tag v19.2.3).

---

## 0. Units and notation

| Symbol | Meaning |
|---|---|
| block | 4 KiB: BlueStore's `min_alloc_size` default for HDD and SSD (`global.yaml.in`, `bluestore_min_alloc_size_hdd`/`_ssd`, `4_K`). Every request is rounded out to whole blocks |
| object | 4 MiB of an RBD image: `rbd_default_order` = 22 (`rbd.yaml.in`). Object index = offset ÷ 4 MiB |
| volume v | one trace volume = one RBD image, capacity C_v (Alibaba `device_size.csv`; Tencent: the highest byte touched) |
| E | ReplicaVault epoch length |
| T1, T2 | ReplicaVault windows: primary, retainer |
| I | B1 snapshot interval, B3 sync interval |
| H | history kept by B1 (snapshots) and B3 (checkpoints on the secondary) |
| r | primary pool size, 3 |
| r2 | the second cluster's replication factor, default 2 |
| BW | link bandwidth for B3 transfers, default 10 Gb/s, shared by the fleet |
| live(t) | logical bytes allocated in the volumes at t: one copy, before replication |

**Time.** Trace time, in seconds. Epochs, snapshots and syncs are aligned to multiples of E or I from the trace's first midnight. Each run draws one random phase offset per configuration, so no result depends on a lucky alignment with the workload's daily cycle.

---

## 1. ReplicaVault, block workloads (RBD)

### 1.1 Overwrite records

For each object o and epoch k = [kE, (k+1)E):
- **A record exists** if any write touched o in epoch k. Count it. There is one vault onode per (object, epoch) touched (OW §1.1; P5 §4.4).
- **Retained blocks** R(o, k) = the blocks of o written in epoch k that **existed at the epoch start**. Each counts once, however often it is rewritten in the epoch. The record holds the epoch-start state: the size, existence, holes and replaced extents (P5 §4.4; OW §1.1).
  - A block that was a hole at the epoch start is noted in the record and retains no data, even when written again later in the epoch (OW §2.1: "holes are recorded explicitly … and restore as zeros").
  - An object created in the epoch also gets a record (OW §2.1, `_assign_nid`), with no data.
- **Partial-block writes** retain the whole 4 KiB block. That is what BlueStore keeps: the retained unit is the allocation unit (OW §1.2 bound; OW §1.4, the copy share from sub-4 KiB writes is partial AUs).
- **Retained runs.** Each record also counts its runs of contiguous retained blocks: one omap entry per covered range (OW §1.1). These feed the metadata estimate (§1.6).

### 1.2 Deletes and discards

- **Image delete, or a whole-object discard:** the object's currently existing blocks are retained for the window, on both copies, zero-copy (P5 §4.2). Its vault time is the deletion time (RC §9, hook 1: `rv.vt`).
- **Partial discards:** krbd turns them into RADOS zeros or truncates (OW §1.3, o01), so they follow §1.1.
- **The traces contain neither** (`TRACES.md` §2.2, §3), so these rules apply only to injected attacks (S5).

### 1.3 What existed before the trace

The trace does not say which blocks held data before it started. This matters: retention, B1's copy-on-write and B3's history all count only overwrites of existing data. Three modes, **applied identically to every system**:

| Mode | Blocks that exist at trace start | Use |
|---|---|---|
| `warm` (default) | none; days 1–7 of the trace only build the set of existing blocks, and costs are measured on days 8–31 | the main result |
| `lower` | none; costs from day 1 | lower bound |
| `upper` | every block below C_v (a fully allocated image) | upper bound |

Reads don't mark a block as existing: RBD returns zeros for unwritten blocks.

**[S]** Even `warm` undercounts blocks that were written before the trace and not touched in its first week. `upper` bounds that.

### 1.4 Copies, windows and expiry

- **Two copies:** the PG's primary and the retaining replica (acting rank 1) each hold the record, on its own OSD (P5 §4.1 item 2, §4.2). Vault data is never part of a PG, so it is not replicated further (P5 §4.1 item 3).
- **Windows:** records use T1 on the primary and T2 on the retainer (P5 §4.6).
- **Vault time:**
  - a record's vault time is its epoch's end, (k+1)E (RC §3: "A record's vault time is its epoch's end");
  - a delete entry's vault time is the deletion time.
- **Expiry:** vault time + window (RC §7).
- **Effective expiry:** the maximum of the entry's own expiry and that of every older entry of the same object on that OSD (RC §7). With fixed per-pool, per-role windows, an older entry never expires later than a newer one. Without role changes, **effective expiry = own expiry.**
- **Vault time = trace time [S].** The vault clock runs at 0.999 × monotonic time and stops while the OSD is down (RC §7). The 0.1 % rate makes entries stay slightly *longer* in wall time. Downtime is not modeled.
- **Release:** at expiry. Release is bounded at 10 min for ≤ 10,000 due objects per OSD, at about 29 objects/s per OSD (RC §8 rule 7). The model reports the peak due-record rate per OSD, assuming an even spread over n_osd OSDs (default 8, config A), and **flags** any interval where it exceeds 29/s. It does not model the lag.

Vault bytes at time t, physical:

A retained block costs space from its **first touch** in the epoch, t_b: from then on, vanilla would have freed it and ReplicaVault keeps it. Expiry is counted from the epoch's end. So:

```
vault(t) = Σ_{o,k} Σ_{b ∈ R(o,k)} 4096 · ( [ t_b ≤ t < (k+1)E + T1 ] + [ t_b ≤ t < (k+1)E + T2 ] )
           + Σ_deletes  bytes · ( [ t_d ≤ t < t_d + T1 ] + [ t_d ≤ t < t_d + T2 ] )
```

In the implementation, t_b is kept at 1-minute resolution (the per-bucket series of §6) **[S]**.

### 1.5 Epoch alignment

**P0 answered the question CLAUDE-sim poses here.** The evaluation found per-OSD epochs tore RBD images (6/6 W-in runs). Vlad adopted wall-numbered epochs: `rv_epoch_clock = wall`, build `rc-eval` `8fa1b44`, boundaries within the hosts' clock skew, ≤ 0.25 ms (PLAN, amendment 2026-12-07).

- **The model's default is therefore aligned epochs:** one boundary for all objects.
- **An option, `phase_spread = G` seconds,** models the `vault` clock mode. Each object's primary gets a random offset in U(0, G), and an incident is **torn** if any write to the attacked volume falls in [kE, kE + G) before it. The model reports the share of torn incidents. With G = 0 it is 0.

### 1.6 Records and metadata

Per configuration, the model reports:
- records per epoch, in total, and live at t (both copies);
- retained runs.

**Metadata bytes per record, m_rec,** are known only roughly: S6 gives about 9 KB at most (SIM_REPORT §3). The parameter defaults to 0 and is reported separately: bytes are reported as data + R × m_rec. **[S]** RocksDB amplification is not modeled.

### 1.7 Not modeled, by instruction or because out of scope

- **failures and role changes:** the over-retention at a takeover is one object size per promoted OSD per epoch (RC §12);
- **the chain rule**, which only matters after role changes;
- **compression:** compressed data is copied into the record (P5 §4.4), but the cost in bytes is the same uncompressed;
- **stray retention:** it needs rebalancing, which the traces don't have;
- **fragmentation:** a performance cost, not a capacity cost;
- **snapshot trims on ReplicaVault pools:** the B1 baseline runs on vanilla.

---

## 2. ReplicaVault, object workloads (IBM COS)

Two variants. The trace is an S3-level trace, so `rgw` is the default.

### 2.1 `rados`: one key = one RADOS object

- **DELETE of an existing key:** retains its last known size × 2 copies, with vault time = the delete time.
- **PUT over an existing key** is a `writefull` of the same RADOS object, which is an overwrite. It therefore follows the **epoch rule** of §1.1, not a per-PUT rule. Within one epoch, the key's epoch-start content is retained once, rounded to 4 KiB, whatever the number of PUTs. Later PUTs in the same epoch retain nothing more. A PUT that grows the object fills holes past size0, which retain nothing.

  **This differs from CLAUDE-sim S2** ("A PUT over an existing key retains the old object's size × 2"). The epoch rule is what OW §1.1 and P5 §4.4 say the system does. CLAUDE-sim's rule is an upper bound, equal to the epoch rule when no key is PUT twice in one epoch. The model reports both, labelled. **Vlad: which one should the figures use?**
- **Ranged writes:** follow §1.1, if the census finds any (`TRACES.md` §1.4).

### 2.2 `rgw`: S3 objects over RGW

- **Head and tail.** RGW stores the first part of an object in its head RADOS object and the rest in tail objects. Stripe size: `rgw_obj_stripe_size` = 4 MiB (`rgw.yaml.in`). *(inferred: head size = min(size, 4 MiB))*
- **Unversioned DELETE:** removes the head at once, and sends the tails to RGW's garbage collection. GC removes them after `rgw_gc_obj_min_wait` = 2 h (`rgw.yaml.in`; PLAN §3). *(inferred from RGW's behavior in the eval; the exact path in `rgw_rados.cc` to be checked)*
- **ReplicaVault retains:**
  - **the head** at the delete, as a delete entry;
  - **each tail** when GC removes it, 2 h later. In vanilla, the tail occupies the same space until then. So ReplicaVault's extra cost starts at GC time, and ends at GC + T.
- **PUT over an existing key:**
  - the head is overwritten in place, so the epoch rule applies;
  - the old tails go to GC, and are retained from their removal.

### 2.3 Live bytes in object traces

An object that existed before the trace is known only once a request carries its size. Live bytes are therefore the sum of the last known sizes of the keys known to exist. **[S]** This is a lower bound, which makes every system's cost ratio an upper bound.

---

## 3. B1: scheduled in-cluster snapshots

**Schedule.** Snapshots at times jI (RBD snapshot schedule; pool snapshots for librados pools), each kept for H, then trimmed (PLAN §2).

**Copy-on-write cost.**
- The first write to an object after a snapshot clones the object: `PrimaryLogPG::make_writeable` → `_make_clone` → `t->clone(coid, head)` (`PrimaryLogPG.cc:8513–8526, 8528ff`).
- BlueStore's clone shares extents rather than copying them: `BlueStore::_clone` → `_do_clone_range` (`BlueStore.cc:18009–18029, 18093`), with `bluestore_clone_cow` default true.
- So a snapshot pins only the blocks overwritten after it. The data unique to snapshot j is therefore the blocks that existed at jI and were overwritten (first time) in [jI, (j+1)I). **This is the same function R as §1.1, with E = I.**
- Blocks overwritten later belong to a later snapshot's clone, or are shared.

**Replication: × r = 3.**
- The clone is an operation in the PG transaction (`t->clone`, `PrimaryLogPG.cc:8523`). ReplicatedBackend sends that transaction to every replica, which applies it.
- So clone data is replicated like any object data, unlike ReplicaVault's vault (P5 §4.1 item 3).

**Lifetime.**
- Snapshot j's unique data is pinned from its first overwrite in [jI, (j+1)I) until jI + H, plus the trim time, which is not modeled **[S]**.
- **Matching rule:** the oldest restorable state must be equally old.
  - ReplicaVault restores epoch starts down to age T + E at most, because epoch k's record lives until (k+1)E + T.
  - So B1 is matched with **H = T + E**. It is also reported at H = T.

**Metadata:** clones per interval = objects that existed at jI and were written in the interval, × 3. Also reported.

**Epoch-aligned B1** (PLAN §2) is the case I = E with the same phase: the same recovery point as ReplicaVault's overwrite rule.

B1 for objects (pool snapshots): the same rule. A DELETE keeps the whole object in the snapshot clone, × 3, until trimmed.

---

## 4. B3: a separately administered copy, as built in the evaluation

The eval's B3 design (B3V; PLAN §2):
- **Pull, not push.** Node5 pulls everything, with credentials only on node5.
- **RBD:** `rbd-mirror` in snapshot mode keeps only the newest mirror snapshot on the secondary. The non-primary image cannot be snapshotted (V1). So after each completed sync, a tool copies the **changed 4 MiB blocks** of the mirrored image into a separate node5-owned image, and snapshots that (B3V, "The RBD history tool").
- **RGW:** `rclone` into a versioned Object Lock bucket (COMPLIANCE, 7 days).
- **Raw RADOS:** a full `rados export` per checkpoint into that bucket.

### 4.1 Block workloads

**Secondary, baseline:** the mirrored image + the history image = **2 × live × r2**. Variant `b3_ideal`: 1 × live × r2 (a history kept in place, which 19.2.3 does not allow per V1). Both are reported.

**Secondary, history:**
- Per completed checkpoint j, the history image is rewritten for every 4 MiB object that changed since checkpoint j−1. Its snapshot then pins that object's previous content. The history tool writes whole 4 MiB blocks (B3V), so the granularity is the object:
  - history_j = 4 MiB × |objects that existed at checkpoint j−1 and changed by checkpoint j|, kept for H, × r2.
- Variant `b3_ideal`: block granularity, the same R as §1.1 with E = I, × r2.

**Primary-side cost (B3 is not free for the source):**
- The primary keeps its mirror snapshots, up to `rbd_mirroring_max_mirroring_snapshots` = 5 (`rbd.yaml.in`). In steady state, it holds the last synced mirror snapshot and the one being synced *(inferred)*.
- Each pins copy-on-write data, × r = 3, as in §3, for about two intervals.
- The model reports this as B3's extra bytes on the primary cluster.

**Transfer and completion:**
- **Transfer** for sync j = the blocks written in [s_{j−1}, s_j), counted once each, existing or new. s_j = jI is the source time, when the mirror snapshot is taken. **[S]** rbd-mirror's deep copy is assumed to send changed extents, not whole objects *(inferred; `b3_obj_xfer` sends whole objects, as a variant)*.
- **Completion:** syncs form one fleet-wide FIFO queue on the shared link:
  - sync j starts at max(s_j, c_{j−1});
  - it completes at c_j = start + Σ_v bytes_{v,j} ÷ BW.
- The model reports the backlog when it grows. **[S]** Per-image concurrency limits of rbd-mirror and per-volume completion order are not modeled. Every volume of a sync is treated as completing together.
- **Checkpoint completion:** reading the image on node5 to copy changed objects is local to node5, and not modeled in time **[S]**.

**The initial full copy** is assumed done before the trace **[S]**.

### 4.2 Object workloads

- **Baseline:** live × r2 in the locked bucket.
- **History:** every version replaced or deleted since a checkpoint stays for the lock period H (7 days in the eval), × r2.
- **Transfer per sync:** the bytes of keys PUT since the last sync, latest version only.
- **Variant `rados`:** a full export per checkpoint (B3V, "Each checkpoint is a full export"), so the history = live × (H ÷ I) × r2.

### 4.3 B0

No history. Cost r × live. It is the reference for the "extra cost" columns.

---

## 5. Recovery point and loss, per incident

**Incidents.**
- Incident times τ are drawn uniformly over the measured period: 10,000 per volume and configuration, seeded. The attacked volume is drawn uniformly, or weighted by bytes (both reported).
- **The recovery-point age is τ minus the source time of the newest restorable clean state.** That matches the evaluation's definition (PLAN §3).
- Reported as median, 95th percentile and maximum, never at one phase.

| System | Delete or image delete | Overwrite, truncate, zero (e.g. encryption) |
|---|---|---|
| RV | 0 (the entry holds the state just before the delete) | τ − kE, where τ ∈ epoch k. Restore applies the records newest first, down to epoch k's start (OW §1.3), so an attack spanning several epochs still restores to its first epoch's start |
| B1 | τ − jI, newest snapshot with jI ≤ τ | same |
| B3 | τ − s_j, newest sync with completion c_j ≤ τ | same |
| B0 | ∞ (lost) | ∞ |

**Lost legitimate data** (trace-dependent, unlike the recovery-point age):
- For each incident, the unique bytes the volume wrote between the restored point and τ. These acknowledged writes are lost on restore.
- This is the metric that tells the systems apart on real workloads: a quiet hour costs nothing whatever the recovery point.

**Detection.**
- An incident is restorable at detection time τ + d only if the restored state is still held:
  - RV: epoch k's record expires at (k+1)E + T on each copy, so the catch condition is d < (k+1)E + T − τ, and RV restores from either copy;
  - B1 and B3: the snapshot or checkpoint is younger than H at τ + d.
- d is a parameter: 1 h, 4 d, 14 d (S5 uses the cited medians).

**Freeze.** The freeze latency (policy re-read every 30 s, RC §7) is a few minutes at most. It is not modeled in time **[S]**, and the catch condition uses d as the freeze time.

---

## 6. Outputs per configuration

Per volume and summed over the fleet:
- **history bytes**, per system;
- **total physical bytes:** live × r, plus history, plus B3's baseline on the secondary;
- time series and **peak over the month**;
- **cost ratio** = total physical ÷ live;
- **records:** per epoch, in total, and live (RV);
- **clones** (B1);
- **bytes transferred per day** (B3), and its backlog;
- **recovery-point age** and **lost legitimate bytes**: median, p95, max;
- **the share of the fleet's history bytes from the top 1 %, 10 % of volumes**, so the dominant volumes are named.

Implementation (for S3, stated so the model is checkable):
1. One streaming pass splits each trace into per-volume binary files of writes (timestamp, offset, length), on `/data/fast`.
2. Then, per volume and in parallel (40 threads), one C++ pass computes, for every period P in the union of epochs and intervals, per bucket: R (existing blocks first-written), unique blocks written, objects touched, objects created, and retained runs.
3. Windows, copies and queues are applied afterwards in numpy, on these per-bucket series. Every system's bytes come from the same per-bucket counts, which is what makes the comparison exact.

---

## 7. Simplifications, all in one place

1. **Pre-trace contents unknown:** `warm`, `lower` and `upper` modes, applied equally to all systems (§1.3).
2. **Vault time = trace time:** no OSD downtime; the 0.999 rate is ignored (§1.4).
3. **Release exactly at expiry:** the throughput is flagged, not modeled (§1.4).
4. **Aligned epochs** (the adopted design), with an optional phase spread (§1.5).
5. **Record metadata m_rec** known only roughly, about 9 KB at most (SIM_REPORT §3). RocksDB amplification not modeled (§1.6).
6. **Not modeled:** failures, role changes, the chain rule, compression, strays, fragmentation (§1.7).
7. **RGW head and tail rules and GC timing** inferred, to check in the code (§2.2).
8. **Object traces' live bytes** are a lower bound (§2.3).
9. **B1:** trim time not modeled; H matched as T + E (§3).
10. **B3:** fleet-wide FIFO sync queue; no rbd-mirror concurrency limits; extent-granular transfer assumed; the initial full copy is not modeled; local checkpoint time not modeled (§4.1).
11. **Freeze latency** not modeled (§5).
12. **Placement is hashed, not CRUSH** (§7a): it gives per-OSD peaks with the right copy counts, but not CRUSH's exact imbalance.

---

## 7a. Placement, for per-OSD peaks (decision 5)

- **Cluster:** config A of the evaluation: 8 OSDs on 4 hosts, 2 per host.
- **Pool:** 128 PGs, size 3, failure domain host.
- **Object → PG:** a seeded 64-bit hash of (volume, object index), or of the key for object traces, mod 128.
- **PG → acting set:** a fixed, seeded draw of 3 OSDs on 3 distinct hosts, ordered. Rank 0 is the primary and rank 1 the retainer.
- **Per system:**
  - live data on all 3;
  - ReplicaVault's copies on rank 0 (window T1) and rank 1 (T2);
  - B1's clone data on all 3.
- **The second cluster:** 4 OSDs, one host, size r2, failure domain OSD (the eval's node5).
- **Output:** the busiest OSD's peak bytes over the month, per system, alongside the fleet totals.

**[S]** This is hashing, not CRUSH: PG counts per OSD are balanced only statistically. The draw is fixed per seed and reported.

## 8. Expected directions, stated before running

Each is fixed now, so results cannot move it. "By construction" marks a direction the model makes true. Those are checks of the implementation, not findings.

1. **By construction:** at I = E, the same phase and H = T + E, B1's history bytes are exactly 3/2 × ReplicaVault's (symmetric windows). Both pin the same blocks, from the first overwrite after the boundary until boundary + E + T, at 3 copies against 2. With H = T, B1 is below that ratio by up to one interval's bytes.
2. **Asymmetric windows:** at T2 = T1/4 and T ≫ E, ReplicaVault's history bytes are about (1 + 1/4) ÷ 2 = 62.5 % of the symmetric case.
3. **B3 always pays a full second copy:**
   - its cost ratio is ≥ r + 2·r2 = 7 as built, and ≥ 5 for `b3_ideal`, at every interval;
   - ReplicaVault's ratio is 3 + 2 × vault ÷ live.
   - **Prediction:** fleet-wide, ReplicaVault costs less than B3 (as built and ideal) at every point of the sweep with T ≤ 7 d. That needs vault ≤ live. For ReplicaVault to lose, more than half the live data would have to be overwritten in a week, on both copies. Individual heavy-overwrite volumes may cross at T = 14 d and E ≤ 5 min. Those are named.
4. **Recovery point:**
   - ReplicaVault's delete recovery point is 0. Its overwrite recovery point is uniform on [0, E): median E/2, max E.
   - B1's is uniform on [0, I).
   - B3's is at least B1's at the same I, plus the transfer lag; its p95 exceeds 0.95 I whenever the backlog is non-zero.
   - At E = I, ReplicaVault and B1 have identical overwrite recovery points, and ReplicaVault strictly better delete recovery points.
5. **Epoch length:**
   - Retained bytes per day are non-increasing in E for nested epochs (E' a multiple of E). Overwrites of the same block merge.
   - Records per day fall roughly as 1/E for objects written in most epochs, and saturate at objects touched per day for E ≥ 1 d.
   - The vault size is retained bytes per day × (T + about E/2), so for T = 1 h and E ≥ 6 h the lifetime term dominates and the vault *grows* with E.
6. **Lost legitimate bytes** grow with E for ReplicaVault, and with I + lag for B3. At equal E = I, B3 loses at least as much as ReplicaVault, for overwrites.
7. **Skew:** fleet-wide history bytes are dominated by a small share of volumes (expected: top 10 % ≥ 50 %). This is an expectation from published analyses of these traces, to be checked, not a claim.
8. **B3 primary-side cost:** about two intervals of copy-on-write × 3. It is smaller than B1's at H ≫ I, but not zero, so "B3 costs nothing on the primary" is not claimed.
9. **Object traces** (if they have destruction): the `rgw` variant costs ReplicaVault less than `rados` for keys PUT repeatedly within an epoch. B3's `rados` variant (full exports) costs far more than `rgw` for any H ÷ I > 1.

---

## 9. Decisions (Vlad, 2026-12-10: all as recommended)

1. **PUT over an existing key:** the epoch rule (§2.1) in the figures; CLAUDE-sim's per-PUT rule as a sensitivity row, labelled as an upper bound.
2. **B1 matching:** H = T + E (equal oldest restorable state) is the main comparison; H = T is also reported.
3. **B3:** as built (two images on the secondary, 4 MiB-granular history) is the main comparison; `b3_ideal` is shown as the stronger variant, labelled as not possible on 19.2.3 (V1).
4. **Pre-trace contents:** `warm` is the default (days 1–7 build the set of existing blocks; costs from day 8); `lower` and `upper` are the bracket.
5. **Per-OSD peaks:** hashed placement is added (§7a).

For the object traces and S4 (recorded here because they shape the model's inputs):

6. **IBM study set:** 058, 052, 094, 002 (`TRACES.md` §1.5a), with 052 in place of 066 (≥ 1,000 destruction events). The optional additions 045, 083 and 075 are included as well.
7. **Deletes of unsized keys:** known bytes are the main number (a lower bound). A second number imputes each unsized key's size by drawing from the same trace's PUT and COPY size distribution, with a fixed seed, labelled as imputed.
8. **S4:** both (a) the predicted time to first miss, from each deleted key's own inter-GET gaps (keys with ≥ 2 GETs before the delete), and (b) the age at deletion (since the last access, and since the PUT). Both are labelled as what they are, and the report says plainly that a real miss is not observable in a log of successful requests only.

---

## 10. S5: dynamic windows (added 2026-12-11, after the S2 approval; for Vlad to review)

The rule is the one in CLAUDE-sim S5, proposal v5 §4.6 and RC_REPORT §9. These are the choices the instructions leave open. Each is marked **[S5]**.

**10.1 Signal.**
- **The implementable signal is chosen: what the OSD's counters can see.** RC §9 hook 3 keeps durable per-pool counters per vault hour. The signal at minute t is S(t) = (bytes retained by ReplicaVault in (t − H_d, t]) ÷ (the pool's live bytes at t).
- **What counts as "retained" (blocks):** the epoch-start bytes of §1.1 at E = 60 min, i.e. the `ret` series. Overwrites of a block already retained in the same epoch are merged, as the vault does.
- **S can exceed 100 %:** blocks are counted once per epoch, not once per horizon. **[S5]**
- **Not modeled:** a "distinct blocks destroyed in the horizon" signal. It would need per-block state that the OSD does not keep.

**10.2 Windows.**
- **Levels:** k(t) = the number of thresholds ≤ S(u), maximised over u ≤ t (never shortens).
- **Window:** W(t) = min(base · 2^k(t), cap). The same W applies to both copies (symmetric windows). **[S5]**
- **Expiry follows the hook RC §9.1 provides:** expiry is recomputed from the policy at every pass, so an extension also lengthens entries already in the vault. A record of the epoch ending at e expires at x(e) = min{u ≥ e : u ≥ e + W(u)}. An entry that expired before an extension does not return.
- **The signal is accumulated from the measured start:** day 8 in `warm`. **[S5]**

**10.3 Pools.**
- Volumes are assigned to pools of N ∈ {1, 10, 50} by a seeded random permutation. The last pool may be smaller.

**10.4 Attacks.** Injected into the attacked pool's signal and vault, on one volume v (uniform among the pool's volumes with live data), at τ uniform in [start, M − 14 d]:
- **full encryption:** live_v(τ) bytes destroyed at τ;
- **intermittent encryption:** 10 % of each 1 MiB, so 0.1 × live_v(τ) at τ;
- **slow drip:** X % of live_v(τ) per day, spread evenly over [τ, τ + d), for X ∈ {0.5, 2, 10}.

The attack's bytes are retained at the epoch rule's resolution: the bytes destroyed in minute s belong to the epoch ending at e(s). **[S5]** Overlap with normal retention in the same epoch is ignored. This overstates the signal by at most one epoch of that volume's normal retained bytes.

**10.5 Detection and metrics.**
- **Detection delay d ∈ {4 d, 14 d}:**
  - 4 d is the median ransomware dwell time in Sophos's IR cases (Sophos, *2025 Active Adversary Report*);
  - 14 d is the global median dwell time for 2025 (Mandiant, *M-Trends 2026*).
- **Catch rate:** the attack's bytes still held at τ + d, divided by the attack's bytes destroyed by then.
- **False extensions:** level increases in pools with no attack, per pool per 30 days, and the share of pools ever extended.
- **Capacity:** the fleet vault, both copies, averaged over [start + 14 d, M) (Alibaba: days 22–31). The same period is used for every configuration.

**10.6 Configurations.**
- base ∈ {1 h, 1 d}; H_d ∈ {7 d, 30 d}. The 30-day horizon is clipped to the trace: it is never full.
- Thresholds, four sets:
  - {5, 20, 50} %;
  - {5, 20, 50, 100} %;
  - {20, 50, 100, 200} %;
  - {100, 200, 400, 800} %.
- cap = min(base · 2^(number of thresholds), 14 d).
- **Compared with fixed windows of 1 h, 1 d, 8 d and 14 d.** The fixed window at the cap is the upper bound.

**10.7 Traces.**
- **Alibaba** is the main trace: 31 days, the only one long enough for d = 14 d.
- **Tencent** (9 days) and the IBM traces (7 days) cannot hold a 14-day detection delay. IBM's mass delete is reported at d = 4 d only, if at all.

**10.8 Two further rules (Vlad, 2026-12-11), on the same figures as the threshold rule.**
- **Approval:** Vlad approved §10.1–10.7 as written on 2026-12-11. IBM stays in S4.
- **The three rules:**
  - **(a) Threshold rule:** §10.1–10.2.
  - **(b) Relative to the pool's own history.**
    - Hourly destroyed bytes (all kinds) D_h. Recent destruction R_w(h) = the sum of D over the last w hours.
    - Baseline B(h) = the median of R_w over the hours [h − L, h − w], sampled hourly, with a floor of 0.1 % of the pool's live bytes. The floor stops an idle pool from triggering on any write.
    - **The rule:** at the end of hour h, if R_w(h) ≥ k · max(B(h), floor), the windows jump to the cap (14 d) and never shorten.
    - History counts from the trace start, as the counters run continuously. A trigger needs h ≥ L.
    - **Sweep:** k ∈ {3, 10, 30}, w ∈ {1 h, 6 h}, L ∈ {3 d, 7 d}, base ∈ {1 h, 1 d}. **[S5]** The jump goes straight to the cap, not by doubling, so a base of 1 h can catch at d ≥ 4 d.
  - **(b′) By kind.**
    - The deletion signal (deletes, retired PGs, strays: the counters' delete kinds, RC §9.3) is separate from the overwrite signal.
    - **Delete part:** windows jump to the cap when the deleted bytes over H_d = 7 d reach θ of live, θ ∈ {1, 5, 20} %.
    - **Overwrite part:** either off, or rule (b) with k = 10, w = 6 h, L = 7 d.
    - base ∈ {1 h, 1 d}.
- **A sixth attack, image deletion:** the whole volume is deleted at τ (`rbd rm`, kind delete). It enters every rule's all-kinds signal, and (b′)'s delete signal.
- **The Alibaba trace has no deletes and no discards** (`TRACES.md` §2.2). On it, the delete signal is zero without an attack, so (b′)'s delete part has **zero false extensions by construction**. Its real false-extension rate depends on how often a pool deletes legitimately, which this trace cannot show. The report says so; IBM's per-day delete fractions are given as context only.

---

## 11. RGW object lifecycle, checked against the source (2026-12-11)

This replaces the *inferred* markers of §2.2. Source: the Ceph v19.2.3 tag (`c92aebb`), read in a shallow clone outside the repository. Paths are under `src/`.

**What an unversioned PUT over an existing key does:**

1. **New tail objects, new names.** A new atomic upload gets a fresh random tail prefix, `"." + 32 random characters + "_"` (`rgw/driver/rados/rgw_obj_manifest.cc:239–247`, `create_begin`). The old version's tails are therefore never overwritten in place. Tails are striped at `rgw_obj_stripe_size` = 4 MiB (`rgw_putobj_processor.cc:313–319`; `common/options/rgw.yaml.in`).
2. **The head is overwritten in place.** It is the same RADOS object, the bucket marker plus the key. The new first chunk is written with `write_full` (`rgw_rados.cc:3194–3197`, `Object::Write::_do_write_meta`).
   - **Refined 2026-12-21:** the same atomic op first removes the old head and creates it again (`prepare_atomic_modification`, `rgw_rados.cc:6494–6496`; `cls_rgw.cc`, `rgw_obj_remove`). ReplicaVault classes a remove followed by data in one transaction as an overwrite, not a delete (`replicavault::deleted_heads`, `ceph-patch/rc/0001`). **Retained bytes are as modelled:** the head's epoch-start content, once per epoch. **Records are not:** each new head is a new onode with its own record, so n PUTs in an epoch leave 1 record with data and n empty ones, where the model counts 1. No result uses RGW record counts.
   - The head holds up to `rgw_max_chunk_size` = 4 MiB of data, when the placement keeps data inline (`rgw_putobj_processor.cc:300–310`). Otherwise it holds none.
   - For ReplicaVault this is an overwrite: an epoch-start record (OW §1.1), merged per epoch as §2.2 assumes.
3. **The old tails go to garbage collection.** After the new head is written, `complete_atomic_modification` collects every object of the old manifest except the head (`update_gc_chain`) and sends the chain to GC synchronously (`rgw_rados.cc:5378–5404`, called at `:3310`).
   - If GC is not initialised, or enqueueing fails, the objects are removed inline at once instead (`:5391–5399`, `delete_objs_inline`).
4. **When GC removes them.** An entry becomes eligible after `rgw_gc_obj_min_wait` = 2 h (`rgw_gc.cc:126`, `:137`). The GC processor runs every `rgw_gc_processor_period` = 1 h (`rgw_gc.cc:797`; defaults in `rgw.yaml.in`). Removal is therefore 2 to about 3 h after the PUT. §2.2 used 2 h.
5. **How GC removes them.** Through `cls_refcount_put`. It removes the object (`cls_cxx_remove`) only when its reference list becomes empty (`rgw_gc.cc:684`; `cls/refcount/cls_refcount.cc:88–138`). `cls_cxx_remove` issues `CEPH_OSD_OP_DELETE` through `do_osd_ops` (`osd/objclass.cc:142–148`).

**An unversioned DELETE:**
- removes the head at once, through the `cls_rgw_remove_obj` method in the same op (`rgw_rados.cc:5718–5722`, `:5931`);
- sends the tails to GC (`:5958`), as above.

**ReplicaVault sees both kinds of removal.** It finds deletes in the ObjectStore transaction: `OP_REMOVE` of a head object, whatever client op caused it (`replicavault::deleted_heads`, `ceph-patch/rc/0001`; primary side, `ceph-patch/rc/0005`). A remove issued from a class method is therefore vaulted like a client delete.

**Consequences for the model:**
- **§2.2 holds.** Heads (≤ 4 MiB) follow the epoch rule. Every replaced version's tails are retained once each, from their GC removal until removal + T. This is the mechanism behind direction 9's failure on IBM 058 and 083.
- **Two places where §2.2 is approximate. Both are now labelled; neither is changed in the results:**
  - **Multipart objects:** all their data lives in part objects named by the upload id (`rgw_putobj_processor.cc:486`). The head holds none, so for them every byte is per-PUT tail. The model's head = min(size, 4 MiB) slightly understates their cost. The traces don't say which PUTs were multipart.
  - **Shared tails:** a server-side COPY in the same placement shares tails by reference count. Deleting one of two copies removes nothing until the last reference goes (`cls_refcount.cc`). The model treats a COPY as new data, so it overstates retention for deletes of copied keys. IBM has 26.8 M COPYs (`TRACES.md` §1.4b).
- **The GC delay:** with 2–3 h instead of 2 h, retention starts later but lasts the same T. Vault occupancy is unchanged, only shifted by up to 1 h.

## 12. Young-object rule: a v2 candidate (2026-12-13; not used by the main results)

- **The rule (Vlad):** a delete, or an RGW tail removal, of an object created within the current epoch is not retained. It is consistent with the overwrite rule (§1.1: only epoch-start state is kept).
- **Model:**
  - **Created** = the key's current life began (first PUT/COPY after not existing) at or after the epoch's start. Keys that existed before the trace are never young.
  - **RGW heads:** the head object lives as long as the key, so they follow the same test.
  - **RGW tails:** they belong to one version, written at its PUT. They are judged two ways:
    - at the destroying request, which needs RGW's knowledge;
    - at GC removal, request + 2 h, which is what the OSD sees.
  - **Recovery point of a young delete:** the time since its epoch's start, at 1-minute resolution.
- **Block traces:** no deletes, so there is no change. The image-deletion attack's lost share is bounded by the bytes first written since the epoch start.
- **Results:** `SIM_REPORT.md` Appendix A.

## 13. S5b: rule (b) as the dynamic build runs it (Vlad, 2026-12-22)

§10.8's rule (b) was simulated once per whole volume, with 60-min epochs. The build (`3992907`, `origin/dyn`) judges **on each OSD, on that OSD's share, with 10-min epochs**. This section says how S5b models it. Code references are to `ceph-patch/dyn/0003`–`0004`. Choices the instructions leave open are marked **[S5b]**.

**13.1 Parameters.** E = 10 min, k = 30, w = 1 h, L = 3 d (72 buckets), floor 0.1 %, base window 1 h, incident window 14 d (both copies), eligibility after one full L.

**13.2 Placement.** §7a's hashing. All volumes are images of one pool.
- **8 OSDs:** 4 hosts, 128 PGs, the same draw as the main results.
- **100 OSDs:** 50 hosts, 4,096 PGs.
- **whole:** one holder that sees the entire volume. It is the 60-min rule's view, and separates the effect of the epoch from that of the shares.
- Seed 1. Seed 2 is a check on the draw.

**13.3 The rule on one OSD,** for volume v and holder o:
- **Signal S(h):** bytes retained in hour h from v's objects whose primary or retainer is o. In `warm` the blocks existed at the epoch start (`ret`); in `upper` every block did (`uniq`).
- **Live bytes:** v's live bytes in the same objects, taken at a census every L/7 from the trace start. The rule uses the lowest census of the last L that found data. In `upper`, live = capacity.
- **Eligible:** from L after the OSD first knew v, i.e. its first counted destruction or the first census that found data, whichever came first.
- **Trigger:** S(h) > 0 and S(h) ≥ 30 × max(median of the 72 buckets before h, 0.1 % × live).
- Judged at the end of the hour. The build judges as the hour fills, which gives the same triggers sooner.
- As in S5, only triggers from day 8 on count, in both modes. History runs from the trace start.
- **10-min epochs start at Unix multiples of 600 s,** as the build numbers them. 60-min epochs keep blksim's phase, so that they can be compared with S5.

**13.4 Extension.** From the trigger on, every entry of v on o that is still held gets 14 d. An entry is still held if its epoch end + 1 h ≥ the trigger. A trigger is never reset.

**13.5 Single-image attacks.** S5's six: full, intermittent 10 %, image deletion, drip 0.5, 2 and 10 %/day.
- Volume uniform among those with live data at τ; τ uniform in [day 8, M − 14 d). The same draws are used in every configuration. 5,000 per sudden attack, 1,000 per drip.
- Sudden attacks happen within one minute.
- **Drips destroy whole objects, one after another,** in object order **[S5b]**. S5 spread the bytes evenly, which hides that one 4 MiB object can be a large part of a small share.
- **An object is saved** if its destroyed bytes are extended on at least one holder and still there at detection.
- **Caught:** every attacked object is saved. **Partial:** some are; reported with the share of objects saved. **Missed:** none.
- Catches that need no detection, because the image was already extended before the attack, are counted and also reported apart.

**13.6 False extensions,** without any attack, from day 8 to the end:
- **per image:** the share of images extended on any holder, and on enough holders to cover every object;
- **per OSD:** the share of its images it extends, and triggers per OSD per 30 days.

**13.7 Vault cost.** Both copies, all OSDs, averaged over days 22–31 (as S5), against a fixed 14-day window with the same epoch.

**13.8 Attack on all images at once.** Every image with live data is attacked in parallel from τ, for D = one evaluation (all at once), 6 h or 24 h. Objects of an image go one after another at an even rate.
- Kinds: full encryption (deletion gives the same signal) and intermittent 10 %.
- Ten values of τ, evenly spaced over [day 8, M − 14 d). The false triggers since day 8 are already in place.
- Judged every minute. Medians are recomputed every hour, with the attack's own bytes in them.
- **Without a cap,** and **with a cap per OSD,** as built:
  - before firing, a pool at its cap grants a new trigger nothing. Below it, everything that fires in the same evaluation is granted its whole backlog. Then the cap is checked again, and at the cap all open grants close;
  - granted bytes are counted from the hourly buckets that overlap a grant, **from L before the trigger**, whether or not their entries were already released (`Triggers::granted_bytes`; the design calls this "always at least" what is held);
  - a closed grant reopens below 90 %, which cannot happen within 14 d.
- **Caps:** 200 GB (the design's example), and 10, 50 and 100 % of the live bytes in the OSD's primary and retainer PGs at τ **[S5b]**.
- **Also:** single-image full encryption under each cap, with the false triggers before it in place.

**13.9 A minimum trigger size (S5c, 2026-12-23).** S5b's false triggers on 100 OSDs are mostly bursts of a few MiB on small shares. S5c adds one condition to 13.3 and changes nothing else. S(h) must also reach:
- **plain:** F bytes. A share smaller than F can then never trigger;
- **half:** the smaller of F and half of the share's live bytes, by the same census figure as the floor. A small share triggers only if half of it goes within the hour.

F is 16, 64 or 256 MiB per hour and share. The single-image runs use seed 1 and S5b's draws. The attack on all images at once uses the half variant at 64 MiB.

**13.10 The cap as changed (`dyn/0006`).** A trigger now counts only what the last reclaimer scan still found, in whole buckets. With a 1 h window and 10-min epochs, judged at the end of an hour, the oldest entry left is about 70 min old, so **3 buckets** count. S5b's "2 h" variant counted 2. S5c uses 3.
