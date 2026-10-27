# PG-level destruction — design (Phase 2, reading only)

Pinned tree: `/data/ceph/src` on node5, branch `replicavault-zc`, `33b89ae` (v19.2.3 + `ceph-patch/zc/`). Paths are under `src/`. **verified** = I read the code at that line; **inferred** = reasoning, not read. Nothing here is implemented. Written 2026-10-22.

---

## 1. Hook points: every way an OSD destroys a PG's objects

There are **two loops** that remove a PG's objects, and five ways to reach them.

**Loop A: `PG::do_delete_work`** (`osd/PG.cc:2675–2800`, verified). Lists up to `min(get_ideal_list_max()=64, osd_target_transaction_size=30)` = **30 objects per transaction** (`PG.cc:2714–2723`; `os/ObjectStore.h:408`; `common/options/global.yaml.in:3323–3326`, verified). For each one it calls `snap_mapper.remove_oid` and `t.remove(coll, oid)` (`PG.cc:2750–2764`), and re-queues itself from the commit callback (`C_DeleteMore`, `:2664–2673, 2768–2769`). When the list is empty it removes the PG log and info and then the collection (`:2779–2783`). It skips the pgmeta object, which goes with the collection (`:2751`), and **removes clones and temp objects like any other object**. `osd_delete_sleep*` throttles it only under wpq; the default scheduler is mClock, which ignores the sleep (`common/options/osd.yaml.in:988–1003, 1509–1525`, verified).

Entry: `PeeringState::Deleting::react(DeleteSome)` (`osd/PeeringState.cc:6746–6755`, verified). On entering `Deleting` it rolls the PG log forward, sets `last_backfill` to empty and calls `on_removal` (`:6724–6744`); `PrimaryLogPG::on_removal` shuts the PG down and queues the first `DeleteSome` (`osd/PrimaryLogPG.cc:12893–12902`, verified). `ToDelete` / `WaitDeleteReserved` take a local background-I/O reservation first (`PeeringState.cc:6662–6721`).

How a PG gets to `DeleteStart → ToDelete`:

| # | Trigger | Path | Loop |
|---|---|---|---|
| 1 | **Pool deletion** (`ceph osd pool rm`) | The new map has no pool → peering restarts (`should_restart_peering` → `Reset`, `PeeringState.cc:4694–4704`, verified) → `Stray` constructor: `!have_pg_pool` → `post_event(DeleteStart())` (`:6566–6568`, verified) | A |
| 2 | **Size reduction** (`ceph osd pool set size N`) | Extra shards become strays. The primary, once clean, calls `purge_strays` and sends `MOSDPGRemove` to every *up* stray (`PeeringState.cc:241–278`, verified) → `OSD::handle_fast_pg_remove` → `DeleteStart` (`osd/OSD.cc:9360–9376`, verified) | A |
| 3 | **Stray removal after a remap** (out, CRUSH change, upmap, pg-temp, `pgp_num`) | Same as 2 | A |
| 4 | **OSD down during pool deletion, booting afterwards** | see below | A (normally), or B |
| 5 | **Boot-time cleanup in `OSD::load_pgs`** | see below | B |

**Loop B: `OSD::recursive_remove_collection`** (`OSD.cc:5068–5110`, verified). Same pattern (30 per transaction, `snap_mapper.remove_oid` + `t.remove`, then `remove_collection`), but it runs **before any PG object exists**, under no PG lock and with no peering state. It is called from `load_pgs` in four cases (`OSD.cc:5297–5364`, verified):

- a **temp collection** (`is_temp`, `:5301`): temp objects only, not user data;
- a PG collection with the **`_remove` flag** in its pgmeta omap (`:5302`; `PG::_has_removal_flag`, `PG.cc:969–983`). Nothing in the v19.2.3 OSD sets this flag; the only writer is `ceph-objectstore-tool` (`tools/ceph_objectstore_tool.cc:538, 2069`, verified). That needs host access, which is out of scope;
- **`_make_pg` returns null** (`:5345–5347`): the pool is gone from the map the PG was last at **and** there is no final-pool-info tombstone in meta (`_make_pg`, `OSD.cc:5131–5140`, verified);
- **`pg->dne()`** (`:5358–5363`): `info.history.epoch_created == 0` (`osd/osd_types.h:3048`), a PG that never got past creation.

Also at boot, `OSD::clear_temp_objects` removes temp objects from every PG collection (`OSD.cc:5011–5066`, verified). Those are not user data.

**Q: an OSD that was down while its pool was deleted, and starts afterwards.** (verified unless marked)

