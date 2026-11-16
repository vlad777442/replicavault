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
