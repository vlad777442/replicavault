# PG-destruction phase — Phase 1 checks (C1–C3)

Pinned tree: `/data/ceph/src` on node5, branch `replicavault-zc`, commit `33b89ae` (v19.2.3 + `ceph-patch/zc/`). Line numbers are into that tree. **verified** = I read the code at that line; **inferred** = reasoning, not read.

---

## C1 — where a vault entry's deletion time comes from

**Answer: the OSD's local clock at staging time, on every path. No client-supplied time is used. No code change needed.**

- There is exactly one place that creates a vault entry: `replicavault::vault_object` (`osd/ReplicaVault.cc:225–389`, verified). It reads `const utime_t now = ceph_clock_now();` (`:306`) and uses that one value for both the name's `<sec>.<nsec>` field (`vault_name`, `:47–54`, called at `:307`) and `rv.vaulted_at` (`:327`). The copy fallback goes through the same function and the same `now` (copy branch `:287–304`, `:338–353`). Verified.
- `ceph_clock_now()` is `clock_gettime(CLOCK_REALTIME)` on Linux (`common/Clock.h:22–34`, verified): the OSD host's wall clock, with no offset or client input.
- All four paths call `vault_object` (directly or through `vault_deleted_heads`, `ReplicaVault.cc:391–412`). Verified call sites:

| Path | Call site | Time source |
|---|---|---|
| `repop` (retainer applying a shipped transaction) | `osd/ReplicatedBackend.cc:1166–1168` | `ceph_clock_now()` in `vault_object` |
| `primary` / `fallback` (primary, F1) | `osd/ReplicatedBackend.cc:550–555` | same |
| `recovery` (`remove_missing_object`) | `osd/PrimaryLogPG.cc:12425–12427` | same |
| copy fallback (any of the above, `mode=copy`) | `ReplicaVault.cc:338–353` | same `now` |

- Where the client time goes: the op's `mtime` is copied into `ctx->mtime` (`osd/PrimaryLogPG.cc:4158`, verified) and from there into the PG log entry's `mtime` (`pg_log_entry_t(…, ctx->mtime, …)`, `PrimaryLogPG.cc:9009–9014`, verified). `vault_object` never reads the log entry's `mtime` or the op; `vault_deleted_heads` takes only `e.version` from the log (`ReplicaVault.cc:400–405`, verified).
- The "staging" vs "commit" distinction: `now` is taken when the entry is staged, before `queue_transactions`; the commit follows within milliseconds (the c01s per-delete completion times were 21–26 ms). Inferred: not significant for a window measured in hours.
- No separate client-time attribute was added, since nothing changed. A renamed entry keeps the object's own `_` (object_info) xattr, which carries the object's last-modify `mtime` (client-supplied on the last write); restore tools must not use it as a deletion time (inferred).
- Not in scope but worth noting: an attacker who can change the OSD host's clock is root on the host, which is out of the threat model (proposal §3.1). NTP manipulation from the network is a separate question for the reclaimer design.

### k01 — backdated client mtime

Script `scripts/scenarios/k01-backdated-delete.sh`: per run, 16 objects (4 KiB–4 MiB, client sha256) in `rvtest`, each deleted with `WriteOp.remove()` + `operate_write_op(op, oid, mtime=now − 30 days)` (system `python3-rados` 19.2.3). Host time T0/T1 around the deletes (vstart: the OSDs share the host clock). Then each OSD is stopped and disk-scanned (`vault-scan.py`). Pass = invariants 1–4 + fsck + every acked object has ≥ 2 intact entries + every entry's name time `<sec>.<nsec>` within [T0 − 5 s, T1 + 5 s].

| Build | Runs | Result | Entries per run | max \|entry time − T1\| | Result file |
|---|---|---|---|---|---|
| vanilla | 1 | pass (vault check skipped) | – | – | `results/pgd/k01-backdated-delete-20261022T170603.json` |
| zc | 3 | **3/3 pass** | 32 (16 objects × primary + retainer) | 0.084 / 0.083 / 0.086 s | `results/pgd/k01-backdated-delete-20261022T171506.json` |

