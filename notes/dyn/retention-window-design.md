
# ReplicaVault: Retention Window Design

Nov 11, 2026 · @Vlad

## Summary

Each pool gets a retention preset from the root-owned policy file, in **fixed** or **dynamic** mode. Dynamic mode only lengthens windows. An entry’s effective window is the maximum over three independent layers:

```latex
W_{\text{eff}} = \max\left(W_{\text{floor}},\; W_{\text{access}},\; W_{\text{incident}}\right)
```

| Layer | What sets it | Status |
| --- | --- | --- |
| 1. Guaranteed retention | Root-controlled preset, durable commit, vault clock | ReplicaVault’s core guarantee; works with layers 2 and 3 off |
| 2. Access-aware extension | Rarely read objects get longer windows | Optional; built only if the simulator shows it beats the best fixed window at equal retained byte-hours |
| 3. Destruction-aware extension | Anomalous deletion or overwrite patterns, post-delete misses, freeze | The dynamic signal Revision 5 plans to implement |

The attacker controls access patterns, so layer 2 can only add time above the floor; the most an attacker can do through it is push data down to the floor.

**Revised December 2026 to match proposal Revision 5:** overwrites, truncates, zeros and snapshot trims are in version 1; entries store when they were retained, never when they expire; capacity fails closed; and role-dependent window changes after a failure are not in version 1.

Dynamic mode never weakens the floor guarantee, but it raises vault usage, and under fail-closed that can reduce availability (see Safety properties).

## Goals and constraints

The goal is better coverage for cold data than a short fixed window, at less capacity than a long fixed window. Three constraints from the threat model shape everything below.

1. **The attacker controls client operations.** With a stolen keyring they can read, write and delete anything through librados. Any signal derived from client ops can be manipulated.
2. **The attacker controls Ceph configuration.** Anything set through `ceph config`, `ceph tell`, pool settings or the monitors can be changed before the attack. Policy must live outside Ceph.
3. **The attacker cannot touch the hosts.** The OSD binary, the host OS and the root-owned policy file are trusted. So are records the OSD keeps where no Ceph command can reach them.

Two rules follow:

- **Lengthen-only.** No input under the attacker's control may shorten a window below the pool's floor.
- **Missing information means a longer window.** Lost, partial or unavailable access history always errs toward the ceiling. That costs capacity, never recoverability.

A third rule comes from Revision 5’s fail-closed capacity handling:

- **Fullness never shortens a window.** Vault bytes count toward OSD fullness; a FULL pool refuses growing writes but keeps reads and deletes, and only root frees space, by shortening a window or unfreezing. So every extension a dynamic layer grants is paid for in availability, not by evicting other entries.

## Policy model

Every pool is bound by **pool ID** to one preset in the root-owned policy file on each OSD host. Pool names are not used: an attacker can rename a pool or create a new one with a protected pool's name.

**Fixed mode** is a tuple of windows, one per replica, in descending order. For example, `7d, 1d, 0` means the first retaining OSD keeps deleted data 7 days, the second keeps it 1 day, and the third deletes normally.

**Dynamic mode** keeps the same tuple but treats the first window as a floor and extends it per object:

| Parameter | Meaning | Example |
| --- | --- | --- |
| `floor` | First window when the object is hot; never shortened below this | 6h |
| `ceiling` | First window when the object is cold or has no history | 14d |
| `second` | Retainer's window, fixed; at most floor | 6h |
| `epsilon` | Accepted probability that a deletion goes unnoticed within the window | 0.05 |
| `half_life` | Decay of access history | 7d |
| `lag` | Access younger than this never counts | 24h |
| `min_age` | Objects younger than this get the floor | 15m |

```
pool 7:  mode fixed    windows 7d,1d,0
pool 9:  mode dynamic  floor 6h  ceiling 14d  second 6h
         epsilon 0.05  half_life 7d  lag 24h  min_age 15m
```

All values are illustrative; the trace-simulator study sets the defaults.

**Validation rules** the OSD and the reclaimer both enforce when loading the file:

- the first window, or `floor`, is at least the host-wide minimum;
- `ceiling` ≥ `floor`, and each later window ≤ the one before it;
- in dynamic mode, `second` ≤ `floor`, so the retainer's copy never outlives the primary's even when an object stays at the floor;
- `min_age` is minutes, well below `lag` (see Dynamic window rule);
- a pool with no entry gets the host default preset, never zero.

In dynamic mode the retainer keeps the fixed `second` window, so an extended entry has one copy after `second` expires. Two windows should be reported separately: the **retention window** (how long any copy exists) and the **single-failure tolerance window** (how long two copies exist, which is `second`). Giving both entries the extended window would need the primary to send it to the retainer in the replicated transaction, a replication-protocol change; that is future work unless the experiments show a large benefit.

