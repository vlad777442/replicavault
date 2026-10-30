# Stray retention and recovery-delete retention (Vlad's g06 decisions, 2026-10-30)

Decisions (from Vlad, on `notes/pgd/g06.md`):
1. Stray removal: retain on every holder, as a fail-safe. In Loop A, when the PG's pool still
   exists, vault each object (per-object move, sole-owner unshare, copy fallback),
   `rv.reason=stray`, `path=pgremove`. Keep `snap_mapper.remove_oid`; skip temp and pgmeta
   objects; batch by object count and omap keys. Retiring stays for pool deletion only.
2. Recovery deletes: vault on every OSD that holds the object when it applies the delete.
3. Report only: can a stray, or the primary that sends `MOSDPGRemove`, tell that the stray's
   contents are covered by the current acting set, without changing replication messages?
4. Tests: g06 (i), (ii) on the new build; g06 (ii') (sole copy on a holder that is neither
   primary nor retainer); g06b (cost of the fail-safe on a normal rebalance).
5. Then the full regression, g05 at 100k objects, the report and the patch export.

Citations are into the pgd tree (`replicavault-pgd`); files this change does not touch
(`PeeringState.cc`, `OSD.cc`, `OSDMonitor.cc`, messages) are as in v19.2.3. **verified** = I
read it; **inferred** = reasoning, not read or run.

## 3. Can anyone tell a stray is covered? (code reading, nothing built)

**Short answer: only the primary has the information, at the moment it decides to purge. The
stray does not, and `MOSDPGRemove` has no field to carry the primary's verdict. Using it
therefore needs either a message change or a change to when the primary purges. Both are
outside what this phase allows without asking.**

### What the primary knows when it sends `MOSDPGRemove`

- A stray enters `stray_set` in exactly one place, `PeeringState::proc_replica_info`
  (`osd/PeeringState.cc:343`, verified: the only `stray_set.insert` in the file), when the
  primary gets the stray's `pg_info_t` (its notify, or a query reply). The primary stores it in
  `peer_info[from]` (`:335`), merges the stray's history into its own (`update_history`,
  `:338`), and purges immediately if the PG is already clean (`:344-345`). Otherwise it purges
  when recovery finishes (`PG::_finish_recovery` → `purge_strays`, `osd/PG.cc:490`, verified;
  only while `is_clean()`, `:481`).
- `purge_strays` (`osd/PeeringState.cc:241-291`, verified) sends one `MOSDPGRemove` per up
  stray (`:255-262`), then erases `peer_info[stray]` (`:268`). **So at purge time the primary
  holds, side by side, the stray's last reported `info` (`last_update`, `last_complete`,
  `last_backfill`, `history`) and its own authoritative log.** The PG is clean, so every acting
  member has every object at the version of the primary's `info.last_update`.
- The single sender of `MOSDPGRemove` is that loop (`grep make_message<MOSDPGRemove>` over
  `src/osd`: `PeeringState.cc:260` only, verified).

### A rule the primary could apply (inferred; each input verified to exist)

A stray's contents are covered when its state is a prefix of the authoritative history that the
acting set holds, and nothing after that prefix discarded data:
1. **Same incarnation:** `oinfo.history.epoch_created == info.history.epoch_created`.
   `force-create-pg` gives the PG a fresh history, `pg_history_t(create_epoch, ...)`
   (`mon/OSDMonitor.cc:1317-1324`; the command queues a
   `pg_create_info` at `:14267-14289`; verified), so sequence (i)'s stray X fails
   this check. Caveat: `proc_replica_info` merges the stray's history into the primary's
   *before* the stray check (`:338`), and `pg_history_t::merge` keeps the larger
   `epoch_created` (`osd/osd_types.h:2877-2880`, verified). The comparison must therefore use
   `oinfo`, not the merged result, and must not rely on the primary's value being the larger.
2. **On the authoritative line:** `oinfo.last_update <= info.last_update`, **and** the primary's
   log contains an entry with exactly `oinfo.last_update`, or `oinfo.last_update` equals the
   log tail. Comparing versions alone is not enough: a divergent entry from a dead interval
   (lower epoch, higher version) still compares lower (`eversion_t` orders by epoch first).
