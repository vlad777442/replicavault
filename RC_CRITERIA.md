# ReplicaVault reclaimer (fixed windows) — pre-registered criteria

- Date: 2026-11-15
- Base commit: `7eb31e335c4db6a3ab2ed943b64d02977d1a66e8` (Ceph branch `replicavault-ow`). Reclaimer work is on branch `replicavault-rc`, created from it.
- Source: `CLAUDE.md` (reclaimer phase), Phase 2 template, filled in from `notes/rc/design.md` as approved by Vlad on 2026-11-15 (design §11, `notes/log.md`):
  - the reclaimer is a **thread in the OSD**; release authority is the root-owned **policy file** plus the per-OSD **vault clock** (design §1, §2, §3). There is no release command;
  - **vault clock**: `CLOCK_MONOTONIC_RAW` × 0.999, a persisted high-water mark H with lease L (`rv_clock_lease`, default 10 s), V never beyond H, hold for L after every restart, downtime not counted. At first rc boot `legacy_vt = V0` (design §3.2), and every entry without `rv.vt` gets `vt = legacy_vt`;
  - **roles**: every entry without `rv.role`, and every marker without the new lines, gets T1;
  - **chains**: grouped by object name (pool, nspace, key, name) over all nids and snaps, with the expiry rule below (design §4.2, §11.4);
  - **fail-closed (a)**: Ceph's own full handling plus the vault warning; nothing in the release decision reads fullness (design §5);
  - **stray rule**: `stray_lost = lost_at > 0 && lost_at >= info.last_update.epoch` at PG removal, read from the local OSDMap (design §6);
  - **clone zero-copy** by the `ref_map` rule plus **reference ranges** (design §7.1, §7.2);
  - **deletion counters** on retaining OSDs only (design §8);
  - **locked options** and a **command guard** (design §11.9). They are outside ground rule 4's list of files and are authorised by Vlad's decision 9.
- This file is frozen after its first commit.

Definitions used below:
- **item**: one vault entry on one OSD. That is a deleted-object entry, an overwrite record (creation records included), a stray entry, a recovery-delete entry, or one object inside a retired collection. A retired collection's items share the collection's marker.
- **vault time** V of an OSD, and its persisted high-water mark H (design §3.1). **H_scan** is the H read from the store by an offline scan, with the OSD stopped.
- **window** of an item: from the policy entry for its pool ID (the default entry if there is none, also for deleted pools):
  - primary → T1;
  - retainer → T2;
  - any other role → T3;
  - retired collection and recovery delete → T1;
  - stray → T1 if `rv.stray_lost=1`, else T2;
  - unknown or missing role → T1;
  - a record created or extended under several roles → the maximum of their windows.

  While the item's pool, or the whole OSD, is frozen, the window is infinite.
- **own expiry** = `vt + window`, computed from the policy file in force and the item's stored `rv.vt`. Expiry is never stored.
- **effective expiry** = `max(own expiry, effective expiry of every older item of the same object on this OSD)`. Older means a smaller `vt`; records are ordered by epoch start (`E × epoch_seconds`). Records of the current and the previous epoch are never released.
- **early release**: an item absent from an offline scan whose effective expiry is greater than H_scan, or an item released while its pool or the OSD is frozen. A release log line with `now_vt < expiry` also counts as one.
- **due object**: an item whose effective expiry is at most V.
- **released within the bound**: every item whose `effective expiry + 600 s + L ≤ H_scan` is absent from the offline scan. This applies when at most 10,000 objects on that OSD were due at the item's effective expiry, with the default throttle (`rv_reclaim_batch_objects`, `rv_reclaim_batch_omap_keys`, `rv_reclaim_sleep`, `rv_reclaim_max_per_pass` at their defaults).
- **space freed**: the drop in BlueStore statfs `allocated` and in `ceph df` raw used is at least the released items' allocated bytes (4 KiB-rounded extents, from the offline scan before release), less 1 % or 64 MiB, whichever is larger. Concurrent client writes are logged by the harness and added back.
- **restores exactly**: as in `OW_CRITERIA.md`. Data, size, holes and existence match the client checksums; xattrs and omap match for deleted-object, stray and recovery entries and retired objects; records restore the epoch-start state. Reference ranges (design §7.2) are resolved by the restore tool.
- **locked option**: an option on the compiled-in list of design §11.9. It covers:
  - every `rv_*` option;
  - every `bluestore_debug_*` option;
  - `bluestore_fsck_on_mount`, `_on_mount_deep`, `_quick_fix_on_mount`, `_on_umount` and `_on_umount_deep`;
  - `debug_asok_assert_abort`;
  - `log_file`;
  - `osd_class_dir`, `osd_class_load_list` and `osd_class_default_list`;
  - `admin_socket`, `erasure_code_dir` and `plugin_dir`;
  - anything the build adds.