1. `load_pgs` reads the PG's last epoch and instantiates the PG with the map of that epoch, in which the pool still exists (`OSD.cc:5315–5341`). So the PG loads normally.
2. As the OSD consumes the maps it missed, `handle_osd_map` writes a tombstone with the pool's final `pg_pool_t`, **name** and EC profile into meta for every pool that disappears between consecutive maps (`OSD.cc:8320–8338`). The OSD needs the previous map for that: on its first start ever it has none (`:8313–8316`).
3. `advance_pg` walks the PG through the new maps (`OSD.cc:8779–8807`). At the epoch where the pool disappears, peering restarts and the PG reaches `Stray` → `DeleteStart`, i.e. **Loop A** (inferred from 1–2 and `PeeringState.cc:6566–6568`; to be confirmed by g02 with the OSD log).
4. **Loop B instead**, when the OSD restarts *before* step 3 completes and the map of the PG's epoch is no longer available: if the pool is gone and the map is missing, `load_pgs` **skips** the PG and leaves it on disk ("bug 10617", `OSD.cc:5324–5333`); that destroys nothing. If the map is there but the tombstone is not, `_make_pg` returns null and `recursive_remove_collection` destroys the PG (`:5345–5347`). I could not find a normal sequence that leads to "map present, tombstone absent" (the tombstone is written in the same transaction that stores the map, `:8338`; inferred). It is a corner case, but Loop B needs a hook too, or it is an unretained path.

**Conclusion:** one hook in `do_delete_work` covers paths 1–4. A second hook in `recursive_remove_collection` covers the boot-time corner cases. The `_remove` flag needs host access, temp collections hold no user data, and `dne` PGs were never populated. **Recommendation: hook both loops, and skip temp objects and the pgmeta object in both.**

Not PG-level, but found while reading: `ceph pg <pgid> mark_unfound_lost delete` and `osd force-create-pg` are attacker-reachable and destroy data through other paths. I add them to the destructive-path inventory for the command-surface audit (out of scope here). The first goes through log entries (inferred). For the second, `OSDMonitor.cc:14267–14308` (verified) only marks the PG for re-creation; what it does to an OSD that still holds the old PG is **not verified**.

---

## 2. Which removals destroy data that exists nowhere else?

**Pool deletion: every copy.** All holders run Loop A independently. There is no "elsewhere". Guards: `mon_allow_pool_delete` (default false, `global.yaml.in:1606–1611`; checked at `mon/OSDMonitor.cc:14767`) and the pool's `nodelete` flag. Both are config and pool settings that the in-scope attacker can change (proposal §3.1). `mon_fake_pool_delete` (default false, `global.yaml.in:1615–1619`) makes the monitor rename the pool instead of deleting it (`OSDMonitor.cc:14921–14928`, verified). That is a soft-delete Ceph already has, but the attacker can turn it off with `ceph config set`. **Needs retention. Top priority.**

**Size reduction: on its own, only redundancy is lost.** `purge_strays` runs only after the PG is clean (inferred from where it is called; not traced). The removed shards hold nothing the acting set lacks. Combinations that matter:
- *size → 1, then destroy the last holder from the command surface.* `ceph osd destroy` / `purge` / `lost` change the map but **do not erase the disk**; zapping the device needs the orchestrator or the host (out of scope, proposal §3.1). The defender can still export the PG from the device with `ceph-objectstore-tool`. Not a destruction path, but it is a "find it on a destroyed OSD" recovery, outside the vault.
- *size → 1 (needs `mon_allow_pool_size_one`, `OSDMonitor.cc:8440`, verified; attacker-settable), then make the single holder X purge its own copy.* For that, peering must declare some other OSD's copy authoritative and treat X as a stray. Candidates: `osd lost` plus `force-create-pg`, or `mark_unfound_lost`. I have **not verified** that any of these sequences makes X run Loop A on data that exists nowhere else. **Inferred: plausible.** This is the case where stray retention buys something. g06 must test it on vanilla first.
- *size → 1 plus pool deletion.* Pool deletion alone already destroys everything; size reduction adds nothing.

**Stray removal after a remap: in the normal case, the data is already on the new acting set.** The primary purges strays only after recovery and backfill (inferred, as above), so retaining them costs capacity and protects nothing. Two exceptions:
- **The F1 / c03 case.** A retainer that crashed mid-delete returns after its PGs moved, and is purged as a stray (proposal §4.2, failure 3). Its stray copy holds the **pre-delete** bytes of the deletes it missed. F1 (the primary also vaults) already covers these. Stray retention would add a third copy, plus every live object in the stray.
- **The attack sequences above** (force-create / lost), if they work.

**Recommendation for v1:**
1. **Pool deletion: retain, on every path (Loop A and Loop B).**
2. **Stray removal and size reduction: retain as well, with the *short* window** (proposal §4.4).
   - Cost: every rebalance would otherwise pin a full copy of each moved PG for the long window. On a 6-OSD cluster, marking one OSD out moves about 1/6 of the data, so a long window would hold up to 1/6 of the cluster's data again in vaults. That is also a cheap capacity-exhaustion lever for the attacker (`ceph osd out` / `in` in a loop).
   - Why still retain: a short window covers the force-create / lost sequences only if detection is fast. So whether stray retention is needed at all in v1 depends on g06 (vanilla) showing that those sequences really destroy the only copy. **Decision for Vlad.** If g06 shows they don't, drop stray and size-reduction retention from v1 and say so in §3.3.