**What an entry stores.** As in Revision 5 §4.5, an entry stores when it was retained, never when it expires. For layer 2, the primary also stores the access estimate T (or its heat class) on the entry at the moment of destruction, as a rule input. The reclaimer computes the effective window at release time from the current policy (floor, ceiling, ε) and every rule input. So a root change to the policy, including a shortening, which Revision 5 allows and logs, applies to existing entries too.

A Ceph administrator may choose which preset a new pool *requests*, but only among presets at least as long as the host policy allows. Settings in `ceph config` are ignored.

## Which OSD gets which window

The primary gets the first window, which layer 2 may extend, and the retainer gets the fixed second window. Both entries are durable when the client is acknowledged (Revision 5’s durability contract); after `second` expires, only the primary's copy remains.

It also puts the dynamic window where the access history is. In a replicated pool, clients send every read and write to the primary, so the primary is the only OSD that sees every access by default.

| Entry kind | Layer 1 (fixed) | Layer 2 (access) | Layer 3 (incident) |
| --- | --- | --- | --- |
| Object delete, primary | T1 (`floor`) | clamp(floor, c × T, ceiling); ceiling if the object has no history | Deletion-driven extension; post-delete miss |
| Object delete, retainer | T2 (`second`) | None | Deletion-driven extension |
| Overwrite, truncate or zero record, primary | T1 | Same rule, from the object’s heat when the epoch’s record is created | Deletion-driven extension, counted on pre-existing bytes destroyed; no post-delete miss |
| Overwrite, truncate or zero record, retainer | T2 | None | Deletion-driven extension |
| Snapshot-trim retention | As Revision 5 | Not applied in version 1 | Deletion-driven extension |
| Retired collection (pool deletion), every holder | T1 | None | The pool’s destroyed fraction reaches 100%, so the deletion trigger fires |
| Recovery delete, every holder | T1 | None: the holder has no history | Deletion-driven extension |
| Stray removal | As Revision 5 §4.3 | None | Deletion-driven extension |

Layer 2 covers only entries created by a primary that tracks the object’s reads. “No history means the ceiling” applies there, where history is expected; entry kinds layer 2 doesn’t cover rely on layers 1 and 3.

**Overwrite records depend on each other.** An entry’s effective expiry is the later of its own and that of every older entry of the same object on that OSD (Revision 5 §4.5). So an extension on an old record keeps every newer record of that object too, and actual retention can exceed the window assigned to each record.

**No failover extension in version 1.** An earlier draft had the retainer extend its entry after a primary change. Revision 5 dropped role-dependent window changes (the v4 promotion), and fixing over-retention after a takeover needs a role handover in replication messages, planned for v2. So if the primary’s disk is lost after `second` expires, the extended window provides no recovery; the paper reports that single-copy tail, as Revision 5 already does.

**Durability trade-off.** After the second window expires, only the primary's copy remains, so each entry then has single-copy durability. Pools where that matters should use a symmetric preset, with the second window equal to the first; in dynamic mode that needs the protocol change described under Policy model.

## Dynamic window rule

The window should last until someone is likely to notice the deletion, and for most data that is the next attempted access: the time-to-first-miss. Hot data is missed within minutes; a backup read once a month may go unnoticed for weeks.

If accesses arrive at rate 1/T, the chance that a deletion goes unnoticed for a window w is e^(−w/T). Requiring it to be noticed with probability at least 1 − ε gives:

```latex
w = \mathrm{clamp}\left(\text{floor},\; c \cdot T,\; \text{ceiling}\right), \qquad c = \ln\frac{1}{\varepsilon}
```

For ε = 0.05, c ≈ 3. The single knob ε replaces hand-picked tiers.

**Estimating T.** The tracker keeps `heat`, a count of active hours decayed with half-life h, counting only hours older than the lag. The span it covers is about 1.44 × h for an old object, less for a young one:

```latex
T \approx \frac{\min(\text{age} - \text{lag},\; 1.44\,h)}{\text{heat}}
```

No record, zero heat, or age below the lag (with age above `min_age`) gives the ceiling. An unknown age is treated as old.

**Short-lived objects.** Objects younger than `min_age` get the floor. Without this, write-once scratch data (temp files, multipart parts) would never be read, look cold and take the ceiling, wasting most of the capacity savings.

- `min_age` must stay at minutes. Last night's backup, written 10 hours ago, must not count as young.
- The attacker cannot make old data young by overwriting it: an overwrite keeps the object’s creation time, and the overwritten bytes are retained as an overwrite record with the object’s existing heat.
- Copying an object to a new name and deleting the original doesn't help: the original is old and keeps the long window.

**Worked examples** (floor 6h, ceiling 14d, ε = 0.05, half-life 7d, lag 24h):

| Object | Heat | T | Window |
| --- | --- | --- | --- |
| Read in nearly every hour for weeks | ≈ 240 | ≈ 1h | 6h (floor) |
| Read about once a day | ≈ 10 | ≈ 1 day | ≈ 3 days |
| Read about once a week | ≈ 1.4 | ≈ 7 days | 14d (ceiling) |
| Never read since it was tracked | 0 | ∞ | 14d (ceiling) |
| Backup written 10 hours ago, not read | none counted yet | unknown | 14d (ceiling) |
| Scratch object written 5 minutes ago | n/a | n/a | 6h (floor, `min_age`) |