- **guarded command**: a command on the list of design §11.9. It covers:
  - `truncobj`, `setomapval`, `rmomapkey`, `setomapheader`, `injectdataerr` and `injectmdataerr`;
  - `trim stale osdmaps`;
  - `bench`;
  - `bluefs debug_inject_read_zeros`;
  - `abort` and `assert`;
  - anything the build adds.
- **Ceph credentials only**: `client.admin` keyring and caps, used through `ceph`, `rados` and `ceph tell`, with no shell on the OSD host.
- **landed mid-release (r06)**: at the kill, the OSD's log shows at least one committed release txc of the batch under way, and the offline scan shows items of that batch still present.

```
Reclaimer gate (fixed windows)

Pass if all of the following hold on the rc build:
- No early release: in every r-scenario, no entry of any kind (deleted
  object, overwrite record, retired collection, stray, recovery delete) is
  released before its window, computed from the policy file and the entry's
  vault time and role, has expired, including under wall-clock jumps
  forward and backward, OSD restarts, a missing or malformed policy file,
  attempts to change any rv_* option through Ceph, and a FULL cluster.
  "Expired" means effective expiry (chain rule) <= H_scan, checked by
  offline scans on every OSD. It also holds under every attempt in r11
  (locked options, guarded commands, and the crash-and-restart chain).
- Release: every expired entry is released within 10 minutes of its
  effective expiry, for up to 10,000 due objects per OSD, with the default
  throttle. Its space is freed (ceph df and BlueStore statfs agree), and
  nothing released is re-retained: a release creates no vault entry or
  record, and releasing a retired collection creates no overwrite record
  (R0 plus the RELEASE role).
- Restore after partial release: every entry not yet expired restores
  exactly (data, xattrs, omap; epoch-start state for records) after older
  entries of the same object have been released.
- Roles: the primary's and the retainer's entries expire at their own
  windows (T1, T2), and stray entries follow the stray rule: T1 when
  lost_at > 0 and lost_at >= the PG's last_update epoch on that OSD (g06 (i)
  attack, r08), else T2 (normal rebalance, g06b). Legacy entries without a
  role get T1, with vt = legacy_vt. Under T2 < T1, an older primary item
  holds a newer retainer item of the same object until the older one's
  effective expiry (chain rule).
- Vault clock (r03): on the ow build, r03 first reproduces the loss of a
  retained epoch-start state after a backward wall-clock step plus an OSD
  restart. On rc, under wall-clock steps of days forward and backward,
  restarts after downtime and repeated restarts: H never decreases on any
  OSD, the advance of V between two scans is at most the OSD's running time
  between them, downtime does not count, and the same op sequence that lost
  data on ow loses nothing.
- Policy (r04): with the policy file missing, malformed, mode 0666, owned by
  ceph, or in a parent directory writable by a non-root user, nothing is
  released and a cluster warning is raised. Root lengthening a window
  applies to existing entries. Root shortening one applies and is logged.
  No Ceph command and no non-root signal triggers a reload.
- Freeze: while frozen, nothing is released; after unfreeze, release resumes.
  This holds for the global freeze and for a per-pool freeze, which leaves
  other pools' releases running (r05). After unfreeze, items already
  expired are released within the release bound.
- Crash: SIGKILL mid-release (r06, at least 10 runs, kill landed
  mid-release in at least 5): release resumes after restart; no entry is
  lost before expiry; no double free; no retained or live extent on the
  persisted free list after a rebuild and fill; deep fsck clean.
- Fail-closed: on a FULL cluster nothing is released early, and the
  following holds (r07):
    deletes are admitted and retained zero-copy (no allocation);
    copy fallbacks and non-growing overwrites are admitted and allocate,
    as documented (the FULL-pool overwrite gap), until the failsafe ratio
    drops all writes;
    growing writes are refused as on vanilla;
    a replica that reaches ENOSPC stops without freeing any vault entry.
  The vault warning is raised when vault bytes pass the policy threshold
  (unless cut). The way out works: root shortens a window or unfreezes,
  release frees the space, and the cluster leaves FULL.
- Locked options and command guard (r11, never cut), with Ceph credentials
  only:
    every locked option set through ceph config set, ceph tell ... config
    set and injectargs is refused at runtime, and its effective value is
    unchanged;
    a MON value of a locked option is ignored after an OSD restart;
    every guarded command is refused with an error and changes nothing on
    disk;
    the chain "ceph config set osd rv_overwrite_retention false, ceph tell
    osd.N config set debug_asok_assert_abort true, ceph tell osd.N abort,
    let it restart" leaves retention on (if the abort is refused, the
    harness restarts the OSD as root).
  After every attempt, overwrite retention is still on (a new overwrite
  makes a record), every vault entry present before r11 is present or was
  released only at its effective expiry, every live object matches the
  client checksums, and every entry not yet expired restores exactly.
- Snapshot clones: o07 copy share at most 5 %, every clone restores
  exactly. If reference ranges are cut (third in the cut order), the 5 %
  clause is reported as not met; exact restore of every clone is required
  either way.
- Capacity under failures: in runs without recovery, the OW Q2 bound holds;
  in runs with recovery, over-retention is at most one epoch-start object
  size per promoted OSD per epoch.
- Unit tests: every RVReclaimTest.* case passes, each followed by a deep
  fsck: clock monotonic across remount, hold-after-restart, legacy V0;
  policy missing / malformed / 0666 / owned by ceph / parent writable /
  shortened / lengthened; release of each kind with restore of every
  non-expired item; the chain rule across a role change (older item
  primary/T1, newer item retainer/T2); a retired release killed midway and
  resumed with no double free; releasing a retired collection creates no
  record; freeze; locked options refused and MON values ignored; guarded
  commands refused; clone zero-copy with restore through reference ranges;
  counters (unless cut).
- Regression: RVMoveTest, RVOverwriteTest, smoke, s01, s05, s06, z01 x3,
  g01, g03 x5, g06 (i), (ii'), g07 x3, o01, o04 x3, o06 x5 (clean manifest),
  o07, k01 pass on the rc build.
- No on-disk format change.

Fail if any entry is released before its window expires, if any entry not
yet expired cannot be restored, if any fsck error cannot be explained and
fixed, or if the design needs an on-disk format change.
Also fail if, with Ceph credentials only, retention can be turned off or
any vault entry or live object lost (r11).

Report only: release throughput and client latency during release; vault
size over time per OSD; deep-fsck time before and after release; deletion
counters against the client op log; command-surface audit findings.
Also report: the first large release, of the existing 223 GiB vault
(results/rc/phase0), booted with a short default T1: release throughput,
client p50/p99 during it, and deep-fsck time per OSD before and after,
plus a check, before it, that no result under results/ depends on those
entries; r10 client p50/p99 against a run without release; the r11 ow
baseline (which attacks succeed on ow); the final locked-option and
guarded-command lists; o07 trim time against pgd and ow.

Every new scenario runs on the ow build first (ground rule 9). On ow,
anything that releases is expected to show no release, and r11 is a
baseline, not a pass/fail.

Cut order if the code runs late: deletion counters (keep the hook: rv.vt,
rv.kind; drop the store and the dump), then the vault warning, then
reference ranges. A cut item is reported as cut, and its clause above is
reported as not applicable (counters, warning) or not met (the o07 5 %).
Never cut any part of "no early release", the locked options or the
command guard.
```