- **The test is not vacuous:** a probe write with the same binding and `mtime = now − 30 d`, followed by `stat`, returned the backdated time (`Tue Sep 22 17:51:41 2026` on 2026-10-22), so the OSD does accept and record the client's `mtime`. The vault entries nonetheless carry the OSD's apply time, 30 days later. Confirms C1 on the repop and primary paths; recovery and copy-fallback paths share the same `now` in `vault_object` (code above, not exercised by k01).
- The first k01 attempt (in `pgd-phase1.sh`, log `/data/pgd-logs/phase1.log`) failed in the script on both builds: `rados.WriteOp` is not a context manager in this binding. Fixed (explicit `release_write_op`); no result file was written for it.

---

## C2 — how often snapshots force the copy path

### Does trimming a clone ever un-share the head's blobs?

**Answer: no, not for snapshot clones. A head that shared blobs with a clone stays "shared" after every clone is trimmed.** (verified)

- `BlueStore::_do_remove` (`os/bluestore/BlueStore.cc:17708–17830`) has an unshare step: after removing an object, it loads the "no-generation" sibling (the head), computes the reference map the head alone would account for, and if that equals the shared blob's persistent `ref_map`, clears `FLAG_SHARED` on the head's blobs and deletes the `PREFIX_SHARED_BLOB` key (`:17748–17829`).
- That step runs only when the removed object has a **generation** number: `bool is_gen = !o->oid.is_no_gen();` (`:17714`), and `maybe_unshared_blobs` is collected only then (`:17715`, `_wctx_finish` `:17238–17248`); otherwise it returns at `:17737–17739`. Generations (`ghobject_t::generation`, `NO_GEN = UINT64_MAX`, `common/hobject.h:419, 501`) are used for erasure-coded rollback objects, not snapshot clones.
- A snapshot clone is a different `hobject_t` (same name, `snap` = the clone's snap id) with `NO_GEN`. Removing it during snap trim (`PrimaryLogPG::trim_object`, clone remove at `PrimaryLogPG.cc:4757` per `notes/destructive-paths.md`) therefore takes the plain path: the clone's references are dropped from the shared blob (`_wctx_finish`, `:17234–17252`), the shared blob stays, and the head's blobs keep `FLAG_SHARED`. Also, the `nogen` lookup at `:17744–17746` would find the clone itself, not the head, because it only clears the generation (inferred from `:17744–17746`).
- Consequence: `can_move_to_collection` refuses the head (`_onode_blobs_unshared`, `BlueStore.cc:18360–18374`: any blob with `is_shared()` or a shared-blob ref → `-EXDEV`, returned at `:18539`). The head is copied when deleted, even when no snapshot is left. It stays that way until every shared blob it references has been fully overwritten (new writes go to new, unshared blobs).
- Which objects are affected (inferred from how OSD clones work): a head becomes shared only if it was **written after a snapshot** (copy-on-write makes the clone, `OP_CLONE`, at the first write after the snap). Objects never written after any snapshot are never cloned and stay movable.

### Can BlueStore tell that one onode is now the only owner of its shared extents?

**Answer: yes; the information is sufficient, and `_do_remove` already contains the test.** (verified, with caveats)

- The persistent shared-blob record is `bluestore_shared_blob_t` with a `ref_map` (`bluestore_extent_ref_map_t`): per-physical-extent reference counts, not a list of owners (`SharedBlob::get_ref`/`put_ref`, `BlueStore.cc:2141–2153`).
- The sole-owner test in `_do_remove` (`:17761–17790`) builds the reference map implied by one onode's extents (`b.map(...)` → `expect[sb].get(off, len)`; compressed blobs count their whole on-disk length, `:17768–17777`) and compares it with `persistent->ref_map`. If they are equal, no other onode can hold a reference, because any other user's references would make the counts larger. That is exactly the check the §4.8 snap-trim / sole-owner design needs.
- Caveats for a future implementation (inferred):
  - the shared blob must be loaded (`c->load_shared_blob`, as `_wctx_finish` does at `:17237`); `_do_remove` deliberately skips unloaded ones (`:17752–17755`);
  - unsharing writes the head's onode and deletes the `PREFIX_SHARED_BLOB` key (`:17786–17789`, `:17813–17826`), so it must run inside a txc on the PG's sequencer, under the collection lock;
  - after unsharing, the existing `can_move_to_collection` would accept the head, so the §4.8 design reduces to "run the unshare test for heads at snap-trim time (or at delete time), then move".
- Not implemented (out of scope, per CLAUDE.md).

### k02 — RBD with snapshots

Script `scripts/scenarios/k02-rbd-snapshots.sh`: pool `rvrbd` (32 PGs, size 3), a 1 GiB image (256 × 4 MiB `rbd_data` objects) written full, then 4 rounds of random 64 KiB overwrites of `OVERWRITE_PCT` % of the image, 120 s apart; variant *snaps* takes a snapshot before each round, *control* takes none. Then `rbd snap purge`, wait until no PG is in a snaptrim state and every `snaptrimq_len` is 0 (three polls in a row), record every data object's sha256, `rbd rm`, stop each OSD and disk-scan it (`vault-scan.py`). Pass = invariants 1–4 + fsck + every object has an intact entry. Runner: `scripts/scenarios/pgd-phase1.sh`; log `/data/pgd-logs/phase1.log` on node5.

| Build | Variant | Overwrite | Result | Entries | rename | copy | copy share | `rbd rm` | Result file |
|---|---|---|---|---|---|---|---|---|---|
| vanilla | snaps | 25 % | pass (vault checks skipped) | – | – | – | – | 1 s | `results/pgd/k02-rbd-snapshots-20261022T135705.json` run 1 |
| vanilla | control | 25 % | pass (vault checks skipped) | – | – | – | – | 1 s | same, run 2 |
| zc | snaps | 25 % | pass | 512 | 0 | 512 | **100 %** | **141 s** | `results/pgd/k02-rbd-snapshots-20261022T142740.json` run 1 |
| zc | control | 25 % | pass | 512 | 512 | 0 | **0 %** | 0 s | same, run 2 |
| zc | snaps | 2 % | pass | 512 | 6 | 506 | **98.8 %** | **57 s** | `results/pgd/k02-rbd-snapshots-20261022T160956.json` |

All entries `paths = {repop: 256, primary: 256}`: 2 entries per object (primary + retainer), every one intact against the client sha; batch deep fsck clean on every OSD in all three files. Snap trimming took 20–27 s.

**Findings.**
- The prediction holds. Sharing **persists after every snapshot is purged and trimmed**: an object written at least once after a snapshot is copied when deleted, both holders. With no snapshots, everything renames.
- Even light overwriting makes nearly everything shared. At 2 % the 4 rounds made ~1,310 random 64 KiB writes over 256 objects; the expected number of objects never written after a snapshot is 256 · (255/256)^1310 ≈ 1.5 (inferred); observed 3 (6 rename entries). For any RBD image that has ever had a snapshot and is still in use, assume ~100 % copy.
- **The copy fallback is expensive on this node:** `rbd rm` of a 1 GiB image went from 1 s (vanilla) to 141 s (25 %) and 57 s (2 %). Each holder copies the object's logical bytes (4 MiB × 256 × 2 holders = 2 GiB of reads + writes on the HDD). Why 2 % is faster than 25 % is not established (fewer, larger extents to read? inferred). Times are whole seconds (`$SECONDS`), so vanilla's 1 s is an upper bound. Debug build, single host: indicative only.
- Consequence for §4.8 and for PG-level destruction: a snapshot-heavy RBD pool deleted with the per-object copy fallback pays this cost per object per holder (see `notes/pgd/design.md` §4).

---

## C3 — vault omap keys under pool id 0

### Can a pool with id 0 exist in v19.2.3?

**Answer: not on a cluster created by v19.2.3 (or any release since Luminous), but yes on a cluster first created by Jewel or earlier and upgraded, because pool ids survive upgrades.**

- v19.2.3 never assigns 0 to a new pool. `OSDMap` starts with `pool_max(0)` (`osd/OSDMap.h:680`, verified). The monitor assigns `int64_t pool = ++pending_inc.new_pool_max;` starting from `osdmap.pool_max` (`mon/OSDMonitor.cc:8212–8214`, verified), so the first pool is 1. `OSDMap::build_simple`'s optional default pool uses the same `++pool_max` (`osd/OSDMap.cc:4641`, verified).
- Ids are never reused: `_prepare_remove_pool` only adds to `old_pools` (`mon/OSDMonitor.cc:14931`, verified) and never lowers `new_pool_max`; `pool_max` is "the largest pool num, ever" (`OSDMap.h:541`), and decoding even repairs a too-low `pool_max` upwards (`OSDMap.cc:3452–3455`, verified).
- Jewel (v10.2.11) started with `pool_max(-1)` (`src/osd/OSDMap.h:269` in v10.2.11, verified from the GitHub tag) and the monitor's `create_initial` called `build_simple` (`src/mon/OSDMonitor.cc:200` in v10.2.11, verified), which created the default `rbd` pool with `++pool_max`, i.e. **id 0** (`src/osd/OSDMap.cc:2676, 2693` in v10.2.11, verified). Luminous (v12.2.13) has `pool_max(0)` (`OSDMap.h:585` in v12.2.13, verified), and its `create_initial` calls `build_simple(g_ceph_context, 0, fsid, 0)` (`OSDMonitor.cc:313`, verified) without the pg-bits arguments, which I take to mean no default pool (inferred; I did not read v12's `build_simple` signature).
- Nothing renumbers pools on upgrade: the OSDMap decode keeps `pools` as stored (`OSDMap.cc:3415–3451`, verified). So a cluster born on Jewel or earlier that kept its original `rbd` pool (or pre-Jewel `data`) still has pool 0 after upgrading to v19.2.3 (inferred: I did not trace every intermediate release, but no code path in v19.2.3 rejects or rewrites pool 0).