**ε is a target, not a guarantee.** Once the ceiling clamps, coverage falls below 1 − ε. The weekly object above gets 1 − e^−14/7 ≈ 86.5% coverage at a 14-day ceiling, even under the exponential model. The evaluation reports, per heat class, predicted against observed coverage and the share of objects clamped at the ceiling.

**Heat does not capture the access pattern.** An object read once a day and one read seven times every Monday can have the same heat, but a deletion on Tuesday waits very differently for its next read. So the exponential rule is a cheap first estimate. The alternative to test is an empirical one: per heat class, the 95th percentile of time to the next read, fitted on an earlier part of a trace and tested on a later part.

**Next access is a proxy, not detection.** The rule predicts when the object will next be read. That is not when someone notices the damage, and not when the vault is frozen or restored. For RBD, a read of a deleted chunk may surface as zeros or corruption inside a guest, not as an error anyone sees; after an overwrite, reads succeed and return the attacker’s data. So the simulator’s metric is called **access-time coverage**, and detection and freeze are reported separately (Evaluation).

**Heat saturates.** Counting active hours caps the measured rate at one access per hour, so T can’t fall below about an hour. The floor covers that range anyway. If an hour is active with probability p, the underlying rate is λ = −ln(1 − p) per hour; using that instead of the raw count is a small correction, tested in the simulator.

**Reads only, or reads and writes.** The outcome predicted is the next read, and attacker writes could heat objects. The simulator compares read-only heat with read-and-write heat; read-only is the default until it shows otherwise.

## Access tracker

Each OSD keeps a private table of active hours per object, stored as one hidden object per PG in the vault namespace of the meta collection. It is never replicated, never part of a PG, and unreachable through librados or `ceph tell`.

### Where accesses arrive

- **Writes and deletes** go from the client to the primary, which forwards the transaction to every replica and acknowledges after all commit. Replicas see writes only as forwarded transactions.
- **Reads** go to the primary only, unless the client opts in to balanced or localized reads (librados op flags; RBD `rbd_read_from_replica_policy`). A replica with unstable writes to the object rejects the read, and the client retries at the primary.

So by default the primary sees every access. With replica reads on, it undercounts, windows come out longer, and the cost is capacity only.

### Storage options considered

| Option | Rejected because |
| --- | --- |
| Xattr or omap key on the object | Attacker can set or remove it through librados; every read becomes a replicated write; primary-only updates make deep-scrub report inconsistencies |
| New field in `object_info_t` or the onode | Every read becomes a write; changes the on-disk encoding |
| Ceph HitSets | Configured through pool settings, which the attacker can turn off; stored as PG objects |
| Per-PG Bloom or count-min sketch | False positives and overestimates make cold objects look hot; use only if the table proves too large |
| **OSD-local table (chosen)** | — |

An in-memory-only version of the chosen table is the first prototype: identical logic, with history lost on restart.

### The record

```
key:   object name + generation (the object's creation version from object_info_t)
value: created_sec   u32   // vault-clock seconds when this OSD saw the object created; 0 = unknown
       heat          u16   // decayed count of active hours, fixed-point
       last_hour     u32   // when heat was last updated
```

About 10 bytes plus the key; creation time is kept in seconds, since hours are too coarse for a minutes-scale min\_age. Hours come from the per-OSD vault clock, not wall time, so spoofing NTP cannot age the history.

### Three paths

*Diagram: Access counts only after the lag; the estimate is fixed at delete time (access tracker data flow · op, fold and delete paths)*

Accesses wait in memory for the lag before they become heat; when an object is deleted or overwritten, the primary turns heat into an estimate and stores it on the vault entry, and the reclaimer turns it into a window at release time.

1. **Op path, in memory.** When the OSD executes a client op, it inserts the object into the current hour's set: one hash-set insert under the PG lock it already holds, no I/O. Repeated accesses within the hour count once. An op that creates an object records its creation time in seconds, so the `min_age` check works at minute scale.
2. **Fold path, hourly and batched.** The OSD keeps a ring of hourly sets per PG, `lag` hours long. When an hour's set becomes older than the lag, it is folded into the table in one transaction per PG: decay each record's heat, add one active hour, write it back. Records whose heat has decayed to where the window would be the ceiling anyway are removed, which changes no decision.
3. **Destruction path, in the vault transaction.** When the primary moves an object into the vault, or creates an overwrite record, it reads the heat record (usually from cache), computes the estimate T (or its heat class), and stores it on the vault entry as a rule input. For a delete it also removes the heat record, all in the same transaction as the move. Replicas holding a record from balanced reads remove theirs when they apply the delete.

