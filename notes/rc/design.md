# Reclaimer, fixed windows — design note (Phase 1)

Written 2026-11-14. Reading only: no code, no branch. The one measurement is the Phase 0 vault census
(`results/rc/phase0/`).

**Citations.** Every `src/...:N` is in the Ceph tree `replicavault-ow` **`7eb31e3`** (node5 `/data/ceph`),
unless marked otherwise. **verified** means I read the code at that line. **inferred** means reasoning
from code I read nearby, not read or run.

**Summary.**
- **Where it runs.** I agree with (a), a thread inside the OSD, and the code adds one more reason. Every command
  registered on the OSD's admin socket can also be run with `ceph tell osd.N` and Ceph credentials alone
  (`OSD.cc:7362–7377`, `admin_socket.cc:413–455`, verified). So under (b), whatever command the daemon used would be
  reachable by the attacker too.
- **Vault clock.**
  - Monotonic, persisted as a high-water mark, never handed out beyond what is persisted. After a
    restart it holds still for one lease period.
  - The result: vault time never runs ahead of OSD running time, so restarts, which an attacker can force
    (§9), never bring release forward.
  - Legacy entries all get the first boot's vault time: over-retention only.
- **Release.**
  - Rule R0 covers the meta collection (`BlueStore.cc:18596`, verified), but **not retired collections**,
    which are PG collections. Releasing one with the default handle would turn every removed object into a new
    overwrite record. The reclaimer must clear the handle's retain flag first (§4.3).
  - Records and entries of one object form a chain, released oldest first, or restore of earlier epochs
    breaks (§4.2).
- **Fail-closed: (a), as you lean.** Nothing in the reclaimer reads fullness, so nothing is released early.
  - Deletes and zero-copy retention still work on a FULL cluster.
  - An in-place overwrite that does not grow the object passes the pool-FULL check
    (`PrimaryLogPG.cc:8906–8908`, verified). Under redirect it allocates, so overwrites keep consuming space
    until the failsafe ratio stops all writes (§5).
- **Stray rule.** It is decidable locally: `osd lost` sets `lost_at` = the OSD's `down_at`
  (`OSDMonitor.cc:12895–12896`, verified). Compare it with the PG's local `last_update` (§6).
- **Snapshot clones.** The literal rule (zero-copy for AUs whose `ref_map` count reaches 0) leaves most of
  o07 on the copy path. Getting near 0 % also needs a *reference range* in the record for bytes that are still
  shared (§7). Decision for you.
- **Audit (§9).** The worst finding is `bluestore_debug_omit_kv_commit`: a runtime option, settable with
  credentials, that stops BlueStore committing to RocksDB. Next come `debug_asok_assert_abort` + `tell abort`
  (crash on demand), `truncobj` (destroys user data outside the PG log), and the `rv_*` options, which take a
  MON value at the next restart unless the local `ceph.conf` sets them.

---

## 0. Starting point (Phase 0 census, 2026-11-14)

`scripts/rc-census.sh`, `rc-census.py`: each OSD stopped in turn (noout, SIGTERM). The store is mounted through
FuseStore and **remounted read-only**. Sizes come from `stat`, with no data reads. Record bytes are the omap `d`
ranges rounded out to 4 KiB, as OW_REPORT counts them. Raw output: `results/rc/phase0/census.jsonl`.

| OSD | meta objects | deleted-object entries (primary / repop / recovery / stray) | entry bytes | records | record epochs | record retained bytes | retired collections (objects) | retired bytes | `osd df` data used |
|---|---|---|---|---|---|---|---|---|---|
| 0 | 19,572 | 299 (168 / 131 / 0 / 0) | 221 MiB | 18,132 | 84 | 3.06 GiB | 522 (14,165) | 33.95 GiB | 69.1 GiB |
| 1 | 20,948 | 324 (138 / 183 / 2 / 1) | 258 MiB | 19,473 | 92 | 3.08 GiB | 539 (14,945) | 35.22 GiB | 62.3 GiB |
| 2 | 19,737 | 315 (147 / 166 / 2 / 0) | 247 MiB | 18,261 | 83 | 3.57 GiB | 524 (14,738) | 33.59 GiB | 61.2 GiB |
| 3 | 14,383 | 310 (167 / 143 / 0 / 0) | 221 MiB | 12,902 | 80 | 3.07 GiB | 525 (13,901) | 31.17 GiB | 42.3 GiB |
| 4 | 15,276 | 331 (142 / 182 / 3 / 4) | 211 MiB | 13,764 | 81 | 2.92 GiB | 595 (15,625) | 35.16 GiB | 46.1 GiB |
| 5 | 14,732 | 308 (174 / 131 / 3 / 0) | 218 MiB | 13,233 | 84 | 3.54 GiB | 511 (14,019) | 33.67 GiB | 37.2 GiB |
| **sum** | 104,648 | 1,887 | 1.34 GiB | 95,765 | | 19.2 GiB | 3,216 (87,393) | **202.8 GiB** | 318 GiB |

- **Vault ≈ 223 GiB of the 318 GiB of data used.** Live pools hold about 97 GiB, mostly the 12 size-1 fill pools at
  8 GiB each (`ceph df`). 223 + 97 ≈ 318, so the census agrees with BlueStore's allocation. **Retired collections are
  91 % of the vault**, from 45 deleted pools on every OSD.
- **Vault bytes count toward fullness.** `osd df` data used = live + vault (above).
- **Records keep growing while the cluster is idle.** osd.0 and osd.1 have records created at 2026-11-14 17:00, two
  days after the last scenario. That is one record per touched object per epoch, most likely the `.mgr` pool
  (inferred). So the vault grows without any client workload.
- **xattrs present.**
  - Deleted-object entries: `rv.{acting,key,mode,nspace,oid,osd,path,pgid,pool,sha256,size,vaulted_at,version}`, plus
    `rv.reason`/`rv.snap` on strays. **None has a role, a kind or a vault time**, though `rv.path` implies the
    role (§4.4).
  - Records: `rv.ow.*`, including `created_at` and `epoch_seconds`.
  - Retired markers: `pool, pool_name (hex), pgid, epoch, reason, path, loop, trigger, osd, retired_at, objects`.
- **Times are wall clock.** Entry `vaulted_at` runs from 2026-11-10 10:21 to 2026-11-12 14:05; records from
  2026-11-10 18:19 to 2026-11-14 17:00.

---

## 1. Where the reclaimer runs

Release is BlueStore transactions on the OSD's own store. A mounted store has one writer, the OSD process, so the
mechanism is inside the OSD either way. The question is only who decides.

### 1.1 What an attacker with Ceph credentials can reach

- **Every admin-socket command is also a tell command.** `OSD::handle_command` hands an `MCommand` to
  `queue_tell_command` when the session has `allow *` caps (`OSD.cc:7362–7377`, verified). `do_tell_queue` runs it
  through the same `execute_command` as the socket (`admin_socket.cc:413–455`, verified). The OSD's own commands
  (`OSD.cc:4144–4560`, verified) and the CephContext ones (`ceph_context.cc:749–776`, verified) are all registered
  on that socket. **So "the admin socket is host-local" holds only for the socket file. The commands behind it are
  not host-local.**