### What pool 0 actually affects

- The meta collection's pool is 0: `coll_t::meta()` is `coll_t()` (`osd/osd_types.h:696–698`), `coll_t::pool()` is `pgid.pool()` (`:747–749`), and a default `pg_t` has `m_pool(0)` (`:405`). All verified.
- **This predates ReplicaVault.** Every meta-collection object with omap already has its keys under pool 0 in vanilla v19.2.3, e.g. the SnapMapper object (`OSD.cc:3906`, `PG.cc:192`: `OSDriver(…, coll_t(), make_snapmapper_oid())`) and the purged-snaps object (`OSD.cc:3914`). Per-PG omap keys encode `o->c->pool()` (`BlueStore.cc:4661–4710`, verified). Renamed vault entries (`rewrite_omap_key`, `:4794–4805`) and copy entries (created directly in meta) land in the same range.
- The only consumer of the pool field is the per-pool omap estimate: `BlueStore::pool_statfs` sets `omap_allocated = db->estimate_prefix_size(prefix, u64(pool_id))` (`BlueStore.cc:12112–12137`, verified), reported for each pool that has PGs on the OSD (`OSD::collect_pg_stats`, `osd/OSD.cc:7790–7815`, verified). With a real pool 0, that estimate already includes SnapMapper omap in vanilla, and would also include vault omap.
- Integrity is not affected: keys are `(pool, hash, nid, key)` and nids are unique store-wide, so there is no collision; fsck's stray-omap check keys on `nid` only (`BlueStore.cc:11430–11452`, verified); the per-object omap check looks only at the onode's flags (`:10292–10345`, verified). Nothing range-deletes the `p` prefix by pool: every `rm_range_keys` on omap is bounded by one onode's head/tail (`:17947`, `:18105`, `:18499`, verified), and BlueStore has no pool-removal operation.

### Fix proposal (not implemented — for the Phase 2 STOP report)

Impact with a pool 0: `ceph df`'s per-pool omap figure for pool 0 over-reports by the vault's omap bytes on each OSD holding pool-0 PGs. That is an accounting inaccuracy only, and vanilla already mixes SnapMapper omap into the same figure.

- **Recommended: no key change.** Document it; and, where vault omap size matters, measure it with vault-specific counters (proposal §4.6 already says capacity uses those). Rekeying would not make `ceph df` correct for pool 0 anyway, because SnapMapper's omap would stay there.
- **If rekeying is wanted anyway:** special-case only vault-namespace onodes in `Onode::calc_omap_header/key/tail` and `rewrite_omap_key` (`BlueStore.cc:4661–4805`) to encode `hobject_t::POOL_META` (−1 → `0xffff…ffff`) instead of `c->pool()`. fsck accepts that (both omap checks above ignore the pool field), and no prefix or encoding changes. But it is a layout rule a vanilla BlueStore does not know: a vanilla OSD, or `ceph-objectstore-tool` / `ceph-bluestore-tool` from a vanilla build, would compute pool 0 for those onodes and see their omap as empty. That breaks the "an older binary still understands the vault" argument of proposal §4.2. Not recommended.