**History belongs to one generation of an object.** Pending entries in the hourly sets, and heat records, are keyed by object name plus generation: the object’s creation version from object\_info\_t, which changes whenever the name is recreated. Creation time in seconds is not enough, since a delete and recreate can happen within one second. If a deleted name is recreated within the lag, the new object starts with no history instead of inheriting the old object's activity and looking hotter than it is. Without this, a name reuse would break the rule that incomplete history only lengthens windows.

The estimate is fixed when the entry is created. The window is not: the reclaimer computes it at release time from the current policy and every rule input, and layer 3 can only add to it.

### Granularity

Start with per-object tracking, and test aggregation as a separate ablation:

| Granularity | Benefit | Drawback |
| --- | --- | --- |
| Per object | Accurate local activity | Largest table |
| Per RBD image | Much smaller table | Cold regions of a busy image inherit its heat, and get short windows |
| Per RGW bucket | Much smaller table | Objects with different access patterns become indistinguishable |
| Per pool | Nearly free | Little differentiation |

## Extensions after the delete

Layer 3 has two signals that extend windows after an entry is created. Neither depends on the access history, and neither can shorten anything. Of the two, the deletion-driven signal matters more: it covers overwrites, which never produce a miss.

### Post-delete misses

The vault knows which objects were just deleted, so it can observe time-to-first-miss directly instead of predicting it.

- On an `ENOENT` for a client op, the primary checks an in-memory filter of recently vaulted names in that PG. The check runs only on the `ENOENT` path.
- **One hit:** extend that entry to the ceiling.
- **Misses on many distinct vaulted objects in one pool within a short time:** ask the reclaimer to freeze the pool.

This closes the weak point of the hot path. Hot data gets a short window precisely because someone will ask for it soon, and when they do, the window grows.

Two consequences for how this is measured and implemented:

- **A miss only helps an entry that survived until the miss.** It cannot improve "the window covered the time to first miss." Its value is keeping the entry from the first miss until a durable freeze or a completed restore, and that is the metric to report.
- **A write that recreates the name is not a miss.** It succeeds, starts a new object generation, and is counted separately from reads that return `ENOENT`. Otherwise ordinary recreation would look like detection.

**Rules for misses in version 1:**

- **Deletes only.** After an overwrite, reads succeed and return the new data, so there is no miss.
- **Durable, ordered with the reclaimer.** A miss records its extension on the entry as a rule input, in a transaction under the PG lock, so it can’t race a release. The in-memory filter only decides whether to look; it never holds the extension.
- **Only local entries.** The OSD that receives the miss can extend only its own entries. If the current primary doesn’t hold the entry (after a primary change), the miss extends nothing, and the evaluation reports how often that happens.
- **Too late is a loss.** A miss after the entry is released extends nothing and counts as a loss.
- **Every generation.** If several generations of the name are in the vault, all are extended; that only lengthens.
- **Interface-dependent.** Whether a read reaches the OSD depends on the layer above: librbd with the object map on may skip objects it believes don’t exist, and RGW’s read path needs the same check. Measure the miss rate per interface before relying on it.

### Deletion-driven extension

This is the dynamic signal Revision 5 plans to implement. It extends windows or freezes when destruction looks anomalous, by these rules:

| Question | Rule |
| --- | --- |
| What counts | **Unique pre-existing bytes destroyed:** the bytes of deleted objects, plus, for overwrites, truncates and zeros, the bytes replaced that existed at the epoch start, counted once per object per epoch. Writes into new space don’t count. |
| Who counts | Each OSD counts the destruction it applies to its own PGs, as primary or replica, and decides for its own entries. Nothing is aggregated across OSDs, so nothing is double-counted. |
| Denominator | The pool’s bytes in this OSD’s PGs at the start of the horizon. A pool-wide fraction would need aggregation through the monitors or new messages, which the attacker can influence; CRUSH spreads a pool evenly, so the local fraction is a close proxy that needs nothing outside the OSD. |
| Triggers | **Rate:** destroyed bytes per pool per interval above a threshold, for bursts. **Cumulative fraction** over a longer horizon, for slow destruction that stays under any rate. Thresholds live in the policy file. |
| Pool deletion | Retired collections count as 100% destroyed, so they always trigger. |
| What it extends | Both: the pool’s entries created within the horizon before the trigger, and every new entry while it is active. They extend to the incident window, or the pool is frozen. |
| Durability | Counters and trigger state are kept durably, so they survive restarts. Revision 5’s reclaimer already keeps per-pool deletion counters. |
| Clearing | Only root, through the policy file. No Ceph command clears a trigger, and extensions already granted stay. |

The attacker can’t avoid destroying data, so this signal can’t be faked away. It is still attacker-influenced: an attacker can trigger it on purpose to raise vault usage (Safety properties), and triggering it doesn’t mean anyone noticed. False extensions on normal workloads are measured.

## Safety properties

Dynamic mode never weakens the floor guarantee, and every way access history can be lost or degraded lengthens windows instead of shortening them. It is not free: longer windows use more vault space, and under fail-closed that can stop client writes (Capacity and availability, below).

