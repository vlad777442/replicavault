# Reclaimer phase — Phase 3 notes

## Check before the 223 GiB release: does any result depend on the existing vault?

Decision 11 asks for this before the current vault (`results/rc/phase0/census.jsonl`) is released. Checked
2026-11-16.

**Which results come from this cluster:**
- The cluster (fsid `0fabc9ec-5fd4-4483-a1f3-6adeeba9278e`) was created on 2026-11-09 (`notes/log.md`, "Phase 1
  approved; OW_CRITERIA committed; cluster recreated"). Everything in its vault is from 2026-11-10 or later: the
  census gives entry times 11-10 to 11-12 and record times 11-10 to 11-14.
- Every result under `results/` from before 11-09 (pilot, phase2, zc, pgd) ran on clusters that no longer exist.
  They cannot depend on these entries.
- From this cluster: `results/ow/` (o01–o07, regression, unit, `OW_REPORT.md`) and `results/rc/phase0/`.

**Do any of those need the entries later?**
- Every ow scenario evaluated its restores and fscks offline inside the run (`scripts/scenarios/ocommon.sh`,
  `ow_evaluate`), and the verdicts are in the result files. No result points to an entry for a later check.
- `OW_REPORT.md` lists no deferred or pending check that reads the vault (searched for pending, deferred, re-check
  and re-verify; the only hits are about BlueStore deferred writes).
- `results/rc/phase0/` describes the vault before release. It is the "before" figure and needs nothing kept.
- The regression scripts keep no state across invocations. z01, the one scenario whose checks are cumulative
  ("every vault entry z01 has created on this OSD so far"), keeps its entry list in its own `WORK` directory, which
  is removed when the script exits (`scripts/scenarios/z01-alloc-rebuild.sh:62`, `:106`, `:187`).

**Result: nothing under `results/` depends on the existing vault.** The release may go ahead.

**What follows for the regression on rc:** a scenario fails if its own entries are released mid-run. z01's
cumulative check, for one, covers three runs in one invocation. So the regression runs with a policy whose
windows outlast every scenario (for example `windows = 7d 7d 0`). The short-window runs are only r01–r10.

## Harness: per-OSD vault clocks

On ow, a record's epoch was `floor(wall / rv_epoch_seconds)`. Every OSD shared the host's clock, so the client
computed the same epoch (`ocommon.sh`, `ow_epoch_now`, `ow_wait_boundary`). On rc each OSD has its own vault
clock:
- it starts at `max(wall, newest record epoch end)` at first boot;
- it runs at 0.999× `CLOCK_MONOTONIC_RAW`;
- downtime does not count.

So the OSDs' epochs drift apart: by 0.1 % of their run time, and by the downtime of each restart.

- **Added (step 6):** a read-only admin-socket command, `rv clock dump`. It returns vault time, epoch,
  `epoch_seconds`, `epoch_min`, the high-water mark and `legacy_vt`. It is reachable through `ceph tell`, like
  every asok command. It shows only clock values, which give nothing to an attacker who cannot change them.
- **The o-scenarios on rc:**
  - wait until every OSD has entered a new epoch, and check after the workload that none has left it;
  - give each OSD's expectations the start of that OSD's own epoch (`"start"`, which `owrestore.py` now
    accepts).

## r01 on ow (baseline): pass

`results/rc/r01-expiry-20261116T091338.json`; scans, checks and restores are in
`results/rc/logs/r01-20261116T091338-r1/`. Pools 66 (P) and 67 (D), windows 1200 s and 300 s; 48 min.

- **Every kind was created.** Per OSD, summed:
  - deletes: 11 as primary, 11 as retainer;
  - 1 recovery delete;
  - 16 stray entries, from an upmap of PG 66.5 off osd.3 and back;
  - 140 records;
  - 12 retired collections holding 36 objects.
- **Nothing was released** at s1 or s2, on any OSD. That is what ow should do, and the checker's `--baseline`
  mode confirmed it: 227 items stayed.
- **Content:** 39 entries and 36 retired objects matched the client checksums, at s0 and at s1.
- **Restore at s1:** 42/42 exact, 21 objects from each of primary and retainer.
- **Quick fsck at s2:** clean on all 6 OSDs.
- **The batch deep fsck was skipped** (`RV_DEEP_FSCK_BATCH=0`). With the existing vault it takes about 9 h; it
  runs per batch on rc.

**Harness fixes made on the way.** These were script errors, not test results:
- `pool_id_of` was missing from `rcommon.sh`;
- a `set -e`/`pipefail` exit in the stray target choice;
- the BlueStore perf keys are `allocated` and `stored`.

The first two attempts died early and left empty pools. They were removed after an fsid check, which left 12
empty retired collections (ow retires them).

**Timing:** a scan of 6 OSDs takes 9–11 min (stop, FUSE mount, scan, restart, wait clean), about 1 m 50 s per OSD with
the quick fsck. s1 must finish before the first T1 item is due, so r01's default T1 is now 2400 s. S2 then comes
about 56 min after the epoch start.

**r02** (asymmetric windows) is r01 run with `R01_NAME=r02-asymmetric R01_STRICT_ROLES=1`. At s1 it also requires:
- every T2 item due 60 s before the scan is gone (`late_strict` empty);
- the T1 items are still there;
- the restores come from the primaries alone.

**Order:** every r-scenario's ow baseline runs before the cluster switches to rc. Going back from rc to ow would be
a downgrade within a window, which the deployment rules forbid. It would also re-name record epochs by the wall
clock. Exception: r11's destructive ow parts run after the large-vault release, as Vlad decided.

## r03–r10: scripts written 2026-11-16

New harness pieces:
- `rcexpiry.py --due-floor NS`: for the late check only, an item's due time is at least NS (the OSD's vault time
  when release became possible again: unfreeze, a valid policy after fail-closed, a shortened window). Without it,
  items that expired while frozen would count as late at once.