- Runtime config: `ceph config set`, `tell injectargs`, `tell config set`. Startup options refuse runtime changes
  (OW_REPORT §1.4). But they **take the MON value at the next restart** unless the local `ceph.conf` sets them (§9).
- Crashing an OSD on demand: `debug_asok_assert_abort` is a runtime option (`global.yaml.in:6482–6487`, no flags,
  verified). With it set, `tell osd.N abort` calls `ceph_abort()` (`ceph_context.cc:524–530`, verified). Whether the
  daemon then restarts is up to the host's supervisor (inferred).

### 1.2 The two options

| | (a) thread in the OSD | (b) separate daemon, own Unix account |
|---|---|---|
| Authority | root-owned policy file + vault clock, both read by the OSD | the daemon's ledger + its own clock; it tells the OSD "release X" |
| Attacker with Ceph credentials | **No release command exists.** They can crash and restart the OSD (§1.1, §9). That must not bring release forward (§3.4). They can't change the policy or the vault time | Whatever interface the daemon uses: an asok command is tell-reachable (§1.1). A new local socket or pipe is new attack surface. The OSD must authenticate the daemon, by peer credentials on a Unix socket, which `ceph tell` can't fake. But that is a new OSD interface, which ground rule 4 does not allow |
| Root | can edit the policy file (trusted, logged); can change the wall clock (no effect, §3); can stop the OSD and use `ceph-objectstore-tool` (out of scope) | the same, plus the daemon's account and ledger |
| What the separate account buys | — | Nothing against the in-scope attacker, as long as the OSD enforces expiry itself: the OSD process is the TCB either way. Against a compromised `ceph` user (host access, out of scope) it buys nothing either, because that user owns the OSD's store and keyring |
| Failure modes | one more thread, crash-consistent through BlueStore txcs | two processes to keep consistent: the ledger against the store, and authorisation against a release the OSD has already applied |

**I agree with (a).** The proposal's §4.3 item 4, a reclaimer under its own account with an append-only ledger,
should be dropped. Its job is done by three things: the policy file's ownership check (§2), a vault clock that root
cannot speed up from the Ceph side (§3), and having no release command at all.

### 1.3 Hosting (planned)

- **One thread, `rv_reclaim`.** Started in `OSD::init` after `load_pgs`, when the store is mounted and the meta
  collection open. Stopped in `OSD::shutdown` before `store->umount()`.
- **It does not run in the tick.** `OSD::tick` (`OSD.cc:6393`) and `tick_without_osd_lock` (`:6448`, verified) only
  wake it. It never takes the OSD lock or a PG lock: it works on the meta collection and on retired collections,
  which have no PG object (`OSD.cc:3864`, `:5026`, `:5324`: enumeration skips them, verified).
- **Each pass:**
  1. reload the policy if it changed (§2.4);
  2. advance and persist the vault clock (§3);
  3. scan the vault (§4.1);
  4. release expired entries under the throttle (§4.5);
  5. flush the deletion counters (§8).

---

## 2. Policy file

### 2.1 Path, owner, mode

- **Path:** `/etc/ceph/replicavault-policy.conf`, **compiled in**, not a config option. A path option is an attack
  surface: a startup option still takes the MON value at restart unless the local file sets it (§9).
- **Owner and mode:** `root:root`, `0644`. The OSD runs as `ceph` and can read the file but not write it.
- **Validation at each load:**
  - `open(O_RDONLY|O_NOFOLLOW)`, then `fstat`;
  - it must be a regular file with `st_uid == 0` and `st_mode & 022 == 0`;
  - every parent directory up to `/` must be owned by uid 0 and not writable by group or other, since anyone
    who can write the directory can swap the file;
  - the size is capped (64 KiB).

### 2.2 Format

INI-like, the same syntax as `ceph.conf` (`ConfFile` can parse it, inferred). All durations take
`s`/`m`/`h`/`d` suffixes.

```ini
# /etc/ceph/replicavault-policy.conf  (root:root 0644)
[global]
version = 1
freeze = false                # true: release nothing on this host
vault_warn_ratio = 0.30       # cluster warning when vault bytes > 30 % of the OSD (§5)

[default]
windows = 7d 1d 0             # T1 T2 T3

[pool 3]                      # by pool ID, never by name
windows = 30d 7d 0
freeze = false
```

- **Roles to windows** (ROLE → tuple element):

  | Entry | Window |
  |---|---|
  | deleted-object entry, `path=primary` | T1 |
  | deleted-object entry, `path=repop` | T2 |
  | deleted-object entry, `path=fallback` | T1 (the primary is also the retainer) |
  | overwrite record, role primary | T1 |
  | overwrite record, role retainer | T2 |
  | any other role | T3 (§4.4: no current path produces one) |
  | retired collection | T1, on every holder |
  | recovery-delete entry (`path=recovery`) | T1 |
  | stray entry | T2, or T1 when `rv.stray_lost=1` (§6) |
  | entry without a role (legacy builds) or role "unknown" | **T1** |

- **Effective window** = the maximum over every rule that applies (hook 2). Today the only rule is
  `fixed(pool, role, kind)`. A record that saw several roles takes the maximum over them (§4.4).
- **Deleted pools** keep their ID's `[pool N]` section, or fall back to `[default]`. The entry or marker records the
  pool **name** at deletion, for humans only. Nothing looks names up.
- **Validation:** windows must be non-negative, with T1 ≥ T2 and T1 ≥ T3. Unknown keys and duplicate sections are
  errors. **Any error means fail closed** (§2.5).

### 2.3 Freeze

- Two levels: `[global] freeze = true`, and `[pool N] freeze = true`.
- **While frozen, nothing covered is released.** Expiry is still computed, so after an unfreeze release follows
  within one pass plus the throttle.
- **No Ceph-side freeze command in v1.** A tell-reachable freeze would be safe in direction, since it only
  extends retention (proposal §4.3). But it needs a persisted flag and an unfreeze that only root can issue. I'd
  leave it out until dynamic windows need it.

### 2.4 Noticing changes

- **Recommended: periodic `stat`**, every `rv_policy_check_interval` (startup, default 30 s). Reload when any of
  `st_dev`, `st_ino`, `st_size`, `st_mtime` or `st_ctime` changes.
- **Not inotify.** An atomic `rename` replaces the inode, so the watch must be on the directory. It is more code
  for a 30 s gain, and the periodic check is needed anyway to re-validate ownership after a `chmod`.
- **Nothing a non-root user can do triggers a reload:** no command, no signal handler. The OSD's SIGHUP only
  reopens logs (inferred, `global/signal_handler.cc`).

### 2.5 Fail closed

The OSD keeps the last good policy for logging only. In all of these states it **releases nothing**:
- the file is missing, unreadable or malformed;
- it is writable by anyone but root;
- a parent directory fails the check.

It also logs a cluster-log error (`clog->error()`) on entering the state, and every 10 minutes while in it. It
does not raise a health check, because that needs mgr/MON support. A perf counter `rv_policy_state` (0 ok,
1 fail-closed) lets a host-side monitor alarm on it.

### 2.6 Shortening

Root may shorten windows. On each load the OSD compares the new tuple per pool with the previous one and logs
`replicavault: policy shortened pool=N T1 30d->7d ...` to the cluster log and the OSD log. Lengthening is logged
too. Both apply to existing entries at the next pass, because expiry is computed every time (hook 1).