3. Size reduction is just stray removal (path 2 = path 3 at the OSD), so one rule covers both. The OSD cannot tell them apart in `do_delete_work`. It does know `!have_pg_pool` → pool deletion, everything else → stray (inferred from the `Stray` constructor check).

---

## 3. Which OSDs retain on pool deletion

**Can an OSD work out its role in the PG's last interval?** Not reliably from persisted state.
- `PastIntervals` is stored in the compact form: each interval keeps `first`, `last` and the acting set as an **unordered `set<pg_shard_t>`**, with **no primary and no order** (`compact_interval_t`, `osd/osd_types.cc:3836–3839`, verified). It also keeps only intervals that may have gone read-write, and only since `last_epoch_clean`. The retainer rule ("rank 1 of the acting set ordered primary-first", `ReplicaVault.cc:80–94`) needs order and primary, so it cannot be evaluated from `past_intervals`.
- `info.stats.acting` / `acting_primary` (persisted in `pg_info_t`) are **overwritten** with the new, empty acting set in `start_peering_interval` at the deletion epoch (`PeeringState.cc:589–595`, verified), before `Deleting` marks the info dirty (`:6741`).
- The OSD *does* have the old acting set and primary **in memory** at that moment (`oldacting`, `old_acting_primary`, `PeeringState.cc:567–580`, verified), and the previous map is passed in as `lastmap` (`handle_advance_map`). But:
  - an OSD that restarts mid-deletion has lost them;
  - an OSD that was down during the deletion (path 4) sees a different "last interval": one in which it was not in the acting set at all;
  - persisting the role would need a new pgmeta key. That is not a RocksDB prefix or encoding change, but it is new on-disk state.
- An alternative is to evaluate `retainer_osd` on the last map that had the pool. The epoch is known (`pg_num_history.log_pool_delete`, `OSD.cc:8322`), but the OSD trims old maps, so that map may be gone by the time a slow or restarted deletion runs (inferred).

**Comparison:**

| Rule | Capacity | Robustness |
|---|---|---|
| primary + retainer of the last interval | 2 copies | Needs role information that is in memory only. Wrong after a restart mid-deletion or for an OSD that was down; fails open (no entry) unless it defaults to "retain". |
| **every holder** | **size copies (3× at size 3)**, zero-copy so I/O stays small | Needs no history. Also covers a down OSD (path 4), Loop B, and strays that hold pre-delete bytes. |

**Recommendation: every holder retains on pool deletion.**
- Capacity cost: one extra copy of the deleted pool, for the window.
- If that is too much, combine it with asymmetric windows (§4.4): every holder retains, the long window goes to holders that can show they were primary or retainer from the in-memory `oldacting` when it is available, and everything else gets the short window. If the role is unknown, it defaults to the long window. That keeps "fail safe" and recovers most of the capacity.
- I would build "every holder, one window" first and add the asymmetric part with the reclaimer, which is out of scope this phase.

---

## 4. Shared blobs inside a deleted PG

Inside a PG, heads and clones share blobs. The per-object move refuses an object with any shared blob (`_onode_blobs_unshared`, `os/bluestore/BlueStore.cc:18360–18374`; `-EXDEV` at `:18539`, verified). C2 found that sharing persists after snap trim, and k02 measured it (`notes/pgd/checks.md`): on a 1 GiB RBD image with 4 snapshots, purged and trimmed before removal, **100 % of vault entries were copies at 25 % overwrite and 98.8 % at 2 %**; 0 % with no snapshots. So in any pool that has ever had snapshots, nearly every object is shared at deletion.

**(a) Per-object copy fallback.**
- **Cost:** a full read and write of each shared object's **logical** bytes, *per object*. A head and k clones that share most extents get copied k+1 times, so the physical bytes written can be several times the PG's allocated bytes (inferred). It runs synchronously in `do_delete_work`, so a large snapshot pool's deletion becomes I/O-bound.
- **Measured (k02, object deletes, Debug build, HDD, 2 holders):** `rbd rm` of a 1 GiB image took 1 s on vanilla, 0 s on zc without snapshots (rename), and **57–141 s on zc after snapshots** (copy). Script timing has 1 s resolution, so the ratios to vanilla ("57–141×" below) are approximate. With every holder retaining (§3) at size 3 the copy volume is 1.5× that. Pool deletion of a snapshot pool under (a) is therefore bounded by disk bandwidth over (logical bytes × holders), roughly two orders of magnitude slower than vanilla on this node (inferred from k02; g04/g05 measure it).
- **Allocator rebuild and fsck risk: none new.** Copies are ordinary unshared objects in meta, the same path the `zccopy` build ran in z01 (5/5) and z06. When the source is then removed, the shared blob's references drop normally.