| Event | What is lost | Effect |
| --- | --- | --- |
| OSD restart | Hourly sets not yet folded, up to one lag's worth | Those hours never count; longer windows |
| Hourly set exceeds its memory cap | Excess accesses, dropped and counted | Longer windows |
| Primary change | New primary has no history, unless it served reads as a replica | Ceiling until history builds |
| PG split or merge | Records discarded rather than re-partitioned | Ceiling for those objects until history builds |
| Replica reads enabled | Reads served by replicas | Primary undercounts; longer windows |
| Name deleted and recreated within the lag | The old generation's pending activity, discarded | New object starts cold; longer windows |
| First deployment | All history | Everything at the ceiling for about one half-life |
| 64-bit key collision, if keys are hashed | Two objects share heat | Rare; never below the floor |

Overflow drops entries instead of switching to a Bloom filter, because false positives would make objects look hotter.

### Capacity and availability

Vault usage is roughly the rate of unique data destroyed times the retention, summed over both copies. At a steady 10 GB per hour, with a 6-hour floor, a 6-hour `second` and a 14-day ceiling:

| Policy | Primary + retainer retention | Vault usage |
| --- | --- | --- |
| Fixed at the floor | 6 h + 6 h | 120 GB |
| Dynamic, average window 3 days | 72 h + 6 h | 780 GB |
| Dynamic, everything at the ceiling | 336 h + 6 h | 3.42 TB |

This assumes a constant rate, no freezes and no dependencies between overwrite records. Because ReplicaVault fails closed, a FULL pool then refuses growing writes until root shortens a window or unfreezes.

**Dynamic mode amplifies the capacity-exhaustion attack.** The attacker can write data, wait past `min_age`, and destroy it unread. Every entry then has no read history and gets the ceiling, so the same churn fills the vault about 28 times faster than at the floor (342 hours of retention against 12). Triggering layer 3 on purpose, or deleting a pool, has the same effect.

Mitigation: a per-OSD, per-pool cap in the policy file on the vault bytes held above the floor by layers 2 and 3. Below the cap, extensions apply as designed. Above it, new entries get only the floor, which is fixed mode; no existing entry is ever shortened. An attacker who fills the cap with junk therefore reduces the pool to the fixed guarantee, never below it. The exhaustion attack Revision 5 already evaluates should be rerun with dynamic mode on.

### Manipulation resistance

- **Deduplication per hour.** Reading an object 10,000 times in one hour counts as one active hour.
- **Lag.** Activity from the last `lag` hours never counts, so priming must start at least a day before the destruction.
- **Decay.** Heat built during priming must be sustained, or it fades.
- **Windows computed at release.** The reclaimer computes every window at release time from the root-owned policy file and the stored rule inputs, so no stored value can bring a release before the floor.
- **Guard.** Heat objects sit in the vault namespace, so the namespace guard rejects any Ceph command that tries to edit them.

### What is not guaranteed

A patient attacker whose dwell time exceeds the lag can read everything regularly for days and push all data to the floor. The paper's claim for dynamic mode is therefore:

- dynamic mode never weakens the floor guarantee, though it may raise vault usage and, under fail-closed, reduce availability;
- when the attacker does not prime, cold data gets longer access-time coverage than a fixed window of equal retained byte-hours; this is the claim the simulator tests, not one yet shown.

Priming leaves its own trace: many cold objects turning warm at once. That can feed a later detection signal, but it is not part of version 1.

## Recovery probability model

The recovery rate of a deleted object is the probability that detection happens while at least one retaining OSD still holds its vault entry. Detection and OSD failure are modeled as independent random events (Poisson processes), which gives closed-form probabilities for every ordering of events and an objective to optimize.

### Parameters

| Symbol | Meaning | Source |
| --- | --- | --- |
| t₁ | Primary's (OSD 1) retention window | Policy, or the dynamic rule |
| t₂ | Retainer's (OSD 2) retention window, t₂ ≤ t₁ | Policy |
| λ\_f | Permanent failure rate of one OSD (restarts do not count) | Drive failure rate, measured |
| λ\_a | Rate of access attempts to the object, so of post-delete misses | Heat table: λ\_a ≈ 1/T |
| λ\_d | Rate of detection by other means: automatic detector, audit, a human | Deployment; evaluated separately |
| λ | Total detection rate, λ = λ\_a + λ\_d | Derived |
| D | Detection time after the delete, D \~ Exp(λ) | Random |
| F₁, F₂ | Failure times of OSD 1 and OSD 2, each \~ Exp(λ\_f), independent | Random |
| r | Delete rate of a pool or object class, in bytes per hour | Workload, traces |
| C | Vault capacity available for planning (no run-time eviction) | Policy |