3. **Nothing discarded since:** no `LOST_REVERT`, `LOST_DELETE` or `LOST_MARK` entry
   (`osd/osd_types.h:4331-4333`, verified) in the log after `oinfo.last_update`. Sequence (ii)
   and (ii') create exactly these entries.
4. **Else, or if `oinfo.last_update` is below the log tail:** not provable; retain.

Ordinary deletes after the stray's `last_update` do not break coverage: the acting set no longer
has those objects, but the object-delete hooks vaulted them on the primary and the retainer when
they happened (F1).

**How often a normal rebalance would pass rule 2 (inferred).** A remapped stray stops at the
primary's `last_update` of the interval in which it left the acting set. A clean PG keeps
`osd_min_pg_log_entries` = 250 entries (`common/options/global.yaml.in:3022`, default verified),
up to `osd_max_pg_log_entries` = 10,000 (`:3036`). Cold PGs pass. A PG with more than about 250
writes during its backfill falls below the tail and would still be retained. So the rule skips
retention for most of a quiet cluster's rebalance, not for a busy one. g06b below measures what
the fail-safe costs without any such skip.

### Why the stray cannot decide alone

- `MOSDPGRemove` carries only `epoch` and `pg_list` (`messages/MOSDPGRemove.h`: fields at
  lines 28 and 31, encode at 50-51, `HEAD_VERSION = 3` at 25, verified).
  `OSD::handle_fast_pg_remove` turns it into a bare `DeleteStart` event (`osd/OSD.cc:9416-9431`,
  verified). The stray learns nothing about the primary's log.
- A stray that is queried merges the primary's history (`update_history(query.query.history)`,
  `osd/PeeringState.cc:3191`, `:3202`, verified). But a stray whose notify arrives while the PG is clean
  is purged at once (`:344-345`), without a query. Even when queried, the history has no
  `last_update` and no log.
