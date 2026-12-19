# Dynamic windows, opt-in: design note (Phase 1)

Status: **approved by Vlad on 2026-12-19, with every recommendation in §13.** §14 was added after approval. **§15 (eligibility, L = 3 d) was decided by Vlad on 2026-12-19, during Phase 2, and §§2.2, 4.1–4.3, 9 and 10 are updated to match.**

- Code references are to Ceph branch `replicavault-dyn` at `8fa1b44`, paths under `src/`. Each is marked **[V]** (verified: I read the code) or **[I]** (inferred).
- Costs are estimates unless a source is given. Nothing in this note was measured.
- **`notes/dyn/retention-window-design.md` was not available when this was written;** §14 checks the design against it. §§1–13 rest on CLAUDE.md, RC_REPORT §9, proposal v5 §4.6, and the simulator (`SIM_REPORT.md` §6, `MODEL.md` §10).

## 0. Summary

**What I'd build.** Each retaining OSD counts the bytes destroyed per image and per hour of vault time. When one hour's destruction reaches 30 × the image's own hourly median, and at least 3 % of its live data (k × f), the OSD records a durable trigger. From then on, the image's entries on that OSD get the incident window. That window enters as one more term in an existing maximum, so it can only lengthen.

**Six findings that shape the design:**

1. **The counters as built count writes into holes** (§3.1). Rule (b) must not, so the dynamic counters are a separate series.
2. **There is an effective threshold of 3 % of the image per hour.** An attacker who stays below it never triggers, and destroys a whole image in about 34 hours. Any number of images can be attacked in parallel at that rate (§10).
3. **The floor can be attacked.** Anyone who can write objects under the victim's name prefix inflates its live bytes, and so raises the floor. The defence is to use the lowest live figure of the last L (§4.3), so the attacker must hold the inflated size for 3 days by default.
4. **Grouping CephFS by inode would trigger on almost every unlink,** because deleting a file destroys 100 % of its group. I recommend not building it (§2.3).
5. **The system differs from the simulator** in four ways that affect the quoted catch rates (§4.5). Epoch length is the main one: the simulator used 60 min, the system uses 10 min.
6. **`fstrim` and snapshot rotation look like attacks** to this rule, and the block traces contain neither (§3.2, §4.5).

## 1. The window computation today

**Where.** All in `os/RVReclaim.cc`, on every pass:

| Step | Code | |
|---|---|---|
| base window from pool, kind and role | `item_window`, :102–131 | [V] |
| own expiry = `vt` + window | `compute_expiry`, :295–299 | [V] |
| chain rule: a running maximum, oldest first, per (pool, nspace, key, name) | :300–329 | [V] |
| released only if effective expiry ≤ now | `pass`, :531–540 | [V] |
| further holds: frozen, the two-epoch hold on records, an older item of the chain held | :542–556 | [V] |

`vt` is the stored retention time, and no expiry is ever stored (:160–161, :193–194) [V]. Fullness is not read anywhere in this path [V].

**Where the dynamic term plugs in.** One line, at :296:

```
it.window = max(item_window(it, policy.windows_for(it.pool)), granted_window(it))
```

`granted_window` is 0 when no trigger covers the item (§5).

**Why nothing can expire earlier.** Compare one pass over the same items with and without the term:
1. `granted_window` ≥ 0, so every item's window, and so its own expiry, is ≥ its fixed-mode value. (`sat_add` is monotone, :36–39 [V].)
2. The chain rule takes maxima of own expiries. A maximum of larger values is no smaller, so every effective expiry is ≥ its fixed-mode value.
3. The other holds do not read the window. A larger expiry can only add "held" items, and a held item holds the newer items of its chain (:538, :554) [V].
4. So the set released by a dynamic pass is a subset of what fixed mode would have had due.

The base windows still come from the policy at every pass, so root can shorten them as today.

**Ordering inside the thread.** One thread loads the policy, flushes the counters and runs the pass (`osd/OSD.cc:5503–5677`) [V]. I add two steps just before the release step: *evaluate the rule*, then *commit new triggers*. Because evaluation precedes every release and reads the in-memory counts too, there is no window in which an entry is released although its trigger condition was already met by counted destruction.

A long pass is the exception: 10,000 objects take about 5.7 min (RC_REPORT §5.3). So evaluation is repeated between batches, at most every 30 s, and a new trigger ends the pass.

## 2. The image: what counts as one

### 2.1 Group functions

The function is set per pool in the root-owned policy file, and takes only the object's name.