**Assumptions.** Both vault entries exist at the moment of the delete; failures during the delete itself are handled by the protocol (both entries durable at acknowledgement), not by this model. Detection freezes the vault immediately. OSD failures are independent, so correlated host, rack or batch failures are excluded. For a Poisson process, a failure known to fall inside a window is uniformly distributed within it, and the chance of a failure within time t is about λ\_f t when λ\_f t ≪ 1. The uniform and Poisson views therefore give the same results at these scales.

*Diagram: One surviving copy is enough until the first window ends (timeline after a delete · three zones, five cases)*

Which zone detection D falls in decides what can still lose the entry; the five cases below split each zone by whether the holders failed first.

### Outcome cases

Every deletion ends in exactly one of five cases, so their probabilities sum to 1.

| Case | Ordering of events | Outcome | Probability | When λ\_f t ≪ 1 |
| --- | --- | --- | --- | --- |
| 1 | D ≤ t₂, and D < F₁ or D < F₂ | Recovered | P₁ = 2λ/(λ+λ\_f) · (1 − e^−(λ+λ\_f)t₂) − λ/(λ+2λ\_f) · (1 − e^−(λ+2λ\_f)t₂) | ≈ 1 − e^−λt₂ |
| 2 | D ≤ t₂, F₁ < D and F₂ < D | Lost: both OSDs failed | P₂ = (1 − e^−λt₂) − P₁ | ≤ (λ\_f t₂)² |
| 3 | t₂ < D ≤ t₁, D < F₁ | Recovered | P₃ = λ/(λ+λ\_f) · (e^−(λ+λ\_f)t₂ − e^−(λ+λ\_f)t₁) | ≈ e^−λt₂ − e^−λt₁ |
| 4 | t₂ < D ≤ t₁, F₁ < D | Lost: OSD 1 failed after OSD 2 expired | P₄ = (e^−λt₂ − e^−λt₁) − P₃ | ≤ λ\_f t₁ · (e^−λt₂ − e^−λt₁) |
| 5 | D > t₁ | Lost: window expired | P₅ = e^−λt₁ | e^−λt₁ |

The five cases are exhaustive and mutually exclusive within the model. The real system has events the model leaves out:

- **Correlated failures.** A host, rack or power event can take both OSDs at once, making case 2 far larger than the independent formula gives. Evaluated by simulation, not the closed form.
- **Failures during the destruction itself,** before both entries commit. Handled by the protocol and tested by the scenario suite.
- **Detection-to-freeze latency.** The model treats detection as an immediate freeze. With a latency L, detection must happen by t − L for the entry to survive; equivalently, each window is shortened by L in the formulas.
- **Finite miss extensions.** A single miss extends the entry rather than freezing it. The equation is the idealized case; the actual extension is simulated separately.
- **Dependencies between overwrite records,** which keep newer records alive with older ones, so actual retention can exceed the assigned windows.
- **Per-OSD capacity.** Fullness is per OSD, so a cluster-wide budget can be met while one OSD goes FULL.
- **Extra entries** created when a delete is applied through recovery. These only help, so ignoring them is conservative.

No eviction is modeled because Revision 5 has none: fullness never brings a release forward.

### Recovery rate

The recovery rate is each case's probability times 1 if it recovers and 0 if not, so P\_R = P₁ · 1 + P₂ · 0 + P₃ · 1 + P₄ · 0 + P₅ · 0:

```latex
P_R(t_1, t_2) = \frac{\lambda}{\lambda+\lambda_f}\left(2 - e^{-(\lambda+\lambda_f)t_2} - e^{-(\lambda+\lambda_f)t_1}\right) - \frac{\lambda}{\lambda+2\lambda_f}\left(1 - e^{-(\lambda+2\lambda_f)t_2}\right)
```

Two checks: with no failures (λ\_f = 0) it reduces to 1 − e^−λt₁, the chance of detection within the window; with no retainer (t₂ = 0) it is the single-copy case, λ/(λ+λ\_f) · (1 − e^−(λ+λ\_f)t₁).

For k retaining OSDs with windows t₁ ≥ t₂ ≥ … ≥ t\_k (a third replica with t₃ = 0 adds nothing), the same model gives:

```latex
P_R = \int_0^{\infty} \lambda e^{-\lambda x}\left[1 - \prod_{i=1}^{k}\left(1 - e^{-\lambda_f x}\,\mathbf{1}[x \le t_i]\right)\right] dx
```

**Only the failure part needs to be exponential.** For any distribution of detection time D, including an empirical time-to-first-miss distribution from a trace, the recovery rate is:

```latex
P_R = \mathbb{E}_D\left[1 - \prod_{i=1}^{k}\left(1 - e^{-\lambda_f D}\,\mathbf{1}[D \le t_i]\right)\right]
```

The case table still applies; only the probabilities come from data. This is the form the evaluation uses, with the closed forms above as the exponential reference.

### Optimization model

Choose windows that maximize the byte-weighted recovery rate within the vault's capacity. Objects are grouped into classes i = 1…n by heat; each class has a delete rate r\_i and a detection rate λ\_i = λ\_a,i + λ\_d.