**(b) Move a whole clone family together.**
- `Collection::split_cache` re-homes onodes **and their shared blobs** between collections: each blob's `SharedBlob` moves from the source collection's `shared_blob_set` to the destination's (`BlueStore.cc:5126–5230`, re-home at `:5185–5198`, verified). It relies on all onodes of a family having the same hash, so they go to the same child PG (inferred: the clones share the head's name and hash).
- The persistent shared-blob record is keyed by `sbid` only (`get_shared_blob_key`, `:338–342`, verified), so it needs **no rekeying** when its users move to meta.
- So a family move is feasible: move every onode that references the shared blob, in one txc, and re-home the `SharedBlob` as `split_cache` does. The zc `move_onode_to` already contains the per-onode half of `split_cache` (`notes/zc/phase2.md`).
- Risks:
  - **fsck crashes on a split family.** Deep and regular fsck `ceph_assert` that every onode referencing a shared blob has the same logical pool (`BlueStore.cc:9967–9969`, verified). A family left half in the PG and half in meta (pool −1) does not produce an fsck *error*; fsck **aborts**. So the family move must be all-or-nothing, in one txc, and the family must be complete. A family can straddle a 30-object `do_delete_work` batch, so the batch boundary must be moved to the end of a family.
  - **statfs:** fsck charges a shared blob's allocated space to the pool recorded in `sbi.pool_id` (`:11138–11140`, verified). The move's two-pool statfs delta must move the shared blob's allocation to meta exactly once, not once per member.
  - **Allocator rebuild:** it walks `PREFIX_SHARED_BLOB` independently of collections (`read_allocation_from_onodes`, `:20522` onward, verified that it iterates shared-blob keys). Low risk.
  - **Family discovery:** "every onode that references this `sbid`" is not indexed. The design would rely on "same name and hash = same family". Within one PG that holds for snapshot clones (inferred). Any other way of sharing blobs across objects within a PG (an object-class `clone_range`?) would break the assumption and land in the fsck abort above. **Not verified.**
  - BlueStore change: about the size of zc Phase 2. Rule 4 allows PG-removal changes, but this is a BlueStore change beyond `can_move_to_collection`. **Ask Vlad.**

**(c) Retire the whole collection** (proposal §4.5 fallback).
- O(1) per PG: record the collection as retired in meta, skip Loop A, and leave the objects in place. Shared blobs need no special handling.
- BlueStore risk: **none**. It stays an ordinary collection to fsck and to the allocator rebuild.
- OSD risk: every enumeration of collections must learn to skip it:
  - `load_pgs` (`OSD.cc:5297–5376`), or it re-instantiates a zombie PG from the tombstone and deletes it;
  - `clear_temp_objects` (`:5011–5066`);
  - `ceph-objectstore-tool --op list-pgs` (inferred).
- **It does not work for stray removal or size reduction.** The pool still exists, and the same `spg_t` can be mapped to this OSD again later, which would need `create_collection` for a collection that already exists. BlueStore has no collection rename (inferred: only split/merge exist).
- Restore is per PG; individual objects are readable only through `ceph-objectstore-tool`.

**Recommendation for v1: (a), the per-object move with the copy fallback, on all paths — with the cost caveat k02 established.**
- It reuses the tested zc path, and its allocator and fsck behaviour is already covered by z01/z06. It is the only option that is correct on every path (pool deletion, stray, Loop B) with no new BlueStore logic.
- The cost: k02 says snapshot pools are ~100 % copy, and copy deletes ran 57–141× slower than vanilla. A protected deletion of a large snapshot pool will take hours where vanilla takes minutes, and holds a full extra physical copy per holder during the copy (the source is freed only after). That is acceptable for correctness in v1, but not something to hide: the paper must state it, and g04/g05 measure it.
- If Vlad finds that unacceptable for v1, the cheapest way out is (c) **for pool deletion only** (O(1), no BlueStore risk, but a new on-OSD "retired collection" state that `load_pgs` and `clear_temp_objects` must skip, and per-PG rather than per-object restore). (b) is the efficient general answer but carries the fsck-abort risk; I would leave it until the §4.8 sole-owner work, which needs similar shared-blob handling anyway. **Decision for Vlad.**

---

## 5. Cost

**Per object** (inferred from the code; g05 measures):
- vanilla `_do_remove` (`BlueStore.cc:17708–17738`, verified):
  - truncate to 0: releases every extent, plus shared-blob reference updates if any;
  - omap clear: one `rm_range_keys` plus the tail;
  - `rmkey` of the onode and each extent-shard key.

  With allocation-from-file (our DB on SSD) the release is in-memory only.
- move (`_move_to_collection`, `notes/zc/phase2.md` steps 1–11):
  - `rmkey` of the old onode and shard keys, and a write of the new onode under the meta key (re-encoded extent map, plus the rv.* attributes, about 13 xattrs and roughly 0.3–0.5 KB);
  - per omap key: one read, one delete (range) and one `set`;
  - no allocator work;
  - plus the `snap_mapper.remove_oid` vanilla already does.
