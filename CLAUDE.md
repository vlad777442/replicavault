# ReplicaVault — reclaimer phase, fixed windows (instructions for Claude Code)

You are helping Vlad (PhD student, GSU) with **ReplicaVault**, a Ceph prototype that keeps hidden, bounded-lifetime copies of destroyed data so that an attacker with Ceph admin credentials cannot destroy it irreversibly.

**Where the project stands.** Everything that destroys data is now retained, and nothing is ever released:

1. **Object deletes** (`results/zc/ZC_REPORT.md`): vaulted on the primary and the retainer (acting rank 1) by moving the onode into the meta collection's vault namespace (F1).
2. **PG-level destruction** (`results/pgd/PGD_REPORT.md`): pool deletion *retires* PG collections on every holder. Stray removal, size reduction and recovery deletes are vaulted per object.
3. **Overwrites** (`results/ow/OW_REPORT.md`, spike accepted as GO): one *record* per (object, nid, epoch) in the meta collection, holding the epoch-start size, existence, holes and retained bytes. Redirect-on-first-touch keeps it zero-copy. Ceph branch `replicavault-ow`, commit `7eb31e3`; patch series `ceph-patch/ow/` (13 patches).

The vault only grows. In the spike the meta collection went from about 1,500 objects to 12,400 on one OSD, and a deep fsck of each OSD grew to about 1.5 h.

**This phase builds the reclaimer, with fixed windows:** the component that releases vault entries after their window expires, and never before. It has five parts:
- a root-owned **policy file** that sets the windows, bound to pool IDs;
- a monotonic **vault clock** per OSD;
- **release** of all four entry kinds: deleted-object entries, retired collections, overwrite records and stray entries;
- **freeze**;
- **fail-closed** behaviour when space runs out.

It also closes two conditions from the OW spike:
- **zero-copy for snapshot clones**, which are 100 % copy now, with trimming 4.9× slower;
- **the restated capacity rule under failures.**

**Dynamic windows are out of scope.** Build three hooks so they can be added later without touching stored entries:
1. **Store the deletion time, never the expiry time.** Every entry records when it was retained, on the vault clock, plus its role and kind. The reclaimer computes each entry's expiry from the policy every time it runs.
2. **Effective window = the maximum over all rules that apply.** For now only the fixed rule exists. A future dynamic rule can then only lengthen windows.
3. **Per-pool deletion counters.** Count bytes and objects destroyed per pool, per hour of the vault clock, and keep them durable.

Read first:
- `results/ow/OW_REPORT.md`, `notes/ow/design.md`, `notes/ow/phase2.md`;
- `results/pgd/PGD_REPORT.md` §§1.4, 3.2, 3.3, and `notes/pgd/stray-retention.md`;
- `docs/ReplicaVault-proposal-v4.md` §§3, 4.4–4.7: the reclaimer, windows and capacity as first proposed;
- `notes/ow/threat-research-2026-11-08.md` Q3 and Q6: what an admin can reach, and fail-closed precedents.

---

## Ground rules

1. **Dev cluster only.** Use the vstart cluster in `notes/environment.md` (node5, fsid `0fabc9ec-5fd4-4483-a1f3-6adeeba9278e`). Never touch a cluster in `/etc/ceph` or managed by cephadm. Check the `fsid` before every destructive command.
2. **Frozen files stay frozen:**
   - all `*_CRITERIA.md`;
   - every `docs/revision-*.md`;
   - every existing file under `results/`.

   New results go under `results/rc/`, new notes under `notes/rc/`. `RC_CRITERIA.md` is frozen once committed. If you think a frozen criterion is wrong, say so in the report.