```latex
\max_{t_{1,i}} \; \frac{\sum_i r_i \, P_R(t_{1,i}, t_2; \lambda_i)}{\sum_i r_i}
\quad \text{s.t.} \quad \sum_i r_i\,(t_{1,i} + t_2) \le C, \qquad \text{floor} \le t_{1,i} \le \text{ceiling}, \qquad t_{1,u} = \text{ceiling}
```

The retainer's window t₂ = `second` is set by policy and held fixed, as in the design. Class u holds objects with no history; the last constraint encodes the safety rule that they get the ceiling, and the optimizer allocates the remaining capacity among the other classes.

The capacity constraint is Little's law: retained bytes ≈ delete rate × window. It slightly overstates use, since entries on failed OSDs leave early.

**The budget is a planning constraint, not a release rule.** Under fail-closed, nothing is released to meet it. The optimizer chooses policy parameters offline; at run time the cap on extended bytes (Safety properties) is what bounds usage. Two refinements belong in the full model: one constraint per OSD instead of one cluster total, and an explicit infeasible case. If C cannot hold every class at its floor plus the no-history class at the ceiling, the optimizer reports it rather than shortening anything, and the operator lowers the ceiling or adds capacity.

**Marginal values.** Extending a window is worth the chance that detection falls exactly at its end while the entry still exists:

```latex
\frac{\partial P_R}{\partial t_1} = \lambda\, e^{-(\lambda+\lambda_f)t_1}, \qquad \frac{\partial P_R}{\partial t_2} = \lambda\, e^{-(\lambda+\lambda_f)t_2}\left(1 - e^{-\lambda_f t_2}\right)
```

**Solution.** With μ the value of one byte-hour of vault capacity (the Lagrange multiplier), each class's optimal primary window is, before clamping to \[floor, ceiling\]:

```latex
t_{1,i}^{*} = \frac{\ln(\lambda_i/\mu)}{\lambda_i + \lambda_f}
```

μ is found by bisection until the capacity constraint holds. Each step is closed-form, so the trace simulator can solve it directly.

**What the model says:**

1. **t₂ belongs to policy, not the optimizer.** Its marginal value carries the factor 1 − e^−λ\_f t₂ ≈ λ\_f t₂, which is tiny. The retainer's real job is covering failures during and right after the delete, which the model assumes away, so t₂ is held fixed at `second` ≤ `floor`.
2. **t₁* is not monotone in the detection rate.*\* The unclamped optimum grows with λ while ln(λ/μ) < 1 + λ\_f/λ, and shrinks after; when λ\_f ≪ λ the turning point is close to λ = e·μ. Hot data gets short windows, as the dynamic rule intends. But data that is almost never accessed also gets short windows, because retaining what nobody will notice buys little expected recovery.
3. **λ\_d does not by itself protect cold data.** An automatic detector gives every object a detection rate of at least λ\_d, so cold objects have some chance of being noticed. It does not make the optimizer extend them beyond the floor; that happens only when λ\_d is large relative to μ. Where cold or unknown-history objects must get long windows, that is a constraint (above), not a result.
4. **The ε rule is a special case.** Choosing t₁ so that P₅ = e^−λt₁ = ε gives t₁ = T ln(1/ε), the dynamic rule: equal risk per object. The optimizer instead maximizes total recovery. The evaluation compares both at equal retained byte-hours.

**Estimating the inputs:** λ\_a from the heat table, λ\_f from measured drive failure rates, λ\_d from the detector's evaluation, r\_i from trace replay grouped by heat.

## Costs and evaluation

The tracker's costs are expected to be small but must be measured; none of the figures below has been measured yet.

| Cost | Expected | How to measure |
| --- | --- | --- |
| Op path | One hash-set insert per op | 4 KiB random reads, tracker on and off |
| Memory | Distinct objects per hour × lag hours × about 16 bytes (about 40 MB per OSD at 100k objects per hour and a 24-hour lag) | Peak set size under trace replay |
| Disk | One batched omap transaction per PG per hour, about 10 bytes plus key per active object | DB/WAL bytes written, tracker on and off |
| Table size | About one record per object accessed within a few half-lives | Records per OSD, per-object versus per-image keys |
| Delete path | One extra omap get, usually from cache | Delete p50 and p99 against the zero-copy build |

### Experiments

The core question is whether access history helps at all: **at equal retained capacity, does dynamic retention keep more deleted data until someone needs it than the best fixed window?** Comparing dynamic only with fixed-floor and fixed-ceiling cannot answer that, because some fixed window in between might match it with no tracker.

**Policies compared** (all with the same `second` window):

| Policy | What it shows |
| --- | --- |
| Fixed-window sweep, floor to ceiling | The main baseline: the best a simple policy reaches at each capacity |
| Fixed + deletion-driven extension | The value of the destruction signal alone |
| Fixed + post-delete miss extension | The value of the miss signal alone |
| Access-aware dynamic (ε rule, and empirical percentile per heat class) | The value of access history, and whether the exponential assumption changes decisions |
| Combined: all three layers | The full design |
| Optimizer (Recovery probability model) | An analytical reference for allocating capacity across classes |