- **Extra work per object:** one onode write (about 0.5–3 KB: larger for objects with many blobs; 4 MiB = 64 blobs at the 64 KiB HDD blob size, `global.yaml.in:4718–4721`). **Per omap key:** one read plus one write, where vanilla does a single range delete. z05 measured the object-delete equivalent: +16–24% latency at 2,000 keys, +37–53% at 20,000, none at 100.
- **Transaction size:** 30 moves per transaction with large omaps make large RocksDB batches. The hook should bound a batch by omap keys as well as by objects (inferred).

**Deleting a 1M-object pool, against vanilla (estimate):**
- **Wall time:** for objects with little or no omap, the move does about the same number of key operations as vanilla's remove, but writes the onode instead of deleting it and does no allocator release. The object-delete results (rename latency at vanilla level, `ZC_REPORT.md` Phase 6) suggest **within about 1.0–1.5× of vanilla**. Omap-heavy pools cost more (z05 ratios). Shared objects pay the copy at disk bandwidth (§4a); k02 measured 57–141× vanilla for object deletes of a snapshotted RBD image, and snapshot pools are ~100 % shared. **Inferred for pool deletion.** g04/g05 measure it on a release build.
- **RocksDB growth:**
  - Vanilla shrinks RocksDB (deletes, then compaction). The vault keeps each object's onode and omap.
  - At about 1–3 KB per object, plus its omap bytes, that is **about 1–3 GB of retained metadata per holder per million objects**.
  - With "every holder" at size 3, about 3–9 GB across the cluster, spread over the OSDs that held the pool; on our 6 OSDs, roughly 0.5–1.5 GB each.
  - It lives in the DB device (SSD here). A 1 GiB DB file per OSD (vstart) would spill over to the slow device or fill. **g05 must size the DB for this**, and the paper should state the DB headroom needed (inferred).

---

## 6. Naming and restore

- **Pool ids are never reused.**
  - New ids come from `++new_pool_max` (`mon/OSDMonitor.cc:8212–8214`, verified).
  - Removing a pool only adds it to `old_pools` (`:14931`, verified).
  - `pool_max` is "the largest pool num, ever" (`osd/OSDMap.h:541`, verified) and is never decreased (decode even repairs it upwards, `OSDMap.cc:3452–3455`, verified).

  So `(pool id, pgid, oid, nspace, key, version)` stays unambiguous after deletion.
- **Record the pool name too: yes.** It is available on every path without the map:
  - from the PG's `PGPool`, built from the map or from the tombstone (`OSD.cc:5124–5152`, verified; the tombstone stores the name, `:8330–8331`);
  - and in Loop B from the tombstone directly.

  Proposed new attributes, all ordinary xattrs on the vault onode (no format change):
  - `rv.pool_name`;
  - `rv.reason` = `pool_delete` | `stray`;
  - `rv.path=pgremove`;
  - `rv.snap` (`hobj.snap`; clones have the same name as the head);
  - `rv.epoch` (the map epoch at removal).
- **Naming of entries.** The vault name has no snap field (`vault_name`, `ReplicaVault.cc:47–54`). Head and clones of one object differ only by version and nanoseconds. Add the snap id to the name for `pgremove` entries; it is still digits and hex, still free of `osdmap.`. `vault-inspect.sh` and `vault-scan.py` must parse the new field.
- **Restore when the pool no longer exists:**
  - into a **new pool**, as new objects: same oid, namespace and locator; data, xattrs (minus `_`, `snapset` and the `rv.*` attributes) and omap header and keys, as z04 does today;
  - clones are restored as separate objects (for example `<oid>@<snapid>`), with the snapset kept as an attribute for reference. librados cannot re-create a clone of an arbitrary snap id, so snapshots cannot be restored as snapshots (inferred);
  - the restore tool selects by `rv.pool` or `rv.pool_name`, plus `rv.reason`.

---

## 7. Operational consequence: space is not freed until the window expires

- A renamed entry's bytes move from the PG's pool to the meta pool in BlueStore's per-pool statfs. The OSD's total `allocated` / `available` is unchanged by the move (`notes/zc/phase2.md`, `_txc_update_store_statfs`).
- **OSD fullness:** the OSD reports its fullness from `statfs` (`total`, `available`, `get_used_raw()`, `OSD.cc:994–996`, verified). Vault bytes therefore count toward `%USE` in `ceph osd df`, toward nearfull/backfillfull/full, and toward `RAW USED` in `ceph df`. They also reduce every pool's `MAX AVAIL`.
- **Per-pool stats:** an OSD reports per-pool statfs only for pools it has PGs in (`OSD::collect_pg_stats`, `OSD.cc:7790–7815`, verified). The meta pool (−1) is never among them. So vault bytes appear under **no pool's STORED/USED**, and after a pool deletion the deleted pool simply disappears from `ceph df`.