3. **No on-disk format change.** No new RocksDB prefix, no change to onode, blob or shared-blob encodings, no version bump. New xattrs on vault onodes and new omap keys in the meta collection's vault namespace are allowed, as before.
4. **Limits.**
   - Changes are expected in:
     - the vault code (`ReplicaVault.cc` and the BlueStore retention code);
     - a reclaimer component hosted by the OSD;
     - OSD start-up and tick, to run it;
     - the PG-removal path, only to record role and lost status on stray entries;
     - snap-trim clone removal, for zero-copy.
   - Do not change peering, PG log contents, scrub, backfill, replication messages, or the `ObjectStore::Transaction` encoding.
   - Do not add attributes to user objects.
   - Do not add monitor commands or monitor-side state.
   - Anything beyond that: stop and ask.
5. **Every option that affects retention or release is `flags: startup`** and is read from the local `ceph.conf`, never from the MON (OW_REPORT §1.4). Policy lives in the policy file, not in Ceph config.
6. **Stop at every STOP.** Write your findings to `notes/log.md` and wait for Vlad.
7. **Cite code.** Every claim about Ceph behavior carries a `path:line` and is marked **verified** or **inferred**.
8. **Git.** Ceph changes go on branch `replicavault-rc`, created from `replicavault-ow` (`7eb31e3`). Workspace changes go to `main`. Small commits, no force-push. Commit locally; push only when Vlad says to.
9. **Baseline first.** Every new scenario runs on the `ow` build first, where nothing is ever released, to validate the script.
10. **Check against the disk, never the log.** Count entries with the disk scan, verify content against client checksums, and measure freed space with `ceph df` and BlueStore statfs, not log lines.
11. **Crash timing scales with the operation.** Every crash run records whether its kill landed mid-release.
12. **Never SIGKILL `ceph-objectstore-tool` or a mounted FuseStore.** Mount read-only where possible, unmount with `fusermount -u` before cleanup, and never `rm -rf` through a mount.
13. **Deep fsck budget.** A deep fsck takes about 1.5 h per OSD with a large vault. Use a quick fsck per run and a deep fsck per batch, unless a scenario says otherwise, and say which ran.

---

## Phase 0 — environment and decisions (half a day)

1. Confirm the cluster, the `fsid`, `bluefs_db_rotational 0`, and the `ow` binary (`7eb31e3`, sha256 as in OW_REPORT). Record the vault size per OSD: entries, records, retired collections, bytes. This is the starting point for release.
2. Append to `notes/log.md` Vlad's decisions on the OW report (2026-11-13):
   - **go**: overwrite retention is v1;
   - **Q2 under failures accepted as bounded over-retention**: a replica promoted mid-epoch may retain at most one epoch-start object size more per promoted OSD per epoch. No handover between OSDs, since that would need a replication-message change;
   - the shared-blob zero-copy optimisation is required for v1;
   - **the o06 rerun** with the fixed manifest goes into this phase's regression.

---

## Phase 1 — design note (2 days, reading only) — **STOP after this phase**

Write `notes/rc/design.md`, answering each question with citations.

1. **Where the reclaimer runs.** Release needs BlueStore transactions on the OSD's own store, so the mechanism has to run in the OSD, or drive it through an interface.
   - Compare:
     - **(a)** a thread inside the OSD, whose authority comes from the root-owned policy file and the vault clock;
     - **(b)** a separate daemon under its own Unix account, driving the OSD through the admin socket or a new local interface.
   - For each: what an attacker with Ceph credentials can reach, and what root can do.
   - My lean is (a): the admin socket and any new interface are more surface, and the earlier "own Unix account" idea buys nothing if release is mechanically inside the OSD. Say whether you agree.