**Metrics:**

- **Access-time coverage,** object-weighted and byte-weighted: the share of destroyed data whose entry survives until the next read of that name. Detection time and detection-to-freeze time are not in the traces; they are modeled as assumptions and swept;
- cost matched on **retained byte-hours**, with **peak vault bytes per OSD** reported to expose bursts and FULL risk;
- for post-delete misses, the share of entries that survive **from the first miss until a durable freeze or completed restore**, and the share of misses that reach an OSD holding the entry;
- coverage under **manipulated access** (priming);
- the **single-failure tolerance window** (two copies), reported separately from the retention window;
- **false extensions** and freezes on normal workloads;
- tracker overhead: read throughput and p99 latency;
- per heat class: predicted against observed coverage, and the share clamped at the ceiling.

**Method:**

1. **Trace simulator first.** On the IBM COS traces, "destroy" sampled keys at time t, using only information available at t. Time to first miss is the key's next *read* in the trace; writes that recreate the name are counted separately, as a new generation.
2. **Train and test split.** Fit heat classes and empirical percentiles on an earlier segment; evaluate on a later one.
3. **Censoring.** A deletion whose window or next read would fall after the end of the trace is marked censored, or excluded so only deletions with complete follow-up count. Check the traces' length before choosing parameters: a 24-hour lag, a 7-day half-life and a 14-day ceiling need several weeks of trace. If the traces are shorter, use longer traces or scale all time parameters together.
4. **Priming attack.** Sweep the lag and the attacker's priming duration; report the share of data pushed to the floor.
5. **Exhaustion with dynamic mode on.** Rerun Revision 5’s capacity-exhaustion attack with the write-wait-destroy pattern and with deliberate layer-3 triggers, with and without the cap on extended bytes; report time to FULL.
6. **Miss reach per interface.** Measure how often a read of destroyed data reaches the OSD as `ENOENT` through raw RADOS, librbd (object map on and off) and RGW.
7. **Tracker overhead** in the OSD build, including RBD with `balance` reads on and off.
8. **Correlated failures** by simulation: both retaining OSDs in one failed rack or power domain.

### Scenario suite additions

- OSD restart mid-history: windows only lengthen.
- Primary change: the new primary assigns the ceiling for layer 2.
- PG split and merge: ceiling for affected objects.
- Name deleted and recreated within the lag, including within one second: the new generation starts with no history.
- Guard test: librados and `ceph tell` cannot read or modify heat objects.
- Priming within the lag: no effect on any window.
- Policy change: a root shortening of the ceiling or ε applies to existing entries at release time, never below the floor.
- A miss-triggered extension racing a release: the entry is either extended or already released, never both, and the outcome is durable.
- Layer-3 trigger state survives a restart, and only a policy-file change clears it.
- The cap on extended bytes: once reached, new entries get the floor and no existing entry is shortened.
- Policy validation: a dynamic pool with `second` > `floor` is rejected.

## Build order and open questions

Fixed retention and the reclaimer are built (Revision 5). Dynamic work comes in this order, destruction-aware first, because it is the signal Revision 5 plans and the one an attacker can’t avoid:

1. **Deletion-driven extension (layer 3)** in the OSD, by the rules above, together with the cap on extended bytes.
2. **Post-delete miss extension,** after measuring how often misses reach the OSD per interface.
3. **Trace-simulator study** of the six policies, with a pre-registered go/no-go: access-aware windows must beat the best fixed window at equal retained byte-hours on held-out trace segments, with both given the layer-3 extensions.
4. **In-memory access tracker** in the OSD, only if step 3 passes, to measure overhead.
5. **Persisted tracker** in the meta collection, only if step 3 passes.
6. **Symmetric dynamic windows** (sending the extended window to the retainer): future work, unless the experiments show a large benefit.

If the schedule slips, steps 4 and 5 are cut first, matching Revision 5’s cut list (dynamic windows in the implementation; keep them in simulation). The paper then reports access-aware windows from the simulator only, as a positive or negative result.

### Open questions

- [ ] Layer-3 thresholds: what rate and cumulative fraction catch slow destruction without false extensions on normal workloads (Revision 5’s open question 3)?
- [ ] The incident window: is it the ceiling, or a separate, longer value for pool deletion?
- [ ] Size of the cap on extended bytes per OSD and pool, and whether vault bytes count against pool quotas.
- [ ] Detection-to-freeze latency: what values to assume and sweep.
- [ ] Which workload leads the paper, RBD or RGW? It decides which trace to build first and which granularity ablation matters most.
- [ ] How long are the IBM COS traces, and are they long enough for the lag, half-life and ceiling, or do the time parameters need scaling?
- [ ] Should replicas count forwarded writes, to give a new primary a warm start after a primary change?
- [ ] Memory cap per OSD for the hourly sets, and how often it overflows on real traces.