**For the paper:**

> After a protected pool deletion, the pool disappears from `ceph df`, but its space is not returned: the retained bytes stay allocated on every OSD that held the pool and count toward each OSD's raw usage and full ratios, without appearing under any pool. An operator who deletes a pool to free space must therefore wait for the retention window to expire (or have the defender release it), and capacity planning has to budget the largest pool that might be deleted within one window.

---

## 8. Interaction with the existing object-delete hooks

- **PG removal with in-flight deletes.**
  - Loop A starts only after the PG leaves the active states: `Stray` / `ToDelete`, and `on_removal` calls `on_shutdown` (`PrimaryLogPG.cc:12893–12902`).
  - Repop transactions already queued on the PG's collection handle are ordered before the removal transactions on the same sequencer (`queue_transaction(ch, …)` at `PG.cc:2783`; inferred from BlueStore's per-collection ordering).
  - An object a repop already renamed into the vault is gone from the collection, so Loop A does not list it and does not vault it twice.
  - An object whose delete was staged as a **copy** is removed by the PG transaction, which commits before the removal batch; it is not listed either.
  - **No double entries, no gap (inferred).** g03 (kills mid-deletion) and g01 with concurrent deletes should test it.
- **Recovery deletes.** These run only in an active primary (`remove_missing_object`) or on replicas through recovery, not in a PG that is being deleted. No interaction (inferred).
- **The c03 situation.** A retainer that missed deletes is purged as a stray: Loop A runs on it with the old objects still present.
  - With stray retention (§2), those objects are vaulted under `rv.reason=stray`. That gives a third entry for the deletes F1 already covers, and makes the "57 deletes primary-only" in zc c03s two-entry again.
  - Without stray retention, behaviour is unchanged.
- **The object-delete hook does not fire in Loop A.** `deleted_heads` looks for `OP_REMOVE` plus a DELETE log entry or a whiteout (`ReplicaVault.cc:96–176`). `do_delete_work` makes no log entries, and it never goes through `ReplicatedBackend::submit_transaction` or `do_repop` (verified that `do_delete_work` builds its own transaction, `PG.cc:2748–2783`). The two hooks are disjoint.
- **Snap mapper.** Loop A and Loop B both call `snap_mapper.remove_oid` before `t.remove`. A move must keep that call, or the SnapMapper keeps keys for objects that are gone (inferred: vanilla behaviour must be preserved).
- **Merge race.** If `try_finish_pg_delete` loses a race with a merge, the PG is re-instantiated after its collection was removed (`PG.cc:2787–2794`). Vault entries made by then are already in meta, so this is harmless (inferred).

---

## Recommended design for version 1

| | v1 |
|---|---|
| **Paths** | Pool deletion: retain, in **Loop A** (`do_delete_work`) **and Loop B** (`recursive_remove_collection`). Stray removal / size reduction: retain in Loop A with `rv.reason=stray`, **short window**, *conditional on g06 showing that an attacker can make a stray removal destroy the only copy* (decision for Vlad). |
| **OSDs** | **Every OSD holding the PG.** No interval history needed. The capacity cost is one extra copy at size 3, recovered later by asymmetric windows with the reclaimer. |
| **Objects** | Heads, clones and snapdirs; not temp objects, not the pgmeta object. |
| **Shared blobs** | Per-object move, **copy fallback** (option a). k02: snapshot pools are ~100 % copy, at 57–141× vanilla delete time. Measure in g04. Retiring the collection (c) for pool deletion only, if that cost is unacceptable (decision for Vlad). |
| **Naming** | Add the snap id to the name; new xattrs `rv.pool_name`, `rv.reason`, `rv.snap`, `rv.epoch`; `path=pgremove`. No format change. |
| **Batching** | Keep 30 objects per transaction, and also cap by omap keys. Keep `snap_mapper.remove_oid`. |
| **Expected cost** | Unshared objects: about 1.0–1.5× vanilla deletion wall time, about 1–3 KB of retained RocksDB metadata per object per holder (plus omap), no data I/O (inferred). Shared objects (any pool that ever had snapshots): copy at disk bandwidth, ~two orders of magnitude over vanilla (k02 object deletes: 57–141×). g04/g05 measure. |
| **C3** | No change (see below). |

**C3 fix proposal** (from `notes/pgd/checks.md`):
- Pool id 0 can exist only on clusters first created by Jewel or earlier and upgraded.
- Vault omap keys under pool 0 then inflate pool 0's omap estimate in `ceph df`. Vanilla already does the same with the SnapMapper and purged-snaps omap of the meta collection.
- **Recommendation: no change.** Measure vault capacity with vault-specific counters.
- The alternative, encoding −1 for vault onodes in `calc_omap_*`, is accepted by fsck and needs no format change. But it introduces a key-layout rule vanilla tools don't know: they would see vault omap as empty. Not recommended.