- `rcommon.sh`: `RC_NO_RELEASE=1` (the check is that nothing at all was released, as on ow), `RC_FLOOR`,
  `RC_SCAN_OSDS` (scan one OSD), `rc_vt_now`, `rc_policy_state`, `rc_wait_policy_state`, `rc_clog`,
  `rc_make_entries`, `rc_new_pool`, `rc_items`, `rc_keep`.
- `r06ops.py` (bulk librados writes and overwrites), `r06check.py` (retained items and sampled live objects
  against the persisted free list, as z01check/o06check), `r07ops.py` (ops with FULL_TRY, so a FULL pool answers).
- `rc-ow-baselines.sh` runs the ow baselines one after another.

Per scenario (details in each script's header):
- **r04** fail-closed variants are chained from one bad state to the next, never through a valid file: a valid
  policy for even a moment would let due items go. "Owned by ceph" is the OSD user here (vstart OSDs run as
  vlad777). "No non-root signal triggers a reload": SIGHUP from the OSD user while the file is bad.
- **r07** lowers the full ratio to between the highest OSD use without and with V's vault bytes, so the cluster is
  FULL only because of vault bytes. The ratios are put back by an EXIT trap. **Not covered:** "a replica that
  reaches ENOSPC stops without freeing any vault entry". Lowered ratios never make BlueStore's allocator fail; that
  needs a device that is really full (for example the OSD that r11 recreates, made small). To be decided with Vlad.
- **r08** uses g06 (i) itself for the lost-OSD strays. g06b refuses non-pgd builds, so r08 makes the rebalance
  strays itself (`osd out`/`in`).
- **r06** on ow: 2 runs, quick fsck, trigger timeout 120 s (nothing is released, so the trigger never fires). On rc:
  10 runs, deep fsck per run (after the large release, when a deep fsck is short again). The offline scan right
  after the kill mounts the store first, so the allocation rebuild after the unclean stop happens in that mount;
  both the mount's and the OSD's evidence are recorded.
- **r10** phase A (no release) and phase B (release running) use the same fio job (o02's 4 KiB zipf writes).

**r03 is blocked.** The clock steps need libfaketime on X (LD_PRELOAD, offset file, monotonic clocks not faked),
and installing the `libfaketime` package on node5 was refused by the session's permission check. The script is
written (`r03-clock.sh`, path in `R03_FAKETIME_LIB`). Alternatives: Vlad installs the package, or approves building
libfaketime (or a small CLOCK_REALTIME shim) in the workspace, or approves stepping node5's real clock (affects the
MONs too, so not preferred).