| `group` | Name format at v19.2.3 | Group | |
|---|---|---|---|
| `rbd` | `rbd_data.<image id>.<%016x>`; with a separate data pool, `rbd_data.<pool id>.<image id>.<%016x>` (`librbd/image/CreateRequest.cc:434–439`, `librbd/ImageCtx.cc:243`) | the name up to its **last** dot | [V] |
| `rgw` | `<bucket marker>_<key>` (`rgw/driver/rados/rgw_rados.h:71–79`); the marker is `<zone id>.<n>.<n>` (`rgw_rados.cc:2340–2348`) | the name up to its **first** underscore | [V] |
| `cephfs` | `<ino %x>.<block %08x>` (`include/object.h:89–100`) | the name up to the dot | [V] |
| `pool` | any | one group per pool | |

- **RBD:** CLAUDE.md's pattern misses the data-pool form. Cutting at the last dot handles both.
- **RGW works.** The bucket marker can be derived. Tails and multipart parts carry it too, because their namespace is encoded after the marker (`rgw/rgw_obj_types.h:238–254`) [V]. Zone IDs are UUIDs by default (`rgw_zone.cc:489` [V]). If someone chose a zone ID containing an underscore, its buckets would share one group [I].

**RBD metadata belongs to the image.** After `rbd rm`, the data is of little use without `rbd_header.<id>`. So in `rbd` mode:
- `rbd_header.<id>` and `rbd_object_map.<id>…` map to the image's group;
- objects that match no image pattern (`rbd_id.<name>`, `rbd_directory`, `rbd_trash`) form the group `-`. It never triggers, and is extended whenever any group in the pool is. These objects are tiny.
- **Format-1 images** (`rb.0.…`, long deprecated) also land in `-`, so they never trigger.

**Limit:** with a separate data pool, the header is in another pool and is not extended. The operator should give that metadata pool a long fixed window. It costs almost nothing.

### 2.2 Can an attacker move data out of its group first?

No, not without destroying it in place:
- **No client rename.** The client op list has no rename (`include/rados.h`, `__CEPH_FORALL_OSD_OPS`), and neither does the object-class API (`objclass/objclass.h`) [V]. `PGTransaction::rename` requires a temp object as its source (`osd/PGTransaction.h:288–293`) [V].
- **Copying out, then deleting,** counts the delete in the original group.
- **No RBD operation renames data objects or moves them to another image.** §15.2 has the citations for rename, trash, deep copy, migration and flatten.
- **The pool ID cannot be reused:** the MON only increments it (`mon/OSDMonitor.cc:8212–8214`) [V].

### 2.3 CephFS: recommend leaving it out

With one group per inode, unlinking or rewriting any file destroys up to 100 % of its group. The floor of 0.1 % gives no protection, so nearly every unlink would trigger. Dynamic mode would amount to a fixed incident window, until the cap stopped it. It would also create one group per file. Deployment rule 6 already keeps CephFS off retaining pools (RC_REPORT §8).

I would reject `group cephfs` at parse time. CephFS pools could use `pool`.

## 3. The counters

### 3.1 What is counted

**The existing counters don't fit rule (b)** for three reasons:
- **They include holes.** The overwrite count adds `st.holes` (`os/bluestore/BlueStore.cc:15698`) [V], which is space that was unwritten at the epoch start (:19141–19147, :19201–19204) [V]. Filling a sparse image would look like destruction.
- **They are summed per pool before the commit callback** (:15694–15699) [V], so the object's name is gone.
- **The hour is fixed at 3600 s** (`os/RVCounters.h:53`) [V], while the scenarios need a `w` of minutes.

They stay untouched, since fixed mode must not change and r09 checks them. The dynamic counters are a separate series, kept only for pools in dynamic mode:

| Column | Counts | In the rule's signal? |
|---|---|---|
| `del` | deletes, recovery deletes, and strays of an OSD marked lost: logical size of the entry (`osd/ReplicaVault.cc:517–526`) | yes |
| `ow` | pre-existing bytes first changed in an epoch: `release + inplace + copy + ref`, **without** `holes` | yes, for heads |
| `trim` | the same bytes when the object is a snapshot clone | **no** (§3.2) |
| `stray` | strays of an OSD not marked lost | no: the data is live elsewhere |

Every column counts toward the cap (§6), because every one occupies the vault.

- **`ref` must count.** When a snapshot still holds the old blocks, an overwrite is recorded by reference only (:19111–19114) [V]. Without `ref`, encrypting an image that has a recent snapshot would be invisible.
- **Recovery deletes must count,** or an attack made while an OSD is down would be missed there. The cost is a possible false trigger when an OSD catches up on a day of normal deletes.

### 3.2 Snapshot trims

Daily snapshot rotation frees a day of changes in one burst. On an image whose hourly median is low, that exceeds 3 % easily, so counting trims would extend most images with rotating snapshots.