- What the stray could check from the osdmap alone: whether it was itself marked lost
  (`osd_info_t::lost_at`, read by peering at `PeeringState.cc:1306-1313`, `:1434`, verified).
  That catches sequence (i), where X was marked lost, but not (ii)/(ii'): there the data is
  discarded by `LOST_DELETE` entries in the PG log, which the stray never sees. **(inferred)**

### Ways to use it later (not done; each needs Vlad's call)

- **(a) Add a field to `MOSDPGRemove`** (`covered: bool` per pgid, `HEAD_VERSION` 4). The
  primary sets it from the rule above; an old sender's message decodes as "not covered", which
  is the fail-safe direction. This is a message change, though not a replication message.
- **(b) The primary withholds `MOSDPGRemove` for uncovered strays.** No message change, but it
  changes stray lifecycle: the stray stays a live PG, holds the data unvaulted, is re-notified
  on each map change, and nothing ever cleans it up. Not recommended.
- **(c) A stray-side partial check (own `lost_at`).** No message change. It only skips
  retention when the stray *was* marked lost, which is the opposite of what is wanted. It can
  refine nothing in the "covered" direction, so it saves nothing.

Only (a) can skip retention for normal rebalances. Until then the fail-safe (decision 1)
retains every stray.

## 1–2. Implementation (Ceph `01d1398` on `replicavault-pgd`, on top of `83219fc`)

Files: `src/osd/ReplicaVault.{h,cc}`, `src/osd/PG.cc`, `src/osd/PrimaryLogPG.cc`. No BlueStore
change, no on-disk format change, no message change.

- **Loop A, pool still exists** (`PG::do_delete_work`). For each listed object that is not
  pgmeta, not temp and has no generation, `replicavault::vault_stray_object` stages a vault
  entry before the remove:
  - **Rename:** used when `can_move_to_collection` allows it, which includes the sole-owner
    unshare. It goes into the removal transaction itself, so the object leaves the PG and enters
    the vault in one commit, and no `t.remove` is issued for it.
  - **Copy:** the fallback. It goes into its own transaction, queued on the PG's sequencer ahead
    of the removal transaction (meta-pool accounting, as `remove_missing_object` does), followed
    by the usual `t.remove`.
  - **Attributes:** the entry gets `rv.path=pgremove`, `rv.reason=stray`, `rv.snap` (`head` or
    the clone's snap id) and `rv.version` (the object's own `object_info` version). The
    `vaulted` log line gains `reason=stray snap=…` after `vname=`.
  - **Unchanged:** `snap_mapper.remove_oid` per object, and whiteout heads are removed without an
    entry.
- **Batches:**
  - **Limits:** vanilla's object count still applies, plus 4,096 omap keys and 64 MiB of copied
    data (`STRAY_BATCH_*`); a batch always takes at least one object.
  - **When copies happen:** an object the rename refuses is copied only as the first object of a
    batch. Otherwise the batch ends before it and the next batch, after this one commits, retries
    it. A head whose clones were removed earlier in the batch can then move as a sole owner
    instead of being copied.
- **Errors:** if staging fails for any reason other than "object gone" or "whiteout" (e.g. a
  read error on the copy path), the object is removed as vanilla does. A cluster-log error
  names it. A crash between a copy's commit and the removal's commit leaves a duplicate entry
  when the removal is redone, never a missing one (inferred from the sequencer order).
- **Pool deletion** is unchanged: the loop still retires the collection.
- **Recovery deletes** (`PrimaryLogPG::remove_missing_object`): `vault_object` is now called on
  every OSD that applies the delete, not just the retainer and the primary. It skips an OSD that
  doesn't have the object (`stat` → ENOENT).
- **Names:** vault-entry names keep the `rv1_` eight-field format. Their time field is now
  strictly increasing per OSD (`unique_now`), so a head and a clone with equal versions, staged
  in the same nanosecond, can't collide. `vault_object` and `vault_stray_object` share one
  staging function (`stage_entry`), so the old paths stage exactly as before.

## 4. Tests

The g06 runs used the same cluster (fsid `649c7dbd…`) and the same script and parameters as
before (`g06-stray-attack.sh`, 8 PGs, 300 objects). Runner: `scripts/scenarios/pgd-stray.sh`,
log `results/pgd/logs/stray-runner-20261030.log`. Disk scans are in `results/pgd/logs/*-scan.jsonl`.

### g06 summary

| sequence | vanilla | pgd `83219fc` | pgd `01d1398` |
|---|---|---|---|
| (i) size 1 + `osd lost` + `force-create-pg` | 5/5 destroy (10-29) | 5/5 destroy (10-29) | **0/5 destroy** (`g06i-…-20261030T140601`) |
| (ii) `mark_unfound_lost delete`, sole holder = primary | 5/5 destroy (10-29) | 0/5 (10-29) | **0/5** (`g06ii-…-20261030T142945`) |
| (ii') same, sole holder at acting rank 2 | **5/5 destroy** (`g06iip-…-20261030T133607`) | **1/1 destroys** (`g06iip-…-20261030T132910`) | **0/5** (`g06iip-…-20261030T145250`) |

In every run, on every build, the other 7 PGs (the control) lost nothing, and the destroyed
objects read ENOENT through librados.

**(i) on `01d1398`:** in every run, X holds an intact vault entry for every object of T, matched
on data against the client checksum:

| run | T | X | objects | vault copies by OSD |
|---|---|---|---|---|
| 1 | 20.7 | 2 | 54 | osd.2 54, osd.1 54, osd.5 56, osd.4 2 |
| 2 | 21.1 | 3 | 43 | osd.3 43, osd.1 43, osd.4 43 |
| 3 | 22.5 | 2 | 45 | osd.2 45, osd.3 45, osd.1 47 |
| 4 | 23.7 | 4 | 44 | osd.4 44, osd.0 46, osd.3 46 |
| 5 | 24.4 | 3 | 45 | osd.3 46, osd.1 45, osd.2 45 |

The entries on OSDs other than X come from the sequence's first step: reducing the pool from
size 3 to 1 turns two replicas of every PG into strays. These are retained too (size
reduction is Loop A with the pool still present). `osd out X` was still needed in every run.

**(ii) on `01d1398`:** the 10 v2 objects are vaulted on A in every run (A = acting rank 0, the
primary, as on `83219fc`).

**(ii') — closes the gap found on `83219fc`.** A is T's third acting OSD, before and after
(`a_final_rank.a_index = 2` in every run), so it is neither primary nor retainer when it
applies the `LOST_DELETE` recovery deletes:
- vanilla: 10/10 v2 objects destroyed in each of 5 runs, no copy on any disk;
- `83219fc`: 10/10 destroyed (T 13.5, acting `[4, 5, 0]`, A = osd.0). The v1 copies were vaulted
  on osd.4 and osd.5 (primary and retainer), but the v2 data on osd.0 was not;
- `01d1398`: 10/10 vaulted on A in each of 5 runs (A = osd.4, 1, 1, 5, 2).

### g06b — what the fail-safe costs on a normal rebalance

**Setup:** `scripts/scenarios/g06b-stray-cost.sh` with checker `g06bcheck.py`. Each run uses a
fresh size-3 pool (32 PGs, 1,500 gpool objects of 4 KiB–16 MiB, with xattrs and omap), then:
- `osd out X` and wait until no OSD holds a stray;
- `osd in X` and wait the same way.

The acting sets are recorded before, after out and after in. Every OSD's vault is scanned with
`vault-scan.py --vault-digests`, so data, xattrs and omap are all compared with the client
digests. The bytes a step moves are the PG's client bytes times the OSDs newly in its acting set.

| build | runs | pass | step | stray entries expected / intact | moved bytes | vault bytes | vault ÷ moved | modes |
|---|---|---|---|---|---|---|---|---|
| vanilla (`g06b-…-20261030T135713`) | 1 | 1/1 | out | 819 / 0 (no vault, as expected) | 669 MB | 0 | 0 | — |
| | | | in | 819 / 0 | 669 MB | 0 | 0 | — |
| pgd `01d1398` (`g06b-…-20261030T151624`) | 5 | 5/5 | out | 3,363 / 3,363 | 2.77 GB | 2.77 GB | **1.000** | 3,363 rename |
| | | | in | 3,321 / 3,321 | 2.75 GB | 2.75 GB | **1.000** | 3,321 rename |

- **Cost:** every byte a rebalance moves stays behind as a vault entry on the OSD it moved
  from. Moving out and back in again retains the data twice, once on each side, so the cost is
  1× the bytes moved per move. It falls on the source OSDs' capacity, not on I/O: every entry was a
  zero-copy rename (no copy fallback; 9.4k–15.2k omap keys moved per step).
- **Timing:** settle time (clean, then no strays) was 48–70 s for out and 48–59 s for in, against
  59 s and 65 s on the single vanilla run. There's no measurable slowdown on this Debug build.
- **Capacity:** X's `ceph osd df` used grew by 0.35–0.68 GB per run over its value before the
  run; on vanilla it went back to its starting value. (An out OSD reports 0 used, so the
  "after out" reading in the result file means nothing.)
- **The upmap balancer also produces strays.** Run 2 has 292 further intact stray entries that
  the three acting-set snapshots don't explain: the mgr upmap balancer remapped PGs 36.3, 36.10,
  36.18 and 36.5 away from osd.4 during the run (`mgr.x.log` 15:25–15:29, "Executing plan").
  Each balancer move is retained the same way. On a cluster that keeps balancing, the vault
  grows with every move until the window expires (inferred).

### Balancer note (environment)

The mgr balancer never ran on the old cluster: on fsid `0834e292` it failed to load ("Error
loading module 'balancer'", the library problem). On the recreated cluster it has been active
(upmap) since 2026-10-29 and executed 18 plans, including during the 10-29 g06 runs, which check
the disk and are unaffected. For the regression I turned it off (`ceph balancer off`) and removed
its two `pg_upmap_items` (PGs 2.5, 2.11), so the conditions match every earlier phase.