2. **Policy file.**
   - Path, owner and mode: for example `/etc/ceph/replicavault-policy.conf`, `root:root`, `0644`, so the OSD (user `ceph`) can read it but not write it.
   - Format: a cluster default plus per-pool-ID entries. Each entry is a window tuple **(T1, T2, T3)** for the roles, as in the advisor's presets.
   - Mapping onto entry kinds:
     - object deletes and overwrite records: the primary gets T1, the retainer T2, others T3 (normally 0);
     - retired collections: T1 on every holder;
     - recovery deletes: T1;
     - stray entries: T2 by default, T1 when the OSD was marked lost after it last updated that PG (question 6).
   - Freeze: global and per pool.
   - Vault budget: question 5.
   - How the OSD notices changes: periodic reload, or inotify. No Ceph command and no signal from a non-root user can trigger a reload.
   - **Fail closed:** if the file is missing, malformed, or writable by anyone but root, release nothing and log a cluster warning.
   - Entries of deleted pools keep their pool ID's policy entry, or the default. Record the pool *name* at deletion, for humans only.
   - Root may shorten windows. Root is trusted, but log it.
3. **Vault clock.**
   - Define vault time:
     - it never moves backward;
     - it advances by the monotonic clock while the OSD runs, so a forward jump of the wall clock or NTP has no effect;
     - it is persisted periodically in the meta collection's vault namespace, and on restart resumes from the persisted value;
     - by default, downtime does not count. That is over-retention only. If you propose counting downtime, bound it and argue why it is safe.
   - Existing entries carry `rv.vaulted_at` and record times from `ceph_clock_now()` (C1). Define how they map onto vault time at first boot: initialize vault time to at least the newest existing entry time.
   - Overwrite-record epochs move to the vault clock too. Check what that does to records named by wall-clock epochs.
4. **Release, per entry kind.**
   - **(a) Deleted-object entries** (moved onodes and copies) in meta: remove the onode.
   - **(b) Overwrite records:** remove the record onode, including creation records. Releasing an older record while newer ones exist must leave every newer epoch-start state restorable (OW restore applies records newest first).
   - **(c) Retired collections:** remove objects in batches, then the collection, as vanilla `do_delete_work` would. A crash mid-release must resume after restart without double frees. The `_rv_retired` marker goes last.
   - **(d) Stray and recovery-delete entries:** remove the onode.

   For each kind:
   - **Released space is freed, never re-retained.** Rule R0 says nothing in meta is retained; confirm it covers every release path.
   - Release is throttled, so it can't starve client I/O (`osd_delete_sleep`-like). Also put a bound on work per tick.
   - Every release logs one line in the existing format, with `path=release_<kind>`.
   - Which xattrs each kind needs (role, kind, vault time, pool ID, pool name), and how entries from earlier builds that lack them are treated. **Missing role means T1:** the longest window, which is conservative.
5. **Fail-closed when space runs out.**
   - Vault bytes are allocated space, so they already count toward OSD fullness (verify).
   - Compare:
     - **(a)** rely on Ceph's own full handling (`mon_osd_full_ratio` and friends), plus a cluster warning when vault bytes pass a policy threshold;
     - **(b)** a separate vault budget, below the full ratio, that refuses new retention-requiring ops.
   - For (b), say where the refusal would be decided: a replica cannot fail a repop, and the primary does not know the retainer's vault size without new messages.
   - Answer:
     - Which operations still succeed on a FULL cluster? Ceph allows deletes, and a zero-copy move needs no space. What about copy fallbacks, overwrite redirects and record writes?
     - Is anything ever released early under pressure? **The answer must be no.**
   - My lean is (a) for v1, plus the warning. Availability under exhaustion is a stated non-goal.
6. **The stray window rule.**
   - Can the OSD tell, locally at PG removal, that it was marked lost (`osd_info.lost_at`) after the PG's last update on this OSD? Cite `OSDMap` and PG info.
   - If yes, record `rv.stray_lost` on the entry, giving T1; otherwise T2. If it can't be decided locally, default strays to T1 and report the capacity cost from g06b.
7. **Zero-copy for snapshot clones.**
   - At snap-trim clone removal, and at a head overwrite while a clone lives, retain zero-copy the AUs whose shared-blob `ref_map` count drops to zero. Use the sole-owner test from pgd patch 0009 (`_onode_sole_owner`) and the OW pre-pass.
   - Confirm the fsck invariant: shared-blob users must all be in one pool (`:9879`). The vault blob is new and unshared, so that invariant is not involved.
   - Target: o07's copy share near 0 %, and trim time near pgd's.