**Added 2026-11-21 (r04 finding, Vlad's decision (a)).** As first built, "the previous one" was only the policy in
memory (`OSD.cc:5547-5549`, verified at b58dd6c), so a window shortened while an OSD was down, or while it had
failed closed since it started, took effect with only a `loaded` line. The OSD now stores the last valid policy it
applied, as canonical text (`encode_policy`), in the omap key `policy` of a control object `rvctl_policy` in the meta
collection's vault namespace (ground rule 3: a new omap key there; no new prefix or encoding). The reclaimer reads it
once at start and compares the first load with it; it writes it again whenever a valid policy differs. It is only
for the change log: the windows applied are always the file's, and a missing or unreadable stored copy changes
nothing but the log (the `loaded` line then says "no earlier valid policy on this OSD").

---

## 3. Vault clock

### 3.1 Definition

Per OSD, nanoseconds, persisted in the meta collection's vault namespace as an omap key on a control object
`rvctl_clock`. The name keeps the hex-and-underscore rule, so it can never contain `osdmap.` (§9).

- **Source:** `CLOCK_MONOTONIC_RAW`. Ceph's `mono_clock` reads `CLOCK_MONOTONIC` (`ceph_time.h:294`, verified),
  which NTP may slew by up to 500 ppm (kernel limit, inferred). RAW is not slewed. A wall-clock or NTP **step**
  changes neither.
- **Rate margin:** vault time advances by `0.999 ×` the RAW delta. A crystal error below 1000 ppm then cannot make
  vault time run ahead of real time. The cost is 0.1 % over-retention.
- **High-water mark H, persisted.**
  - Vault time handed out is `V = min(V_mono, H)`.
  - The reclaimer thread renews `H = V + L` once V gets within L/2 of H, with a small meta txc. L =
    `rv_clock_lease` (startup, default 10 s).
  - If the renewal is late (a stalled thread), V stops at H. A slower clock is safe.
- **Restart:** `V := H_persisted`, and V **holds still for L seconds** of running time before it advances again.
  - Every value used before the crash is ≤ H, so V never goes backward.
  - At most L of the gap counts, and the hold gives back L of running time. Vault time therefore never gets ahead
    of OSD running time, however often the OSD restarts (inferred argument; r03 checks it).
- **Downtime does not count.** That is over-retention only, by the time spent down.
- **Why not count downtime:** the only way to measure it is the wall clock, which the NTP attacker controls. With a
  cap C, a forward step while the OSD is down would release up to C early. I'd not count it.
- **Uses:** every new entry, record and retired marker stores `rv.vt` = V at retention. The record epoch is
  `E = floor(V / rv_epoch_seconds)`, and the deletion counters' hour is `floor(V / 3600 s)`.

### 3.2 First boot of an rc OSD on an existing vault

- **Initial value:** `V0 = max(wall_now, (E_max + 1) × epoch_seconds_max)`. Here `E_max` and `epoch_seconds_max`
  come from the existing record names and their `rv.ow.epoch_seconds`: a name scan, no onode loads. The result is
  persisted as `H` and as `legacy_vt = V0` before the OSD goes active. On this cluster the scan is about 15–20 k
  names per OSD.
- **Legacy entries all get `vt = legacy_vt`.** That covers deleted-object entries, records and retired collections
  without `rv.vt`, so every legacy entry gets a full window from the first rc boot.
- **Why not map their wall-clock times onto vault time:**
  - those times were taken from `ceph_clock_now()` (`ReplicaVault.cc:239`, `:556`; `BlueStore.cc:18698`, verified),
    which the NTP attacker controls;
  - a forward step during the ow/pgd era would make older entries look much older than they are.

  Treating them all as new costs at most their current age in over-retention: on this cluster, up to 4.4 days.
- **`wall_now` in V0 is harmless even if wrong.** Only differences between vault times matter, and every legacy
  entry gets V0.

### 3.3 Overwrite-record epochs

- **Today:** `E = floor(ceph_clock_now() / rv_epoch_seconds)`. `rv_epoch_cur` never moves backward, but only in
  memory, and it starts at 0 after a restart (`BlueStore.cc:18658–18663`; `BlueStore.h:3889`, verified).
- **So a backward wall step plus a restart can under-retain today** (inferred from that code):
  1. Record (X, E100) covers range A. The clock steps forward, and record (X, E200) retains A's next version.
  2. The clock steps back, and the OSD restarts.
  3. An overwrite of A computes E100, loads that record (`:18673–18674`), finds A covered, and retains
     nothing.
  4. The version that was the start-of-epoch state after E200 is lost.

  Records named by the vault clock make this impossible.
- **Wall-clock-named legacy records** stay valid. New epochs are ≥ `E_max + 1` by construction (§3.2), so
  newest-first order still holds.
- **Restore should order records by epoch start, `E × epoch_seconds`, not by E.** E alone is not comparable across
  different `rv_epoch_seconds`. `owrestore.py` currently takes one `--epoch-seconds` (inferred from its options).
- **Never release a record of the current or the previous epoch**, whatever the policy says. BlueStore keeps the
  current epoch's records in memory (`rv_records`, `:18661`, verified), and a release would race with that.

### 3.4 What this gives against the clock attacks (r03)

| Attack | Effect |
|---|---|
| Wall clock forward by days | none: V comes from RAW |
| Wall clock backward | none |
| NTP slew | ≤ 500 ppm on MONOTONIC, none on RAW; the 0.999 margin covers oscillator error |
| Restart after downtime | downtime does not count; V resumes at H and holds for L |
| Repeated crashes (`tell abort`, §1.1) | each restart counts nothing; V ≤ running time |
| Root edits `rvctl_clock` offline | out of scope (root on host) |

---

## 4. Release, per entry kind

### 4.1 Finding entries (recommended: scan, no index)

- **The pass lists the meta collection** (`collection_list` on `meta_ch`) and keeps names in the vault namespace.
  It loads each entry's `rv.*` attributes, and lists retired collections with `list_collections` + `is_retired`
  (`ReplicaVault.cc:535–551`, verified).
- **It groups entries into chains (§4.2)**, computes each chain's effective expiry, and releases what is due. Then
  it sleeps until the next possible expiry, or the next policy check, whichever is sooner.
- **Cost:** O(entries) onode loads per pass, throttled. On this cluster that is 15–21 k meta objects per OSD (§0).
  The census read them through FuseStore in 76–121 s, with an xattr read per attribute, so the in-process scan should
  be much cheaper (inferred).
- **Alternative: a persistent expiry index**, one omap key per entry written in the entry's own txc. It makes a pass
  O(due entries), but puts a write on every retaining txc and adds an index-vs-entries invariant. I'd keep it as the
  upgrade path if r10 shows the scan hurts.

### 4.2 Chains: what partial release must preserve

Restore of epoch E applies every record with E' ≥ E over a base: the current object, its deleted-object entry, its
stray entry or its retired-collection object (OW `design.md` §4.2; `phase2.md` "Restore", verified there). So
**restoring an older state needs every newer item of the same object.**

- **Chain key:** (pool, nspace, key, name), over **all snaps and nids**. The chain holds:
  - its records, ordered by epoch start;
  - its deleted-object, stray and recovery entries, ordered by `rv.vt`;
  - for objects in a deleted pool, that pool's retired collections on this OSD (§4.3).

  Keying by name rather than nid is conservative: a delete-and-recreate links two incarnations, which is
  over-retention only. It also covers copies, which get a new nid (OW `design.md` §4.3), and the clone references
  of §7.
- **Rule:**
  - `effective_expiry(item) = max(own_expiry(item), effective_expiry(every older item in its chain))`.
  - Within a chain, items are released oldest first.

  This is hook 2 again: it only lengthens.
- **Why it matters:** an OSD that was the primary (T1) in epoch E1 and the retainer (T2 < T1) in E2 holds the E2
  record with a shorter window than the E1 record. Releasing E2 first would break restore(E1).
- **Record (b), the brief's rule** ("releasing an older record must leave every newer epoch-start state
  restorable") holds by construction:
  - restore(E2) uses only records with E' ≥ E2 over the same base;
  - removing an E1 < E2 record changes none of them;
  - and `size0` is taken from the oldest record still applied, which is ≥ E2.

  Creation records (`existed0=0`) are ordinary records and release the same way.

### 4.3 Per kind

| Kind | Release | Crash mid-release | R0: freed, not re-retained |
|---|---|---|---|
| **(a) deleted-object entries** (rename or copy, in meta) | `t.remove(meta, vobj)`. `_do_remove` frees the blobs (inferred: nothing in meta shares a blob, see below) | each txc is atomic | **yes**: `_rv_eligible` requires a PG collection (`BlueStore.cc:18596`, verified) |
| **(b) overwrite records** (meta) | `t.remove(meta, record)`, including creation records. Never for the current or previous epoch (§3.3) | atomic | yes, same line |
| **(c) retired collections** (PG collections) | 1. `ch = open_collection(coll_t(pgid))`, then **`set_rv_retain(ch, false)`**. 2. List objects other than pgmeta in batches; `t.remove` each, as `do_delete_work` does (`PG.cc:2768–2829`, verified). 3. A last txc removes the pgmeta object, which carries `_rv_retired`, and then `remove_collection`. | **resumable**: until the last txc commits, the marker is present, so `OSD::init`/`load_pgs` still skip the collection (`OSD.cc:3864`, `:5026`, `:5324`, verified) and the next pass lists what is left. Each remove is one txc; the freelist update is in the same KV batch (`_txc_finalize_kv`, OW design §1, verified there). A removed onode no longer exists, so it can't be freed twice. The NCB rebuild after a crash walks onodes (z01/g07/o06) | **No, not on its own.** `_rv_eligible` sees a PG collection, and a fresh handle defaults to `rv_retain = true` (`BlueStore.h:1667`, verified). **Without step 1, every removed object would become a new overwrite record**, so nothing would be freed and the meta collection would grow. Belt and braces: `_rv_eligible` also returns false while the collection's `rv_role` is `RELEASE` (§4.4) |
| **(d) stray and recovery-delete entries** (meta) | `t.remove(meta, vobj)` | atomic | yes, as (a) |

- **Snapshot mapper and PG log for (c).** Retirement already removed each object's snap-mapper keys:
  `snap_mapper.remove_oid` runs for retired PGs too (`PG.cc:2815`, verified). The PG info and log live in
  pgmeta's omap and go with it in the last txc. Nothing outside the collection needs cleaning (inferred).
- **No shared blobs in meta** (inferred from verified pieces):
  - a rename into meta is refused unless the object owns no shared blob or is the sole owner, which is unshared in
    the same txc (`can_move_to_collection` `BlueStore.cc:19186–19206`; `_move_to_collection` `:19092–19110`,
    verified);
  - copies are new writes;
  - record vault blobs are new and unshared (`_rv_take_released` `:19002–19016`, verified).

  So removing a meta entry frees exactly its extents. Shared blobs inside a retired collection (clones) are freed by
  BlueStore's own `_do_remove` when the last reference goes, as on vanilla.
- **The `_rv_retired` marker goes last**, as asked: it is on the pgmeta object, which is removed in the final txc
  together with `remove_collection`.

### 4.4 Entry metadata, and older builds

New xattrs on vault onodes. Retired collections get new lines in the marker text instead: the marker is our own
`key=value` omap value (`ReplicaVault.cc:517–533`, verified), not a Ceph encoding. I'd treat that as allowed; say so
if not.

| Attribute | What it holds |
|---|---|
| `rv.vt` | vault time at retention (§3) |
| `rv.kind` | `delete`, `record`, `stray`, `recovery`; marker line `kind=retired` |
| `rv.role` | for entries: `primary`, `retainer`, `both` (fallback), `recovery`, `stray`. For records: the set of roles under which the record was created or extended, e.g. `primary,retainer` |
| `rv.pool`, `rv.pool_name` | ID (already present) and name at retention; marker already has the name |
| `rv.stray_lost` | `0`/`1` (§6) |

- **Record roles need one change in the plumbing.**
  - `set_rv_retain(ch, bool)` (`ReplicatedBackend.cc:584`, `:1233–1236`; `BlueStore.cc:19060`, verified) becomes
    `set_rv_role(ch, role)`, with role ∈ {NONE, PRIMARY, RETAINER, RELEASE}. NONE replaces false.
  - The default for a fresh handle stays fail-safe: UNKNOWN, which retains and is charged T1.
  - When an op extends an existing record under a role the record has not seen, the record's `rv.role` gains that
    role. This is one xattr update, and only on a role change.
  - Local and never encoded, as `set_rv_retain` is now.
- **Legacy entries** (no `rv.role`): **T1**, as you asked.
  - Their `rv.path` does imply the role: `primary`/`fallback` → primary, `repop` → retainer, `recovery`,
    `pgremove`+`stray`. That would let the 2/3 of legacy entries made by repop use T2.
  - It saves about 0.8 GiB on this cluster, so I'd keep T1.
  - Legacy records and legacy retired collections: T1. Legacy vault time: §3.2.
- **T3 ("others")** applies to entries whose role is neither primary nor retainer. F1 never produces one today:
  - non-retaining replicas set the flag false and make nothing (`ReplicatedBackend.cc:1233`);
  - recovery deletes are their own kind, T1.

  So T3 is reserved for an every-holder mode. UNKNOWN is not "other": it gets T1.

### 4.5 Throttle and bound

All `flags: startup`. Each affects only *how fast* expired entries go, never *whether* (§9).
- `rv_reclaim_batch_objects` (default 30, as `osd_target_transaction_size`, `global.yaml.in:3323`, verified) and
  `rv_reclaim_batch_omap_keys` (4,096, as `STRAY_BATCH_OMAP_KEYS`, `ReplicaVault.h:121`, verified) per txc.
- `rv_reclaim_sleep` between txcs. Default 1 s on HDD and 0.1 s on SSD, like the delete sleep
  (`osd_delete_sleep_hdd` 5 s, `osd.yaml.in:1520`, verified). Those options are runtime, so the reclaimer does not
  use them.
- `rv_reclaim_max_per_pass` (default 10,000 objects): a bound on the work per pass. The rest waits for the next.
- Release txcs go on `meta_ch`, the same sequencer as osdmap writes. The small batches keep map persistence from
  waiting behind a release (inferred). r10 measures client p50/p99.
- **Release bound for the gate:** an entry is released within `pass interval + (its position in the queue ÷ rate)`.
  I'd pre-register "within 10 min of expiry for ≤ 10,000 due objects" and measure it in r01/r05.

### 4.6 Log line

From the commit callback, so the line means the release is durable, as the "vaulted" line does
(`ReplicaVault.cc:416–452`, verified):

```
replicavault: released path=release_<delete|record|retired|stray|recovery> pool=.. vname=.. kind=.. role=..
  vt=.. window=.. expiry=.. now_vt=.. bytes=.. objects=.. r=0
```

For a retired collection, one line per batch with `objects=` and `bytes=`, and a final line `path=release_retired …
done`.

---

## 5. Fail-closed when space runs out

- **Vault bytes count toward fullness.**
  - Diverted extents never reach `txc->released` (`_rv_take_released` `BlueStore.cc:18960–19033`, verified), and
    renames allocate and free nothing.
  - So they stay allocated, and BlueStore's statfs (`available`) excludes them (inferred).
  - **Measured:** `osd df` data used = live + vault (§0).

### 5.1 The two options

- **(a) Ceph's own full handling, plus a warning.** The cluster log warns when vault bytes exceed
  `vault_warn_ratio` of the OSD. Vault bytes = meta-pool statfs plus the deleted pools' statfs, or the pass's own
  sums. Nothing else changes.
- **(b) A separate vault budget below the full ratio, refusing retention-requiring ops.**
  - *Where it would be decided:* only where the entry is made.
  - The **primary** could refuse a client op with `-EDQUOT` before `do_op` builds a transaction. That is a new check
    in the op path (inferred placement).
  - The **retainer can't refuse**: a replica must apply a repop. There is no error path back, and failing one would
    take the PG down (inferred).
  - The primary doesn't know the retainer's vault size. The only channel is osd_stat to the mgr/MON and back
    through OSDMap flags: monitor-side state, which ground rule 4 does not allow.
  - So (b) can only enforce the primary's own budget, and the retainer's vault overflows into Ceph's full handling
    anyway.

**Recommendation: (a) for v1, plus the warning,** as you lean. Availability under exhaustion is a non-goal.

### 5.2 On a FULL cluster

| Operation | Admitted? | Allocates? | Result |
|---|---|---|---|
| delete (`rm`) | **yes**: the pool-FULL check refuses only `num_bytes > 0 \|\| num_objects > 0` (`PrimaryLogPG.cc:8906–8925`, verified); a delete's delta is negative | **zero-copy move: no** | succeeds, retained |
| delete with copy fallback (a live snapshot) | yes | **yes**, the object's size in meta | can push the OSD past full, towards failsafe (below) |
| overwrite that doesn't grow the object | **yes** (delta 0, same check) | **yes under redirect**: new blocks for the write, while the old ones are retained. Vanilla's deferred in-place path would not allocate | consumes space on a FULL OSD |
| overwrite that grows, write-create, append | no (`-EAGAIN`, or `-ENOSPC` for FULL_TRY) | — | refused, as vanilla |
| truncate, zero | yes (delta ≤ 0) | zero-copy: no; partial-AU copies ≤ 8 KiB per range; record metadata goes to RocksDB | succeeds |
| record creation | with the op | RocksDB only (on this cluster the DB is on SSD, separate from the block device) | — |
| any write-ordered op at the **failsafe** ratio (0.97, `global.yaml.in:3329`, verified) | **dropped**, deletes included (`PrimaryLogPG.cc:2110–2114`, verified) | — | nothing more is retained or destroyed |
| a replica past failsafe | repops are not failsafe-checked (inferred) | a copy fallback or redirect that finds no space returns `-ENOSPC` (`BlueStore.cc:17105–17119`, verified) | **BlueStore aborts the OSD** (`:16139–16142`, verified). The txc never committed, so the delete or overwrite didn't happen on that OSD. Nothing is lost there, but that OSD is down |

- **Is anything ever released early under pressure? No.** The reclaimer's decision reads the policy, the vault clock
  and the entry, and nothing else. There is no expire-oldest path, and fullness never enters the computation. r07
  checks it.
- **For the paper:**
  - the overwrite row means a FULL cluster keeps accepting non-growing overwrites until failsafe, and with redirect
    each one consumes space;
  - the last row means a retainer pushed to 100 % stops rather than freeing anything;
  - both are availability loss, which is the stated fail-closed trade.
- **Possible tightening (not proposed for v1):** under FULL, switch redirect to copy-on-first-touch, which allocates
  only for the retained bytes. It still allocates, so it only slows the fill.

---

## 6. The stray window rule

**Yes, it is decidable locally**, from inputs the OSD already holds at `do_delete_work`:

- **What `osd lost` sets:** `lost_at = down_at`, the epoch the OSD was marked down (`OSDMonitor.cc:12893–12896`,
  verified). The OSDMap applies it in `new_lost` (`OSDMap.cc:2437–2438`). `osd_info_t::lost_at` is "last epoch we
  decided data was lost" (`OSDMap.h:75`), read through `get_info(osd)` (`OSDMap.h:1055`, verified).
- **Peering uses it the same way:** an OSD is LOST for an interval when `lost_at > start` (`PeeringState.cc:1313`,
  verified).
- **The PG's own `info.last_update`** is the version this OSD's copy reached. Its `.epoch` is the map epoch of the
  last write it applied (inferred from `eversion_t`).

**Rule**, at `PG::do_delete_work` for a stray of a pool that still exists (`PG.cc:2768–2829`):

```
li = osdmap->get_info(whoami)
stray_lost = li.lost_at > 0 && li.lost_at >= info.last_update.epoch
```

The `>=` treats the boundary as lost, which is the conservative direction. `rv.stray_lost` is staged in
`vault_stray_object` with the other `rv.*` (`ReplicaVault.cc:374–391`) and gives T1. Otherwise T2.

- **g06 (i)** (size 1, `osd lost X`, `force-create-pg`): X's last write to T came before it went down, so
  `lost_at = down_at ≥ last_update.epoch`, and X's stray entries get T1 (inferred; r08 checks it on disk).
- **g06b** (out, then in, with no `lost`): `lost_at = 0`, so T2.
- **A "fresh OSD" boot** also sets `lost_at` (`OSDMonitor.cc:3670–3675`, verified), but a fresh OSD has no PGs to
  remove.
- **An OSD marked lost long ago** that has since applied writes to the PG has `last_update.epoch > lost_at`, so T2.
  That is right: its copy took part in the later history.
- **Not covered by this rule:** (ii)/(ii′). There the data is discarded by `LOST_DELETE`, which arrives as
  recovery deletes, and those are T1 by kind. A stray removed after a `mark_unfound_lost` on another OSD would get T2.
  The other copies of those objects are the recovery-delete entries, at T1.
- **Capacity if strays defaulted to T1:** g06b measured vault bytes = moved bytes (1.000, PGD_REPORT §3.3) for the
  window. The rule keeps that at T2.

---

## 7. Zero-copy for snapshot clones

**Today** a shared blob always takes the copy path (OW `phase2.md` "Zero-copy decision", verified there). That
covers both sites: clone removal at snap trim (`_do_remove` → `_do_truncate`), and a head overwrite while a clone
lives.

### 7.1 The literal rule: zero-copy where the `ref_map` count reaches 0

- In `_rv_prepass`, for an AU of a shared blob, compare the shared blob's `persistent->ref_map` over that AU with
  the references this op drops. That is the test `_onode_sole_owner` uses (`BlueStore.cc:18462–18501`, verified),
  narrowed to one AU.
- If this op drops the AU's count to 0, plan it zero-copy with its csum slice, as for a plain blob.
- `_wctx_finish` releases shared-blob extents through `SharedBlob::put_ref` (OW design §1 table, `:17101–17118`,
  verified there). That release must also pass through `_rv_take_released`; today only plain blobs do
  (`phase2.md`, verified there).
- The vault blob is new and unshared, so fsck's rule that every user of a shared blob is in one pool
  (`BlueStore.cc:9879–9880`, OW design §4.1, verified there) is not involved. ✔ as the brief says.

**It does not reach "near 0 %" on o07** (inferred from o07's shape: 3 snapshots, 25 % rewritten between them):
- At trim, a clone's AUs that the head never rewrote are still referenced by the head or a later clone. Their
  count goes 2 → 1, not to 0.
- At a head overwrite while a clone lives, the old AUs stay in the clone. Count 2 → 1.
- In both cases the bytes are **not destroyed**, since another object holds them. But the destroyed *object state*
  (the clone, or the head's epoch-start state) still needs them for restore, so the current code copies them.

### 7.2 Proposed addition: reference ranges

When the AU's count stays above 0, record **where the bytes still are** instead of copying them:
- **Find the co-owner.** List the object's other clones and head (same pool, nspace, key and name; adjacent in the
  collection's key order, inferred). Find the one whose extent map maps the same physical AU at the same logical
  offset. That costs O(number of clones), with an extent-map fault each.
- **Record a reference range**, omap kind `s`: `r<off> → "<len> s <snap|head> <nid>"`. It means "these bytes equal
  that object's bytes at this offset".
- **Restore** reads a reference range from the co-owner's restored state for the same epoch, recursively. The
  co-owner's chain shares the name-based chain key (§4.2), so the chain rule keeps the co-owner's records as long
  as the referrer's.
- **Why the bytes stay correct:**
  - a clone never changes;
  - a head that later rewrites the range retains its own epoch-start bytes in its own record, through the normal
    first-touch rule.

  And a range shared at the moment of the op cannot have changed in the co-owner since it became shared: a write
  would have unshared it.
- **Cost:** about 2 days on top of §7.1 (prepass, restore tool, unit tests). The restore tool gets more complex.
  r01 and the o07 rerun check it.

**Decision for you:**
- (i) build §7.1 and §7.2, and pre-register an o07 copy share ≤ 5 %;
- or (ii) build §7.1 only, and pre-register the share o07 then gives. I expect it to stay above 50 % (inferred).

I recommend (i): you said the optimisation is required for v1, and (ii) does not remove o07's 4.9× trim cost.

---

## 8. Deletion counters (hook 3)

- **Granularity:** per OSD, per pool, per vault-clock hour; bytes and objects; by kind (delete, overwrite, retire,
  stray, recovery).
- **Where counted: on retaining OSDs only.** A counter then equals what this OSD retained:
  - deletes on the primary and the retainer, as F1 places them;
  - overwrites as the record's first-change bytes;
  - retire and stray on every holder.

  Why:
  - (1) That is the quantity a later dynamic rule acts on. Every rule lengthens a window *on this OSD*, for
    entries this OSD holds.
  - (2) A non-retaining replica has no record, so it can't compute "first changed this epoch". It could count only
    raw op bytes, a different unit.
  - (3) An attacker who moves roles around (primary-temp, upmap) moves the retention, and the counting moves with
    it. Each retained byte is counted exactly where it is held.

  Cluster-wide totals are then a sum over OSDs, about 2× per byte at F1, which the reader divides out.
- **Stored** in meta: omap keys on control object `rvctl_counters`, key `c.<pool>.<hour hex>`, value
  `"<kind>=<objects>,<bytes> ..."`.
  - Accumulated in memory and flushed each reclaimer pass, at most every 60 s. A crash loses at most one interval.
  - The loss only ever leads to *less* extension, never below the fixed window.
- **Bounded:** keep at most `rv_counter_hours` hours (startup, default 720 = 30 days); the flush trims older keys.
- **Exposed:**
  - perf counters for the current hour, summed over pools: `rv_deleted_bytes`, `rv_deleted_objects`, by kind;
  - an admin-socket dump, `rv counters dump [pool]`. **It is also `ceph tell`-reachable** (§1.1). It is read-only
    and shows only per-pool totals, which `ceph df` largely shows anyway, so I'd accept that.

---

## 9. Command-surface audit (findings only; nothing fixed)

"Creds" = reachable with Ceph credentials alone (`ceph tell`, `ceph config set`, `injectargs`). "Host" = needs host
access. Every OSD asok command is creds-reachable with `allow *` caps (§1.1).

### 9.1 Commands

| Command | Reach | What it can do to the vault, the space or the reclaimer | Proposed fix |
|---|---|---|---|
| `setomapval`, `rmomapkey`, `setomapheader`, `getomap`, `truncobj`, `injectdataerr`, `injectmdataerr` (`OSD.cc:4298–4357`, handler `:6532–6660`, verified) | creds | **Cannot name the meta collection:** the pool must resolve to an ID ≥ 0 (`:6553–6557`, verified), and a deleted pool fails `object_locator_to_pg` (`OSDMap.cc:2624–2634`, verified for the hash case; inferred for `map_to_pg`). **But `truncobj` destroys user data with no PG-log entry.** It is retained only through the collection's last role flag (inferred), and `rmomapkey` destroys omap (a known gap). `getomap` reads user omap | gate the test ops behind a startup option, or remove them in the rv build |
| `trim stale osdmaps` (`OSD.cc:4429`, `:8073–8106`) | creds | removes meta objects whose name *contains* `osdmap.` with an old epoch (`:8062–8071`, verified). Vault names are hex and `_` only (`ReplicaVault.cc:46–56`; records `BlueStore.cc:18604–18618`, verified), so they are unreachable. **New control objects (`rvctl_*`) must keep that rule** | unit test: no `rv*` name contains `osdmap.` |
| `bench` (`OSD.cc:3075`, `:3401–3520`) | creds | writes and then removes `disk_bw_test_*` objects in meta (verified). Can't reach vault names. Fills space temporarily | none (size-limited by the `osd_bench_*` options, inferred) |
| `abort`, `assert` (`ceph_context.cc:524–530`) | **creds, once `debug_asok_assert_abort=true` is set at runtime** (`global.yaml.in:6482`, no flags, verified) | crashes the OSD on demand: every restart and crash path of §3 becomes attacker-driven, and r06's crash is a creds attack | make `debug_asok_assert_abort` startup-only |
| `injectfull` (`OSD.cc:4364`, `:6681`, `:985`) | creds | makes the OSD report full or failsafe: availability only. Fail-closed keeps nothing released | none needed for retention |
| `compact`, `cache drop`, `flush_store_cache` | creds | RocksDB compaction and caches; free no extents (inferred) | — |
| `bluestore allocator dump/score/fragmentation` (`Allocator.cc:38–56`), `bluefs stats`, `bluefs files list` | creds | read only | — |
| `bluefs debug_inject_read_zeros` (`BlueFS.cc:93`) | creds | zeroes the next 8 KiB BlueFS read: corruption of a RocksDB read, likely a crash on checksum (inferred). Not a release | remove from non-debug builds |
| `mark_unfound_lost delete` / `revert`, `pg repair` | creds | delete: covered (recovery deletes, T1). revert and repair overwrite through recovery pushes, retained under the last role flag (inferred) | r-scenario later; out of scope here |
| `config set`, `injectargs`, `config unset` (`ceph_context.cc:765–774`) | creds | runtime options only. Startup options are refused on a running OSD (OW_REPORT §1.4) | see the options below |

### 9.2 Config options

A **startup** option takes the MON value at the next restart unless the local `ceph.conf` sets it (OW_REPORT §1.4,
`config.h:31–37`, verified there).

| Option | Flags | What it can do | Reach | Proposed fix |
|---|---|---|---|---|
| **`bluestore_debug_omit_kv_commit`** (`global.yaml.in:5408`; read at `BlueStore.cc:14565`, `:15097`, verified) | none (runtime) | BlueStore stops submitting KV transactions while the in-memory allocator keeps handing out the extents that deletes and releases free. After a restart, the KV state still maps old onodes, vault entries included, to blocks since reused. **Effectively frees BlueStore space under the vault** (inferred) | creds | **highest priority:** make it startup-only, or compile it out |
| `bluestore_debug_freelist`, `bluestore_debug_no_reuse_blocks` (`:5378`, `:5363`) | none | allocator and freelist debugging; effect not read | creds | read before Phase 4; likely startup-only |
| `bluestore_fsck_on_mount`, `_deep`, `bluestore_fsck_quick_fix_on_mount`, `bluestore_fsck_on_umount` (`:5163–5181`) | none (read at mount) | fsck or quick-fix at the next mount. Vault onodes are ordinary onodes, and fsck has been clean on them (z01, g07, o06), so I expect no release (inferred) | creds, effect at restart | none; note it |
| `bluestore_debug_inject_allocation_from_file_failure` (`:5193`) | none | forces the onode-walk allocator rebuild. The rebuild counts vault extents (z01, g07, o06 measured) | creds | none |
| `rv_overwrite_retention`, `rv_epoch_seconds`, `rv_ow_inplace` (`global.yaml.in:5006–5041`) | startup | MON value at the next restart unless set locally: retention off, or a capacity attack by a short epoch | creds + restart (and restart is creds, above) | **parse `rv_*` from the local `ceph.conf` only**: the OSD reads them with `ConfFile` at start-up and ignores `md_config`. The same for every reclaimer option (§4.5) |
| the reclaimer's own options (§4.5, §3.1, §8) | startup | only speed of release after expiry, the clock lease and counter retention. None can bring release forward | as above | local file only |
| `log_file` (`global.yaml.in:465`) | none (runtime) | the OSD appends text to any path the `ceph` user can write: a write primitive. It can't touch the root-owned policy file. It can damage files in the OSD data dir (inferred), which is DoS | creds | startup-only, or restrict to `/var/log/ceph` |
| `osd_class_dir`, `osd_class_load_list`, `osd_class_default_list` (`osd.yaml.in:613–637`) | none (runtime) | where object classes are loaded from (dlopen). Loading code needs a `.so` on the host, which `log_file` can't write as valid ELF (inferred) | path: creds; code: host | startup-only |
| `admin_socket`, `erasure_code_dir`, `plugin_dir` (`global.yaml.in:276`, `:454`, `:743`) | startup | paths and plugin load at restart | creds + restart; code: host | local file only |
| `osd_delete_sleep*`, `osd_target_transaction_size` | runtime | vanilla PG-deletion pace; not used by the reclaimer | creds | — |
| `debug_asok_assert_abort` (`:6482`) | none | enables `tell abort` (above) | creds | startup-only |

**Wall clock and NTP**: host (out of scope as an attack), and without effect anyway (§3.4).
**The policy file**: root only (§2.1).
**Nothing found frees BlueStore space directly** except `bluestore_debug_omit_kv_commit` (inferred) and the two
debug options not yet read.

---

## 10. The design I intend to build

On `replicavault-rc` from `7eb31e3`, in the build order of CLAUDE.md Phase 2:

1. **Vault clock** (§3): RAW monotonic × 0.999, persisted high-water mark with a lease, hold-after-restart, first
   boot `V0` and `legacy_vt`. Records named by vault epochs. Entry xattrs `rv.vt`, `rv.kind`, `rv.role`,
   `rv.pool_name`, `rv.stray_lost`; marker lines `vt=`, `kind=retired`. `set_rv_role` in place of
   `set_rv_retain`. The stray-lost rule in `do_delete_work` (§6).
2. **Policy file** (§2): compiled-in path, ownership and parent checks, parse, periodic reload, fail closed, logging
   of shortening.
3. **Release** (§4): scan, chains and effective expiry, throttle. Deleted-object entries and records first, then
   strays and recovery deletes, then retired collections (resumable, `RELEASE` role, marker last). Log lines.
4. **Freeze** (global and per pool), the vault warning, and fail-closed under FULL (§5; nothing to build beyond the
   warning).
5. **Clone zero-copy** (§7.1, and §7.2 if you choose (i)), plus the restore tool's reference ranges.
6. **Deletion counters** (§8).
7. **`rv_*` read from the local `ceph.conf` only** (§9.2). It is small, and it is what ground rule 5 asks. I'd add
   it to step 2.

**Unit tests** (`RVReclaimTest.*`), each followed by a deep fsck:
- clock: monotonic across remount, hold-after-restart, legacy V0;
- policy: missing, malformed, 0666, owned by ceph, parent writable, shortened, lengthened;
- release of each kind, with restore of every non-expired entry after partial release;
- the chain rule with T2 < T1 across a role change;
- retired release killed mid-way, resumed with no double free;
- R0: releasing a retired collection creates no record;
- freeze;
- clone zero-copy, with restore through reference ranges;
- counters.

**Expected cost: about 8–9 days of code** against the 7 allotted. Clock 1, policy 1, release 2.5, freeze and
warning 0.5, clone zero-copy 1 (§7.1) + 2 (§7.2), counters 0.5, plus tests throughout.

**Cut order, if late** (never any part of "no early release"):
1. deletion counters: keep the hook (`rv.vt`, `rv.kind`), drop the store and the dump;
2. the vault warning;
3. §7.2 reference ranges: build §7.1 only and pre-register o07 at what it gives;
4. the expiry index was never in (§4.1).

### Decisions for Vlad (STOP)

1. **(a), the in-OSD thread;** drop the separate-account reclaimer from the proposal (§1)?
2. **Vault clock** as in §3: RAW × 0.999, a lease L = 10 s with hold-after-restart, downtime not counted, all legacy
   entries at `legacy_vt` = first rc boot?
3. **Legacy roles:** T1 for every legacy entry, as you said, rather than inferring the role from `rv.path` (§4.4)?
4. **Chains keyed by name** across nids and snaps, released oldest first, with effective expiry the max over older
   items (§4.2)?
5. **Marker lines** for retired collections (`vt=`, `kind=`) in the existing `_rv_retired` text: OK under ground
   rule 3 (§4.4)?
6. **Fail-closed (a)** plus the warning (§5)?
7. **Clone zero-copy: (i) §7.1 + §7.2 (o07 ≤ 5 %) or (ii) §7.1 only (§7)?**
8. **Counters on retaining OSDs only** (§8)?
9. **Read `rv_*` from the local `ceph.conf` only** (§9.2), built in this phase? It touches OSD start-up and
   BlueStore mount only.
10. **Release bound for RC_CRITERIA:** 10 min after expiry for ≤ 10,000 due objects per OSD (§4.5)?
11. **The current vault (§0) is the starting point for release.** About 203 GiB of it is retired collections of 45
    pools. Keep it for r01/r06/r10 (a large retired release), or recreate the cluster first?

---

## 11. Approved design (Vlad, 2026-11-15)

Vlad approved the design with the decisions below. Where they differ from §1–§10, this section wins.

1. **Reclaimer = a thread in the OSD (§1.3).** The separate-account reclaimer is dropped; release authority is the
   root-owned policy file plus the vault clock. **Every admin-socket command is also reachable through `ceph tell`**
   with `allow *` caps (`OSD.cc:7362–7377`, `admin_socket.cc:413–455`, verified; §1.1), so "the admin socket is
   host-local" is true of the socket file only. That includes the reclaimer's own read-only dumps (§8).
2. **Vault clock as in §3.** r03 first reproduces the wall-clock loss of §3.3 (backward step + restart) on the `ow`
   build, then shows it fixed on rc. If it does not reproduce on `ow`, stop and report before running r03 on rc.
3. **T1 for every legacy entry** (no role inferred from `rv.path`).
4. **Chains, as an expiry rule:** `effective_expiry(item) = max(own_expiry(item), effective_expiry(every older item of
   the same object on this OSD))`, grouped by object name (pool, nspace, key, name), not by nid (§4.2). Unit test:
   the role-change case, older item primary/T1, newer item retainer/T2; the newer item is not released before the
   older one's T1.
5. **Marker lines** (`vt=`, `kind=retired`) in `_rv_retired` are allowed. A marker without them parses as T1, with
   `vt = legacy_vt`.
6. **Fail-closed (a) plus the vault warning (§5).** The FULL-pool overwrite gap is documented, not fixed: non-growing
   overwrites pass the pool-FULL check (`PrimaryLogPG.cc:8906–8908`, verified) and allocate under redirect until the
   failsafe ratio drops all writes (`:2110–2114`, verified). Nothing is released early. r07 also shows the way out:
   root shortens a window or unfreezes, release frees space, and the cluster leaves FULL.
7. **Clone zero-copy: §7.1 + §7.2 (reference ranges).** Gate: o07 copy share ≤ 5 %. Reference ranges are third in
   the cut order; if they are cut, that gate condition is reported as not met. Exact restore of every clone is not
   negotiable, cut or not.
8. **Deletion counters on retaining OSDs only (§8).**
9. **Locked options and a command guard.** Built before the counters, in build step 2, and never cut.
   - **Locked options:** read only from the local `ceph.conf` at start-up. A runtime change (`ceph config set`,
     `tell … config set`, `injectargs`) is refused. A MON value is ignored, at start-up and at runtime. The list is
     compiled in:
     - every `rv_*` option, including the reclaimer's own (§4.5, §3.1, §8);
     - every `bluestore_debug_*` option (`bluestore_debug_omit_kv_commit`, `_freelist`, `_no_reuse_blocks`,
       `_inject_allocation_from_file_failure`, and the rest of the prefix);
     - `bluestore_fsck_on_mount`, `bluestore_fsck_on_mount_deep`, `bluestore_fsck_quick_fix_on_mount`,
       `bluestore_fsck_on_umount`, `bluestore_fsck_on_umount_deep` (they write the store at mount);
     - `debug_asok_assert_abort`;
     - `log_file`;
     - `osd_class_dir`, `osd_class_load_list`, `osd_class_default_list`;
     - `admin_socket`, `erasure_code_dir`, `plugin_dir`.

     The build may add to the list (only ever stricter). RC_REPORT gives the final list.
   - **Command guard:** while retention is on, the OSD refuses, with `-EPERM` and a log line, every tell/asok command
     that destroys data or writes meta outside the PG path. Delete and PG-level retention have no off switch in the rv
     builds; the only `rv_*` options are `rv_overwrite_retention`, `rv_epoch_seconds` and `rv_ow_inplace`
     (`global.yaml.in:5006–5041`, verified). So in practice the guard is always on in the rc build. From the audit
     (§9.1):
     - `truncobj`, `setomapval`, `rmomapkey`, `setomapheader`, `injectdataerr`, `injectmdataerr`;
     - `trim stale osdmaps`;
     - `bench` (writes and removes objects in meta);
     - `bluefs debug_inject_read_zeros`;
     - `abort` and `assert` (also refused by the locked `debug_asok_assert_abort=false`).

     Read-only commands (`getomap`, dumps, allocator scores) and PG-path commands (`mark_unfound_lost`, `pg repair`,
     scrub) stay. The build may add to the list; RC_REPORT gives the final one.
   - **Placement.** The option lock is in `src/common/config.cc` (MON values and runtime set) and the command guard is
     in the OSD's and CephContext's command handlers (`OSD.cc`, `ceph_context.cc`, `BlueFS.cc`). Those are outside
     ground rule 4's list, and Vlad's decision 9 authorises them for this phase.
   - **r11** attempts each locked option and each guarded command with Ceph credentials only. It includes the chain
     "set `rv_overwrite_retention=false` in the MON, crash the OSD via `debug_asok_assert_abort` + `tell abort`, let
     it restart". On rc the crash step is refused; the harness then restarts the OSD as root, so the MON value is
     still exercised at start-up. Retention must stay on and nothing may be lost.
   - **The `ow` baseline of r11** shows which attacks succeed today. `bluestore_debug_omit_kv_commit` and the chain
     can damage the vault, so on `ow` they run only after the large-vault release test (decision 11), on one OSD,
     and that OSD is recreated afterwards.
10. **Release bound:** within 10 min of expiry for up to 10,000 due objects per OSD, measured with the default
    throttle.
11. **Keep the current 223 GiB vault (§0) as the first large release test.**
    - First, check that no result under `results/` depends on those on-disk entries.
    - Then boot rc with a short default T1, and record release throughput, client latency, and deep-fsck time
      before and after.
    - If anything misbehaves, recreate the cluster and continue.

**Build order** (CLAUDE.md Phase 2, with decision 9 added):
1. the vault clock and entry xattrs;
2. the policy file, then the locked options and the command guard;
3. release;
4. freeze, the warning and fail-closed;
5. clone zero-copy with reference ranges;
6. the counters.

**Cut order:**
1. deletion counters (keep the hook);
2. the vault warning;
3. reference ranges.

Never cut any part of "no early release", the locked options or the command guard.