### Points for Vlad

1. Stray / size-reduction retention in v1, or pool deletion only (§2): it depends on g06's vanilla attack test.
2. Every-holder retention (§3): 3× capacity at size 3 until asymmetric windows exist.
3. Option (a) now, (c) as the fallback for pool deletion, (b) deferred (§4). k02 makes this a real choice: with (a), deleting a pool that ever had snapshots copies nearly every object on every holder.
4. Loop B hook (§1): it adds a second, PG-less hook point in `OSD.cc`. CLAUDE.md rule 4 allows boot-time removal paths.
5. DB headroom for g05 (§5): the vstart DB is 1 GiB per OSD; 100k objects should fit, 1M will not.

## Addendum (2026-10-27): retired-collection bookkeeping

Findings from code reading before the session stopped. **Re-verified
2026-10-27** against `33b89ae` (`/data/ceph/src` on node5): every line number
below is correct as written.

- `OSD::init` aborts the OSD if a PG collection of a deleted pool has no
  final-pool-info tombstone (`OSD.cc:3852–3868`). Retired collections
  therefore depend on keeping the tombstone. Nothing in the OSD ever removes
  it, so keeping it needs no change.
- `clear_info_log` removes the whole pgmeta object (`PGLog.cc:194–199`). A
  retire marker in pgmeta's omap means keeping pgmeta, with the PG's info and
  log. Alternative: put the marker in a meta object, and let pgmeta go.
- Only three OSD sites enumerate collections: `init`, `clear_temp_objects`
  and `load_pgs`. All three must skip retired collections.
- SnapMapper keys of a deleted pool are never cleaned up otherwise:
  `scrub_purged_snaps` skips them as "pool dne" (`OSD.cc:7357–7361`). So
  retiring must still call `snap_mapper.remove_oid` per object, as vanilla
  does. That is metadata only, but it is per object.

Re-verification details (2026-10-27, all **verified**):

- `OSD::init`: the block runs from the comment at `OSD.cc:3852` to
  `ceph_abort()` at `:3868`; it is the first `list_collections` caller (`:3855`).
- The tombstone (`make_final_pool_info_oid`) is written only at `OSD.cc:8327`
  (`handle_osd_map`, in the same transaction as the map) and read at `:3861`
  (`init`) and `:5133` (`_make_pg`). No code in `src/osd/` removes it.
- `list_collections` is called in `src/osd/` only at `OSD.cc:3855` (`init`),
  `:5015` (`clear_temp_objects`) and `:5291` (`load_pgs`).
- `pg_num_history` is not touched by PG deletion: the pool's deletion is
  logged when the map is consumed (`OSD.cc:8322`), and the history is pruned
  with the oldest map (`:8294`). Retirement needs nothing there.
- `OSD::try_finish_pg_delete` (`OSD.cc:5208–5240`) only detaches the PG from
  its shard slot (it fails if the slot waits for a merge), un-primes split
  children and adjusts the PG counters. It touches nothing on disk.
- A retired pgid cannot be re-created by a late peering message. With no PG
  in the slot, a peering event creates one only if
  `osdmap->is_up_acting_osd_shard(token, whoami)` holds on the shard's
  current map (`OSD.cc:11150–11166`). That map is never older than the PG's,
  and the pool is gone from it. Mon creates also check the pool
  (`:5394–5398`). Vanilla relies on the same guard after it removes the
  collection.
- The PG log reader skips every pgmeta omap key that starts with `_`
  (`PGLog.h:1451–1453`; also `PGLog.cc:779, 927, 1096`). That is how the
  existing `_remove` flag (`PG.cc:969–983`) coexists with the log.

## Decision (2026-10-27): the retire marker lives in pgmeta's omap