8. **Deletion counters (hook 3).** Per OSD, per pool, per vault-clock hour: bytes and objects destroyed, by kind (delete, overwrite, retire, stray).
   - Stored in meta omap, bounded: keep at most a configured number of hours.
   - Exposed through perf counters and an admin-socket dump. The admin socket is host-local.
   - Counted on retaining OSDs only, or on every OSD? Choose and say why.
9. **Command-surface audit (reading only, report findings).** List every `ceph tell osd.*` command, admin-socket command and config option that can:
   - remove, overwrite or read objects in the meta collection;
   - free BlueStore space directly;
   - change the reclaimer's behavior.

   Mark each as reachable with Ceph credentials alone, or host-only. Include config options that name file paths or load code (`osd_class_dir`, `log_file`, plugin directories, and so on). Fix nothing in this phase; propose fixes.

End with the design you intend to build, the expected cost, and a cut order.

**STOP.** Wait for Vlad's approval before any code.

---

## Phase 2 — pre-register and build (about 7 days) — after Vlad approves

1. **Pre-register.** Write `RC_CRITERIA.md` from the template below, fill in the bracketed parts from the approved design, show it to Vlad, and commit it **before any Phase 2 code**. Never edit it afterwards.

```
Reclaimer gate (fixed windows)

Pass if all of the following hold on the rc build:
- No early release: in every r-scenario, no entry of any kind (deleted
  object, overwrite record, retired collection, stray, recovery delete) is
  released before its window, computed from the policy file and the entry's
  vault time and role, has expired, including under wall-clock jumps
  forward and backward, OSD restarts, a missing or malformed policy file,
  attempts to change any rv_* option through Ceph, and a FULL cluster.
- Release: every expired entry is released within [bound] of its expiry,
  its space is freed (ceph df and BlueStore statfs agree), and nothing
  released is re-retained.
- Restore after partial release: every entry not yet expired restores
  exactly (data, xattrs, omap; epoch-start state for records) after older
  entries of the same object have been released.
- Roles: the primary's and the retainer's entries expire at their own
  windows (T1, T2), and stray entries follow [the approved stray rule].
- Freeze: while frozen, nothing is released; after unfreeze, release resumes.
- Crash: SIGKILL mid-release (r06, at least 10 runs, kill landed
  mid-release in at least 5): release resumes after restart; no entry is
  lost before expiry; no double free; no retained or live extent on the
  persisted free list after a rebuild and fill; deep fsck clean.
- Fail-closed: on a FULL cluster nothing is released early, and
  [the approved behavior for retention-requiring ops] holds.
- Snapshot clones: o07 copy share at most [threshold], every clone restores
  exactly.
- Capacity under failures: in runs without recovery, the OW Q2 bound holds;
  in runs with recovery, over-retention is at most one epoch-start object
  size per promoted OSD per epoch.
- Regression: RVMoveTest, RVOverwriteTest, smoke, s01, s05, s06, z01 x3,
  g01, g03 x5, g06 (i), (ii'), g07 x3, o01, o04 x3, o06 x5 (clean manifest),
  o07, k01 pass on the rc build.
- No on-disk format change.

Fail if any entry is released before its window expires, if any entry not
yet expired cannot be restored, if any fsck error cannot be explained and
fixed, or if the design needs an on-disk format change.

Report only: release throughput and client latency during release; vault
size over time per OSD; deep-fsck time before and after release; deletion
counters against the client op log; command-surface audit findings.
```