I recommend keeping trims out of the signal, though a triggered image's trimmed clones are extended like its other entries. **The cost:** an attacker who *only* purges snapshots triggers nothing. Purging and then deleting or encrypting the image does trigger, and the trigger reaches back over the trims that have not yet expired.

### 3.3 Storage, pruning and durability

- **Where:** a new control object, `rvctl_groups`, in the vault namespace. Its omap key is `g.<pool>.<w>.<bucket, 16 hex>.<hex group>`. Its value is `del=… ow=… trim=… stray=…`.
- **A bucket is w seconds of vault time,** `floor(vt / w)`. With w = 1 h it is CLAUDE.md's vault hour. Changing `w` starts a new history.
- **Only non-zero buckets are stored.**
- **Pruning:** the bucket precedes the group in the key, so old buckets go with one `omap_rmkeyrange` (`os/Transaction.h:1170`) [V]. Kept: L plus two buckets. A triggered group keeps its buckets for as long as they count toward the cap.
- **Flush:** every 10 s for dynamic pools (today's flush is every 60 s, `OSD.cc:5518`) [V].
- **Memory:** the recent history is loaded once at start and kept in memory, so evaluation does no reads.

**Cardinality.** With 1,000 images on an OSD, each active every hour for 7 days, there are 168,000 keys, roughly 15–20 MB of omap and a few MB of memory.

An attacker can invent groups by creating objects with made-up names, so there is a limit of 16,384 groups per pool per OSD:
- groups with live data in the last census (§4.3) keep their places;
- groups beyond the limit share one overflow group, evaluated together;
- a group with no live data, no counts and no trigger is dropped.

**Durability.**
- A clean stop loses nothing: the reclaimer flushes as it stops, and `OSD::shutdown` stops it first (`OSD.cc:4644–4647`, :5676–5677) [V]. `ceph osd stop` takes the same route [I].
- **A crash loses up to one 10 s flush interval of counts.** The result can be a later trigger, never a shorter window. Ceph credentials alone cannot crash the OSD through the known commands (RC_REPORT §1.11).
- So the gate's "counters survive SIGKILL" should read "except the last flush interval". The alternative, a counter write inside every client transaction, would add an omap update to the write path. I don't recommend it.

**Cost per destructive operation** (estimate): one string cut, one hash lookup and one addition under the counters' existing mutex, in the commit callback. That should be under a microsecond. Pools in fixed mode pay one map lookup. No I/O is added to the client's path.

**At OSD start,** operations can arrive before the reclaimer has read the policy file. The group functions are therefore taken from the stored last valid policy (`rvctl_policy`, `OSD.cc:5526–5545`) [V] when the counters are created at mount.

## 4. The rule

### 4.1 Definition

For group g on this OSD, with S(b) = `del` + `ow` in bucket b, the rule triggers when

> S(b) > 0 and S(b) ≥ k × max( median of S over the L/w buckets before b, f × live(g) )

- It is evaluated for the current bucket, as it fills, and for the one before it, for counts that arrive late.
- Buckets without a count are zeros.
- It applies only to an **eligible** group, one that this OSD has known for a full L (§4.2).
- Defaults: k = 30, w = 1 h, **L = 3 d**, f = 0.1 %. SIM_REPORT §6.2 recommends L = 7 d and says that L = 3 d gives the same results.

**This is the simulator's rule** (`s5_dynamic.py`, `rel_trigger`) for w = 1 h. The simulator tests a bucket when it ends. S only grows within a bucket, so testing early gives the same triggers, sooner.

**Detection works if the threshold is reached before the first destroyed entry expires.** This is why validation requires T1 ≥ w. If T2 < w, the retainer's copies may be gone by then, and only the primary's are extended. That is accepted, with a warning.

**A burst that straddles a bucket boundary** is judged in two parts. The larger part is at least half, so this matters only for attacks within a factor of two of the threshold.

### 4.2 Eligibility: one full history window

**A group can trigger only once it has been known on this OSD for L.** This is the simulator's own condition: "A trigger needs h ≥ L" (`sim/MODEL.md` §10.8). It applies to every group, young or not, and is no special case for new images. (As approved, the rule started after 3/7 of L, counted per pool. §15 has the reasons for the change.)

- **The clock starts when the OSD first sees the group:** at its first counted destruction, or at the first census that finds data of it, whichever is earlier. The census matters: an image that is never overwritten has no destructive operation until the attack itself. If only counts started the clock, the images most worth protecting would never be eligible.
- **The start is stored** (`s.<pool>.<hex group>` in `rvctl_groups`) and survives restarts. A crash can lose it if it is under 10 s old, so the group becomes eligible slightly later.
- **Only whole buckets after that count.** Destruction in a bucket less than L after the start is never judged, not even later.
- **Before eligibility,** the group's entries get their fixed windows only. Its counters run from its first destructive operation.
- **The median is still over L.** For an eligible group every one of those buckets was observed, so there is no partial history to handle.
- **Once eligible, a trigger still reaches back over L** (§5.1). Entries that predate eligibility and are still in the vault are extended too.
- A group with neither data nor counts for L is forgotten.
- Pool deletion triggers at any time (§5.3).
- **`eligible_after`** (default: `history`) is a policy key only so that d03 can compare with 0. A lower value can add false triggers, never shorten a window, and logs a warning.

### 4.3 The group's live bytes

| Source | Verdict |
|---|---|
| PG stats | **No.** `num_bytes` is per PG (`osd/osd_types.h:1913`, `object_stat_sum_t`) [V]. A PG mixes all images |
| a live counter updated by every write | **No.** It adds work to every client write, drifts, and needs a full scan to start from anyway |
| **a periodic census by the reclaimer** | **Yes** |

**The census.** Every L/7 of vault time (about 10 h at L = 3 d), the reclaimer lists the collections of each dynamic pool, sums the allocated bytes per group, and stores the totals.
- **It counts only PGs where this OSD is the primary or the retainer.** Only those feed the counters. A third replica's PGs would inflate the floor by half. The OSD passes the role test in as a callback, using the existing `retainer_osd` (`osd/ReplicaVault.cc:111–125`) [V].
- **It uses `fiemap`, not `stat`.** `BlueStore::stat` returns only the logical size (`BlueStore.cc:12404–12406`) [V]. One byte written at offset 4 MiB − 1 would count as 4 MiB, which makes inflation nearly free.
- **live(g) is the lowest census of the last L in which the group appears.** A census that finds no data of the group (not yet created, or already deleted) is skipped. The L is the one of the median and of eligibility. Inflating the floor then requires storing real data for a whole L. Normal growth makes the rule slightly more sensitive, which is the safe direction.
- **A group with no census yet** cannot trigger. If such a group is eligible and has destruction, a census runs early, at most once per w. (A young group does not bring the census forward: that would only record how small it still is.)

**Cost** (estimate): one onode and extent-map load per object. At 100,000 objects per OSD and a throttle of 2,000 objects/s, about 50 s each time. It also passes those onodes through BlueStore's cache. To be measured in Phase 2.

### 4.4 What the defaults mean

- **The smallest trigger is k × f = 3 % of the image's live data in one hour.**
- **A busy image is harder to trigger.** An image that normally overwrites a fraction m of itself per hour needs 30 m. Above m ≈ 3.3 %, destroying the whole image once within an hour is not enough.

### 4.5 Where this differs from the simulator

The catch rates in CLAUDE.md (82–98 % and 80–99 %) are the simulator's. SIM_REPORT §3 says that none of its numbers has been checked against the real system. Four differences matter here:

| | Simulator | This design | Expected effect |
|---|---|---|---|
| Epoch | 60 min (MODEL §10.1) | 10 min (`rv_epoch_seconds`) | a block rewritten all hour counts up to 6 times, not once. Busy images get a higher median, so **an attack is harder to see** |
| Where the rule runs | once, on the whole image | on each OSD, on its share | large images: the same. Small images: noisier, and OSDs may disagree |
| Discards and snapshots | none in the traces | present | a weekly guest `fstrim` deletes freed blocks in a burst and **may trigger** |
| Live data | known exactly | a census, up to a day old | small |

**Suggestion:** the simulator's post-processing already supports 10 min epochs (`blkpost.py:23`, `PER`). But `s5_dynamic.py` fixes E = 60 (:20), and may need the trace pass rerun too [I]. Rerunning S5 at E = 10 min would show the first effect before any of these numbers goes into the paper next to this build.

## 5. What a trigger does

### 5.1 The record

One omap key per trigger on a new control object, `rvctl_triggers`: `t.<pool>.<hex group>.<trigger vt, 16 hex>`. The value is text:
- the trigger's vault time, and what caused it (bucket, bytes, median, live);
- W_inc at the time of the trigger;
- one or more **granted intervals** [from, to], the last one open while the trigger is active. The first starts at trigger time − L.

**The order is: commit the trigger, then use it.** A crash can never leave an entry that was treated as extended without a record saying so. If the commit fails, the pool releases nothing until it succeeds.

**If `rvctl_triggers` cannot be read or parsed, the OSD releases nothing from dynamic pools** and logs an error, as for a malformed policy. A missing object just means no triggers.

### 5.2 Which entries are extended

An entry gets W_inc if its group has a trigger and its vault time lies in a granted interval. `granted_window` is the maximum over its group's triggers and the pool-wide ones.

- **The group is derived from the stored name at release time.** The full object name is in the xattr `rv.oid` for entries (`ReplicaVault.cc:434`) and `rv.ow.oid` for records (`BlueStore.cc:18833`). Objects in retired collections keep their own names. The reclaimer already reads all three to build the chain key (`RVReclaim.cc:166–167`, :189–190, :277) [V]. **No new field is needed on entries.**
- **Records need care.** A record's `vt` is its epoch's *end* (`BlueStore.cc:18793–18797`) [V], which can be in the future. A record is covered if its epoch *overlaps* a granted interval. Otherwise, closing an interval mid-epoch would shorten a record that had already been extended.
- **A chain is always in one group,** because both depend only on the name. The chain rule and the extension cannot conflict.
- Entries already released before the trigger are gone. The trigger saves what is still within its fixed window.

### 5.3 Pool deletion

It triggers for the whole pool (group `*`), for every kind of entry.

**The condition is the retired collection itself, not a counter:** if a pass finds a retired collection of a dynamic pool and there is no pool-wide trigger, it creates one. The marker is already durable on disk, so a crash right after the deletion loses nothing.

**The policy section must outlive the pool.** It is keyed by pool ID, so it does unless root deletes it. If root does, the stored triggers still hold (§7).

### 5.4 Each OSD decides alone

Nothing is aggregated. An image is therefore fully protected only if, for every object, at least one of its two holders triggered. For images much larger than the number of OSDs, all shares cross the threshold at nearly the same time. Small images may be extended only in part. d01 must report this per object, not just "the group triggered".

## 6. The cap

**What is measured.** CLAUDE.md asks for the bytes held beyond their fixed expiry. Capping exactly that would react too late: entries granted an extension during the last T1 are not yet "beyond", but will be. So the cap applies to **granted bytes**: everything covered by a granted interval and not yet past vt + W_inc. This is always at least the bytes held beyond fixed expiry.

**How, cheaply.** From the counters: sum the buckets of triggered groups that overlap a granted interval. No scan is needed, and only triggered groups are visited. The entries' own sizes can't be used, because a record's size is the *object's* size (`BlueStore.cc:18818`) [V]: a record holding 4 KiB would count as 4 MiB.

**What happens at the cap:**
1. The open intervals of the pool's triggers are closed at the current vault time, durably. New entries get fixed windows.
2. Nothing already granted changes.
3. When granted bytes fall below 90 % of the cap, a new interval opens. Entries made in between keep their fixed windows.
4. Both changes are logged to the cluster log.

**The cap is a threshold for granting, not a hard limit.** It can be exceeded by what is destroyed between two evaluations (about 30 s), the rest of the current epoch's records, and one new trigger's backlog. A trigger is granted its whole backlog if the pool is below the cap at that moment, because half an image is little use.

**For pool deletion, the backlog is the whole pool.** With a cap of 200 GB and 500 GB of the pool on the OSD, the overshoot is 300 GB for W_inc. I think that is right, as a deleted pool is the worst case dynamic mode exists for, but it is Vlad's call (§13).

## 7. Clearing

`trigger_reset = N` in the pool's section. When N is greater than the value stored with the triggers, the OSD closes all of that pool's open intervals at the current vault time, stores N, and logs it.

- **Extensions already granted stay.**
- A lower or missing N does nothing. A lower one is logged.
- **No immediate re-trigger:** the destruction already counted in the current bucket is subtracted when that bucket is next evaluated. Otherwise the same burst would trigger again at once.
- Afterwards the group can trigger again.

**How root can shorten an extension.** `incident` is read from the policy at each pass, like the base windows. Lowering it shortens granted extensions, down to the fixed windows if `incident` = T1. It is logged as "shortened", as today (`RVPolicy.cc:409–433`) [V].

**Switching a pool to `mode = fixed`, or removing its section,** closes the open intervals but keeps the granted extensions, using the W_inc stored in the trigger. Otherwise an ordinary edit would silently drop them.

**Ceph credentials reach none of this.** The policy file is root-owned. The two new objects are in the vault namespace, which the guarded commands cannot write (RC_REPORT §4). **I add no command, not even a read-only dump.** Scenarios read the triggers from the offline disk scan. `scripts/vault-scan.py` skips `rvctl_*` objects today (:115), so it needs an option to print this one.

## 8. Alerting

- **One cluster-log warning per trigger:** pool, group, bytes, median and live bytes. It is also written to the OSD's local log, which Ceph credentials cannot redirect (`log_file` is locked).
- **Rate limit per OSD:** 10 warnings per 10 minutes, then one line with the number suppressed.
- One summary line at OSD start if any trigger is active, and one for each cap and reset event.
- **Start order:** the reclaimer starts after `update_log_config()` (`OSD.cc:4049`, :4055) [V]. All of these lines come from its thread, so the LogClient race (RC_REPORT §6.3) cannot return.
- **An attacker with Ceph credentials can read the warning too.** They learn that they were noticed, but cannot clear the trigger.
- One attack can raise up to one warning per OSD.

## 9. Policy syntax and validation

The file is strict INI, one `key = value` per line (`os/RVPolicy.h:9–21`) [V], so CLAUDE.md's one-line example becomes:

```
[pool 9]
windows = 1h 1h 0
mode = dynamic          # default: fixed
group = rbd             # rbd | rgw | pool; required
k = 30
w = 1h
history = 3d
eligible_after = 3d     # default: history
floor = 0.1%
incident = 14d          # required
cap = 200G              # required
trigger_reset = 0
```

Validation, where any error rejects the whole file and nothing is released, as today:

| Key | Accepted |
|---|---|
| `mode` | `fixed` or `dynamic`; only in a `[pool N]` section |
| other dynamic keys | only with `mode = dynamic` |
| `k` | 2–1000 |
| `w` | 60 s – 1 d, and ≤ T1 |
| `history` | a multiple of `w`, 24 to 2,160 buckets |
| `eligible_after` | a multiple of `w`, 0 to `history` |
| `floor` | 0.001 %–10 % |
| `incident` | ≥ T1, ≤ 3650 d |
| `cap` | > 0, with K, M, G or T |
| `trigger_reset` | a non-negative integer |

- **No new `rv_*` option.** Every parameter is in the policy file.
- **The stored policy text** (`encode_policy`) gains these keys only for dynamic pools. With all pools fixed, it is byte-identical to today's.
- **An `8fa1b44` OSD that reads a dynamic policy fails closed,** because it rejects unknown keys (`RVPolicy.cc:269`) [V]. This is safe for a rollback: nothing is released until root edits the file.

## 10. Attacks on the rule

Lengthen-only means that none of these does worse than fixed mode. An attacker who evades the rule faces the fixed windows, and nothing less.

| Attack | Outcome | What it costs the attacker |
|---|---|---|
| **Slow drip** | **Not detected** below 3 % of the image per hour | about 34 h per image, in parallel over all images. With T1 = 1 h, only the last hour or two is recoverable |
| **Baseline poisoning:** raise the median first | Possible, but pointless: to move a 3-day median, more than half of it (36 h) must be poisoned, and poisoning must itself stay under the threshold | at least 1.5 days, about as long as the drip needs to destroy the whole image |
| **Floor inflation:** add data under the victim's prefix | To hide the full destruction of X bytes, live data must reach about 33 X | 33 X of real storage, kept for all of L: **3 days at the default, not 7.** Reported in d10 |
| **Dilution** over many groups | Does not help in `rbd` mode: each image is judged alone. In `pool` mode it works: at 10 images per pool, the simulator's catch rate for full encryption falls to 0.16–0.64 (SIM_REPORT §6.2) | nothing, in `pool` mode |
| **Deliberate triggering** to use up the cap, then the real attack | **Works:** the real attack then gets fixed windows only | destroying `cap` bytes on each OSD, with a warning at the first trigger |
| **Attacking an image younger than L** | **Not detected:** fixed windows only | nothing, but the image holds at most 3 days of new data. Old data cannot be moved into it without destroying the source (§15.2) |
| **Moving PGs** to OSDs that do not know the image | **Works, and is new with eligibility:** the image is not eligible there for L, so a later attack gets fixed windows only | moving both holders of every PG involved, with CRUSH rules or `pg-upmap`: a visible backfill of all of that data. OSDs that already hold a part of the image keep its age |
| **Snapshot purge alone** | Not detected (§3.2) | nothing |

**The plain summary for the paper:** dynamic mode catches destruction that is fast relative to the image's own history. It turns an attack that takes minutes into one that must take more than a day, or must raise an alarm. It is no substitute for a fixed window as long as the detection delay, if the attacker is patient.

**A possible later defence for the cap:** limit each group to a multiple of its live bytes, so that one throwaway image cannot use up the whole cap. I would not build it in this phase.

## 11. The design I intend to build

| Where | Change |
|---|---|
| `os/RVPolicy.{h,cc}` | the keys of §9, validation, `encode_policy`, change log |
| `os/RVGroups.{h,cc}` (new) | group functions, per-group counters, census figures, the rule, trigger records, granted bytes |
| `os/RVReclaim.{h,cc}` | `granted_window` in `compute_expiry`; pool-deletion triggers; ending a pass on a new trigger |
| `osd/OSD.cc`, `rv_reclaim_entry` | evaluate before each pass, the census, its role callback, the warnings |
| `osd/ReplicaVault.cc`, `BlueStore.cc` | pass the object's name, and whether it is a clone, to the counters at the two commit callbacks |
| `store_test.cc` | `RVDynTest.*` |

**This goes beyond the files ground rule 6 expects** (the reclaimer, the counters, the policy parser, the vault code): it also touches the reclaimer's thread in `OSD.cc` and the overwrite commit callback in `BlueStore.cc` (:15692–15711) [V]. Neither can be avoided, because that callback is the only place overwrites are counted. Approval is question 8 in §13.

Nothing changes in peering, the PG log, scrub, backfill, messages or the transaction encoding. On disk there are two new control objects in the vault namespace, which ground rule 3 allows. The reclaimer already skips `rvctl_*` (`RVReclaim.cc:147`) [V], and so does the vault scan.

**Cost per reclaimer pass** (estimates):
- **Evaluation:** one median per group that has counts in the last two buckets. For 1,000 groups, a few milliseconds.
- **Extension:** one name cut and one lookup per vault item, only in dynamic pools. Small next to the `getattrs` and `stat` the scan already does per item (`RVReclaim.cc:151`, :202) [V].
- **The real cost is indirect.** Every pass scans the whole vault, every 60 s. Holding entries for 14 d instead of 1 h makes that scan longer. I will report pass time against vault size. If it is a problem, the fix is to skip items whose expiry is known to be far off, which is not in this design.

**Testing lengthen-only.** `scripts/rcexpiry.py` re-implements the fixed rules independently of the OSD. Run unchanged on a dynamic build, its `early` check is exactly "nothing released before its fixed-mode expiry". Its `late` check needs to learn about triggers.

## 12. Cut order

If time runs short, cut in this order:
1. `group rgw` (leaving `rbd` and `pool`);
2. the early census for new groups (they wait for the daily one);
3. reopening grants when usage falls below the cap (grants then stay closed until root resets);
4. the alert rate limit;
5. `fiemap` in the census, falling back to `stat`. This makes floor inflation cheap, and must be reported if cut.

**Never cut:** lengthen-only, committing a trigger before using it, failing closed on unreadable triggers, the cap, and root-only clearing.

## 13. Decisions for Vlad

| # | Question | My recommendation |
|---|---|---|
| 1 | `retention-window-design.md` is missing | Add it before approving. I will check this design against its three sections and report differences |
| 2 | CephFS grouping by inode (§2.3) | Do not build it; reject it at parse time |
| 3 | Snapshot trims in the signal (§3.2) | Count them, but keep them out of the signal. An attack that only purges snapshots then gets fixed windows |
| 4 | When the rule becomes active (§4.2) | After 3/7 of L (3 days by default), not the full L. *Superseded by §15* |
| 5 | Pool deletion larger than the cap (§6) | Grant the whole pool if below the cap when it happens, and accept the overshoot |
| 6 | Counters and SIGKILL (§3.3) | Accept losing up to 10 s of counts, and word the gate that way |
| 7 | Simulator at E = 10 min (§4.5) | Rerun S5 before quoting its catch rates for this build |
| 8 | Small changes in `OSD.cc` and `BlueStore.cc`, beyond ground rule 6's list (§11) | Approve them: without them, overwrites cannot be counted per image |

## 14. Check against `retention-window-design.md` (2026-12-19)

The "Deletion-driven extension" and "Safety properties" rules hold in this design, and the "Recovery probability model" section needs nothing from it. Four points differ or were missing:

| Point | That document | This design |
|---|---|---|
| **Slow destruction** | a second trigger, on the cumulative destroyed fraction over a longer horizon | **none.** CLAUDE.md asks for rule (b) only. The simulator's rule (a) is this kind of trigger, and it extended 50–100 % of pools that were not attacked (SIM_REPORT §6.1) |
| **Denominator** | the pool's bytes in this OSD's PGs at the start of the horizon | the group's bytes, by census, because the rule is per image |
| **Response** | extend, or freeze the pool | extend only |
| **Availability** | extensions use vault space, and a FULL pool refuses growing writes | the same holds here, and §6 should have said so. `cap` limits it, except for pool deletions, so it must be sized against the OSD's free space |

**One clarification to §4.3:** the census runs every L/7, which was 24 h at L = 7 d and is about 10 h at 3 d. A fixed 24 h would be longer than the whole history in the scaled scenarios. The early census (now only for eligible groups) runs at most once per w.

**One correction to §11:** `rcexpiry.py` can stay unchanged only if it is given the policy without its dynamic keys, because it reads any unknown key as `freeze`.

## 15. Change during Phase 2: eligibility, and L = 3 d (Vlad, 2026-12-19)

**What changed from the approved note:**

| | Approved | Now |
|---|---|---|
| When the rule applies | after 3/7 of L, counted per pool and OSD | after a full L, counted **per group** and OSD |
| L by default | 7 d (168 buckets) | **3 d** (72 buckets) |
| Live-bytes minimum, median | over 7 d | over the same L, 3 d |
| Census by default | every 24 h | every L/7, about 10 h |

**Why.** A new image has a history of zeros. A census that catches it nearly empty would keep its threshold near zero, so normal writes would trigger. The simulator never saw a young image, so it offers no evidence for judging one.

**`DYN_CRITERIA.md` is unchanged, and differs in three places:** "the rule starts after 3/7 of L", "rule active after" in its table, and its default L of 7 d. No pass condition is relaxed. The scenarios keep the table's scaled L of 2.4 h, so an image is eligible 2.4 h after its first census, not after 62 min.

### 15.1 What this does not solve

**An image created long before it is filled** is old when its first data arrives, if an OSD has already seen some data of it (its object map, for example). It can then trigger falsely while it fills. The same holds for a short time at eligibility, if the first census in the window caught a half-filled image. d03 will show how often this matters. [I]

### 15.2 An image's age cannot be reset, and old data cannot become young

The group is the data objects' name prefix, `rbd_data.<id>`. It is written to the image's header at creation (`cls/rbd/cls_rbd.cc:787–817`) [V] and read from there at open (`librbd/image/OpenRequest.cc:263–288`) [V].

| Operation | What it changes | Age | |
|---|---|---|---|
| `rbd rename` | copies `rbd_id.<name>` to the new name, updates `rbd_directory` with the **same ID**, removes the old name object (`librbd/operation/RenameRequest.cc:169–247`) | kept | [V] |
| `rbd trash mv` | adds the ID to `rbd_trash`, removes `rbd_id.<name>` and the directory entry (`librbd/trash/MoveRequest.cc:33`, :65, :90) | kept | [V] |
| `rbd trash restore` | recreates `rbd_id.<name>` with the **same ID**, and the directory entry (`librbd/api/Trash.cc:720`, :730) | kept | [V] |

| Copying operation | New image | What happens to the source | |
|---|---|---|---|
| `rbd deep cp` (a clone) | a generated ID (`librbd/api/Image.cc:632`); otherwise an empty one, which `create` replaces with a generated one (`librbd/internal.cc:617–620`) | nothing. Removing it is a separate `rbd rm` | [V] |
| `rbd migration` | a generated ID (`librbd/api/Migration.cc:498`, :575) | `prepare` moves it to the trash (:1406), ID unchanged; `commit` removes its data with `RemoveRequest` (:1149, :2037) | [V] |
| clone, then flatten | a generated ID (`librbd/internal.cc:780`) | flatten writes the parent's data into the child's objects with `copyup`, a plain write (`cls/rbd/cls_rbd.cc:2701–2708`). The parent stays | [V] |

So the old data is destroyed only by deleting the source's own objects, under its own names, which counts in its own group with its own age. RADOS has no operation that renames a client's object (§2.2).

**Consequence:** after a legitimate migration, the live data is in a young image. For L it has fixed windows only. The source's removal should trigger, so the state at the migration is kept for W_inc. d11 tests this.

### 15.3 Scenarios

- **Aging (d01, d02, d05, d07):** every image that must trigger is aged past the scaled L first. Each scenario prints the age of every image at the attack, from the OSDs' stored start times.
- **d03** also creates images during the run: create, install-like writes, then normal replay. It runs twice, with `eligible_after` = L and = 0, and reports false triggers on young and on old images separately. Report only.
- **d10** adds floor inflation: hold an inflated size for one L, then encrypt at several rates. Reported next to d04's drip. Report only.
- **d11 (new, report only):** deep-copy an eligible image, and migrate another. Encrypt the copy, then remove the source. Expected: the source's group triggers, the copy's does not.

### 15.4 As built in step 4, beyond §§5 and 6

- **The overflow group's trigger covers the whole pool,** because the images in it cannot be told apart. The cap limits it.
- **An object in no image** (`rbd_directory`) is extended with any trigger of the pool.
- **A trigger that fires while the pool is at its cap** is stored and active, but grants nothing until usage falls below 90 %. It then covers only new entries.
- **Pool-deletion triggers** ignore the cap, do not depend on the counters, and reach back L before the oldest retired collection.
- **A bucket counts toward the cap as a whole** if any of it was granted, so the cap is reached slightly early, never late.
- **Counts of granted buckets are kept until they expire.** Changing `w` loses them, so the cap then counts too little until those entries expire.
- If the policy file is invalid, the rule still runs, with the last valid policy. Nothing is released meanwhile, as today.