The marker is the omap key **`_rv_retired`** on the PG's pgmeta object. Its
value is plain text, one `key=value` per line: `pool`, `pool_name` (hex),
`pgid`, `epoch` (the PG's map epoch at retirement), `reason=pool_delete`,
`path=pgremove`, `loop=A|B`, `trigger` (Loop B only), `osd`, `retired_at`
(the OSD clock) and `objects`. This is ordinary pgmeta omap: no new prefix, no
new encoding, nothing BlueStore interprets.

Why pgmeta omap, not a meta object:

1. **Precedent.** `load_pgs` already reads a pgmeta omap flag per collection,
   `_remove`, through `PG::_has_removal_flag` (`PG.cc:969–983`,
   `OSD.cc:5301–5302`). `is_retired` is the same read with a different key.
2. **Same object, same transaction, same sequencer.** In Loop A the marker
   goes into the final transaction of `do_delete_work`, which is queued on
   the PG's own collection handle (`PG.cc:2783`). No transaction spans
   collections, and the marker is never written ahead of or behind the
   collection it describes.
3. **No dangling state.** If a retired collection is ever removed (a vanilla
   OSD after a downgrade, `ceph-objectstore-tool --op remove`), its marker
   goes with it. A meta object would outlive it, and every reader would have
   to cross-check the two.
4. **What it costs: pgmeta stays.** `clear_info_log` is skipped, so the PG's
   info, past intervals and rolled-forward log stay on disk. They are small
   (bounded by `osd_max_pg_log_entries`), and they are useful: they record
   `last_update`, the history and the last interval of the deleted PG. Nothing
   reads them while the collection is retired, because all three
   enumerations skip it before `peek_map_epoch`.

The meta-object alternative only buys the removal of pgmeta, and it costs a
second place to keep consistent. Not chosen.

**When the marker is written.** In Loop A, only in the final transaction,
after every batch has run `snap_mapper.remove_oid`. A crash before that
leaves an unmarked collection with all its objects. On restart, `load_pgs`
instantiates the PG from the tombstone and Loop A runs again from the start
(`remove_oid` tolerates `-ENOENT`). A crash after it leaves a retired
collection that every enumeration skips. No object is removed at any point,
so no crash point loses data.

**Loop A, `PG::do_delete_work`.** Retire iff `!get_osdmap()->have_pg_pool(pool)`
(pool deletion; ids are never reused, §6). Otherwise vanilla (strays and size
reduction; pending g06). In retire mode:
- batches are listed and `snap_mapper.remove_oid` is called as before, but
  `t.remove` is not;
- the "list once more from the beginning" check is skipped, because the
  objects are still there;
- the final transaction writes `_rv_retired` instead of `clear_info_log` +
  `remove_collection`;
- then `try_finish_pg_delete` runs as in vanilla. If it loses the merge race
  (not expected for a deleted pool), the marker is removed again and the PG
  stays in `Deleting`, as vanilla's PG does. Vanilla re-creates the
  collection at that point; retire never removed it.

**Loop B, `OSD::recursive_remove_collection`.** `load_pgs` passes retire
information when the collection is a PG collection (not temp) and its pool is
not in the current map. That covers the `_remove` flag, `_make_pg` returning
null (no tombstone) and `dne`. The loop runs `remove_oid` per object without
`t.remove` and writes the marker instead of `remove_collection`. The pool
name comes from the tombstone if one exists, else it is empty. The
`ceph-objectstore-tool` caller is unchanged (default: vanilla removal).

**Enumerations.** `init` skips a retired collection before the tombstone check,
since a Loop B retirement has no tombstone. `clear_temp_objects` skips it,
which leaves its temp objects. `load_pgs` skips it before the `_remove` flag
check and `peek_map_epoch`.

**Temp objects** in a retired collection are kept, along with everything else.
They are never user data and they are rare. Keeping them makes "a retired
collection is the PG as it was" literally true.

**Cost.** Retirement is no longer O(1) per PG. It still lists every object
and does a SnapMapper lookup for each one, writing only for clones. Only objects with
`snap < CEPH_MAXSNAP` get SnapMapper keys (`PG.cc:1167`, `:320–343`,
verified), so heads cost a lookup only. It does no data or onode I/O. g05 measures it.

**Downgrade caveat** (report-only, PGD_CRITERIA). A vanilla OSD:
- instantiates a retired collection that has a tombstone as a zombie PG and
  deletes it (Loop A);
- **aborts in `init`** on a Loop-B-retired collection without a tombstone
  (`OSD.cc:3858–3868`).

**Loop B reachability, corrected (2026-10-27, verified).** §1 called "pool gone
and no tombstone" (`_make_pg` returns null, `OSD.cc:5345–5347`) a corner case of
Loop B. For a deleted pool it cannot be reached by a running v19.2.3 OSD.
`OSD::init` checks every PG collection of a pool missing from the current map
for a tombstone, and aborts if there is none (`OSD.cc:3852–3868`). That runs
before `clear_temp_objects` (`:3933`) and `load_pgs` (`:3942`). The one way past
it is a tombstone without an EC profile (dev release v13.0.2,
`OSD.cc:5145–5149`).

For a deleted pool, Loop B is reached only through:
- the `_remove` flag, which only `ceph-objectstore-tool` writes, between marking
  and removing (`tools/ceph_objectstore_tool.cc:538, 2069`), so after a crash of
  the tool;
- `dne` (`epoch_created == 0`), e.g. an empty merge participant created with a
  zeroed history (`OSD.cc:10796–10801`).

The Loop B hook stays: it is cheap, and both of these exist. g03 exercises it by
fault injection: it sets `_remove` on an unretired PG of a deleted pool on a
killed OSD with `ceph-objectstore-tool set-omap`, as a crash inside
`--op remove` would leave it.

One more consequence: a `_remove`-flagged collection whose pool is still in the
OSD's current map at boot is removed as in vanilla. That map can predate the
deletion, for an OSD that was down when the pool was deleted. That is the tool's
explicit "remove this PG" request (host access, out of scope), not a pool
deletion, so it is left as is.