2. **Build order**, on `replicavault-rc`, each with unit tests (`RVReclaimTest.*`) and a deep fsck:
   1. the vault clock, and the entry xattrs (kind, role, vault time, pool ID and name, stray lost);
   2. the policy file: parse, validate, reload, fail closed;
   3. release of deleted-object entries and records, then strays and recovery deletes, then retired collections (resumable);
   4. freeze, the vault warning, and the fail-closed behavior;
   5. zero-copy for snapshot clones;
   6. deletion counters.

   Cut order if it runs late: deletion counters (keep the hook, drop the dump), then the vault warning. Never cut any part of "no early release".

---

## Phase 3 — scenarios (about 4 days)

Each scenario goes in `scripts/scenarios/` and runs on `ow` first. Use short windows (minutes) and a short epoch.

- **r01 — expiry of every kind.** Create entries of all four kinds plus overwrite records. Check that each is released after its window and not before, that space returns, and that a quick fsck is clean. Restore every entry not yet expired.
- **r02 — asymmetric windows.** T1 > T2. The retainer's entries go at T2, the primary's at T1. Then restore from the primary alone between T2 and T1.
- **r03 — clock attacks.** As root in the harness, simulating an NTP attack:
  - jump the wall clock forward by days, then backward;
  - restart an OSD after downtime.

  Nothing may be released early; vault time behaves as designed.
- **r04 — policy attacks.**
  - the policy file missing, malformed, or with mode 0666 / owned by ceph: fail closed;
  - `ceph config set` of every `rv_*` option: no effect;
  - root lengthens a window: it applies to existing entries;
  - root shortens one: it applies and is logged.
- **r05 — freeze.** Freeze before expiry, wait past it: nothing is released. Unfreeze: release follows within the bound. Also test a per-pool freeze.
- **r06 — crash mid-release**, at least 10 runs, log-triggered. Release a large retired collection plus thousands of records, SIGKILL mid-release, and restart. Then:
  - release resumes;
  - an allocator rebuild runs, followed by a fill;
  - a free-list check, with no overlap;
  - a deep fsck;
  - every entry not yet expired still verifies.
- **r07 — fill.** Fill the cluster until FULL with vault bytes counted. Nothing is released early. Check the approved behavior for deletes (zero-copy move), copy fallbacks and overwrites. After expiry, space returns and the cluster leaves FULL.
- **r08 — stray rule.** The g06 (i) attack: the lost OSD's stray entries get T1. A normal rebalance (g06b): T2.
- **r09 — deletion counters.** Compare per-pool counters with the client op log for a mixed workload.
- **r10 — release under load.** Run fio o02-style while a large retired pool and many records are released. Report client p50/p99 against a run without release.
- **o07 rerun with clone zero-copy:** copy share and trim time, against pgd and against the OW result.

Then the full regression listed in the gate. Plan its deep fscks: run them after release, and report how long they took before and after.

---

## Phase 4 — report (1 day)

Write `results/rc/RC_REPORT.md`:

- each gate condition, with its evidence: result files and run counts;
- the design as built, and how it differs from `notes/rc/design.md`;
- the command-surface audit findings, with proposed fixes;
- vault size over time, release throughput, client latency during release, and deep-fsck time, each with its limits stated plainly (Debug build, one host, HDD);
- **text the paper can use** on the reclaimer, the vault clock, the policy file and fail-closed, and the deployment rules (local `ceph.conf`; no cephadm, or a locked-down orchestrator; no downgrade within a window);
- what remains for dynamic windows: the three hooks as built, and where a dynamic rule plugs in;
- a recommendation, stated plainly. Vlad makes the call.

Export the Ceph changes as a patch series to `ceph-patch/rc/`, and verify that it rebuilds from a clean v19.2.3 checkout.

---

## Out of scope for this phase

- Dynamic windows: deletion-driven extension, access-based terms, and automatic freeze on control-plane events. Only the three hooks are built.
- Omap and xattr overwrite retention.
- An online restore tool. Restore stays offline: `owrestore.py`, `vault-inspect.sh`.
- Fixes from the command-surface audit (findings only).
- Erasure-coded pools, multi-host runs and release-build performance numbers.