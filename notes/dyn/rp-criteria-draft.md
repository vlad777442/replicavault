# ReplicaVault: reading names first — criteria (DRAFT 2)

**Superseded by `RP_CRITERIA.md` (2026-12-30).** Draft of 2026-12-29. Replaces the first draft (step 1 alone, not approved; in git at `5c4475e6`). After approval it is committed as `RP_CRITERIA.md`, unchanged from then on, before the first line of code.

- **Base:** `3b5dd4b7aeeae778c7323dedda5c73beefa5e946`. New Ceph branch `replicavault-rp` from it; patches in `ceph-patch/rp/`. One build with both modes.
- **Design:** `notes/dyn/names-first-design.md`. Measurements: `results/dyn/phase5/passcost/` and `passcost-t1m/`.
- **Left out:** step 1 (skip idle passes). **Open until the throttle sweep:** step 2 (carry a list over).

## What is built

`rv_reclaim_names_first`, boolean, **default false**, `flags: startup`, locked. Off: `3b5dd4b`. On: the scan and the spacing of passes as in the design, §3. No on-disk format change, no new Ceph command, no policy key. Expected in `RVReclaim.{h,cc}`, the reclaimer loop in `OSD.cc`, the option files and tests only; anything else: stop and ask.

## Definitions

- **early release, effective expiry, released within the bound, H_scan:** as in `RC_CRITERIA.md`, with the wall-numbered record hold of `8fa1b44`, and for dynamic pools as in `DYN_CRITERIA.md`.
- **on / off:** the rp build with the option true / false.
- **full pass / names pass:** design §3.3 / §3.1.
- **scanning share:** time inside the scan function, over elapsed time, measured by a uprobe on the running OSD (as in the measurements), not from log lines.
- **backlog:** entries more than 10 min past their effective expiry, counted by the offline disk scan, or online by the same rule from names and attributes.

## Gate

```
Pass if all of the following hold on the rp build:

- Off is 3b5dd4b. All 68 unit tests of 3b5dd4b pass, unmodified, with the
  option off; so do the smoke test and the fixed-mode regression. In the
  diff, every change of behavior is behind the option.
- The same tests with the option on: the 68 unit tests pass, unmodified,
  with the option's default flipped for the run.
- No early release with the option on: in every scenario below, the disk
  scan (rcexpiry.py) and, where it applies, the client-side checker
  (rv-early.py) report 0 early. Dynamic pools: covered_gone_early 0.
- Release bound kept with the option on: every item is released within the
  bound of RC_CRITERIA.md (10 min, up to 10,000 due).
- Unit tests RVNamesTest.*, each followed by a deep fsck:
    [same decisions] on at least 200 random stores (deletes, records,
      strays, recovery entries, legacy entries, unknown names, retired
      collections, several entries per object, T1 above, equal to and below
      T2, frozen pools, triggers): what a names pass would release is never
      more than what 3b5dd4b's pass would release at the same moment. With
      an undisturbed clock, repeated names passes release exactly the same.
    [wrong estimates] the wall clock set forward 1 h, and back 1 h, between
      passes and across a restart; a downtime longer than the windows;
      rv_epoch_seconds changed from 600 to 60 and back; epoch numbers ahead
      of the wall clock; rv_epoch_clock = vault. Each time: nothing early,
      and everything released at the latest after the next full pass.
    [same object, same epoch] a delete, then a later record of the same
      object and epoch, the record written before, during and after the
      scan: neither goes before the chain rule allows.
    [chain] an older, longer-held entry whose name does not look due keeps
      its younger one; the same across meta and a retired collection, both
      ways round.
    [errors] an unreadable entry, an unparsable name, attributes that
      differ from the name: nothing of that object is released, everything
      else is; the pass counts as incomplete. A failed listing: nothing is
      released.
    [not before] an entry held by T1 > T2, and one held by a trigger, are
      read once, not on every pass; a shortened window, an unfreeze and a
      trigger reset take effect at once; two names with the same hash
      release late at worst.
    [limit] more due than rv_reclaim_max_per_pass, with false candidates
      among them: the oldest go first, and all go in the end.
    [cap] note_released never gets a later time than 3b5dd4b's pass gives.
- Scenarios on vstart, option on, 60 s epochs. Each runs first with the
  option off, to validate the script:
    [rp01] At least 5,000 entries, windows 30 min, no new writes. Between
      two full passes, the passes run on schedule and read no attributes
      until the first entry is due (uprobe on getattrs in the reclaimer's
      thread); then everything is released within the bound.
    [rp02] Deletes and overwrites all the time for 60 min, on three pools
      with windows 10/10, 30/10 and 30/30 min: nothing early, everything
      released within the bound.
    [rp03] Root shortens a window; unfreezes; adds a section with a shorter
      window. Each time, what is due is released within the bound after the
      policy file changed.
    [rp04] SIGKILL between passes, 5 times, some entries falling due while
      the OSD is down: released within the bound after the restart,
      nothing early.
    [rp05] The policy file is made invalid, then valid again: nothing is
      released meanwhile, and release resumes within the bound.
    [rp06] A dropped pool with at least 20,000 retired objects per OSD:
      no object is listed before the marker is due; then all released
      within the bound (10,000 per 10 min), none left over.
- Dynamic mode, option on, as in DYN_CRITERIA.md with 3b5dd4b's scripts and
  checks: d01, d05, d06, d07, d09, d13 pass, one run each.
- Regression with the option on: smoke, r01, r04, r05, r06 x3, o04, g01.
- Scanning share, on the Phase 5 cluster (release build, SSD OSDs): during
  steady release, scanning takes less than
  10 % of the time at 1 million entries per OSD: 1 million standing
  entries in a pool with 24 h windows, plus a steady stream of deletes with
  20 min windows, at 80 % of the highest bounded rate of the setting that
  the sweep selects. Measured over 20 min, after two windows, on all four
  OSDs; the highest of the four counts. The backlog stays bounded.
- Every deep fsck is clean.

Fail if any item is released before its effective expiry, if the release
bound is broken in any scenario, if the scanning share is missed, if an
fsck error cannot be explained and fixed, or if the option, when off,
changes behavior.
```

**Never cut:** the unit tests, the dynamic scenarios, rp01 to rp04, r06, the scanning share, the disk scans. **Cut order if time is short:** the idle overhead legs, rp05, rp06.

## The throttle sweep (Phase 5 cluster, after the gate's unit tests and rp01–rp04 pass)

Option on. Four settings of `rv_reclaim_sleep`, each with the pass limit that keeps a pass at about 5½ min:

| `rv_reclaim_sleep` | 1 s | 0.3 s | 0.1 s | 0.03 s |
|---|---|---|---|---|
| `rv_reclaim_max_per_pass` | 10,000 | 30,000 | 80,000 | 200,000 |

**A. Cost to the client.** A backlog of due entries, held by `freeze` and filled up before each round, large enough that no setting runs out. RBD 4 KiB random write and 70/30 mix, at a fixed rate of 70 % of the most the cluster does with release frozen. Each setting runs unfrozen between two frozen control runs of the same length, 5 min each, three rounds; the order of the settings changes from round to round. Every setting reports objects/s released per OSD, client p50 and p99, operations/s, OSD CPU and scanning share.

**B. The highest destruction rate with a bounded backlog,** for each setting. Windows of 5 min; a steady stream of 4 KiB object deletes at 60, 80, 90, 100 and 110 % of the release rate found in A; at least four windows each. Bounded: the number of due entries per OSD does not grow over the last two windows (linear fit, less than 1 % of the destruction rate). The highest bounded rate is reported, and is repeated once with 20-min windows for the setting selected.

**Selection rule, fixed now.** A setting is acceptable if, on both workloads,
1. the median over the three rounds of p99 (release on) / p99 (its two controls) is at most **1.10**, or at most the largest ratio between two control runs, if the controls themselves differ by more; and
2. client operations/s are at least 0.98 of the controls'; and
3. scanning takes less than 10 % of the time.

**The fastest acceptable setting is selected.** If none is, 1 s stays. The table is reported whole, whatever is selected. If the setting selected reaches its destruction rate without step 2, step 2 is dropped.

## Report only

- **Overhead legs, interleaved off, on, on, off,** with Phase 5's three workloads and the setting selected:
  - **idle:** windows 2 h, nothing falls due. The best case, and reported as such;
  - **releasing:** windows 20 min.
- Pass times, on and off; attributes read per pass; memory of the "not before" table.
- What `3b5dd4b`'s scan costs in the steady-release test (one leg with the option off).

## Where it runs

- **Build, unit tests, vstart scenarios:** this node expires on **2026-12-31**. If it isn't extended, node5 of the Phase 5 cluster, which must then be prepared. Not during the overhead legs, the sweep or the scanning-share test.
- **Sweep, scanning share, overhead legs:** node0 to node4 of the Phase 5 cluster, until **2027-01-03 22:11**.
- **Machine time:** from the earlier runs of the same scripts, about 40 h on vstart (regression 6 h 41 min per pass, with the option off and on; the dynamic scenarios about 15 h; rp01 to rp06, off and on, about 10 h, an estimate), and about 25 h on the Phase 5 cluster (sweep A 4.5 h, sweep B 8 h, scanning share on and off 4 h, eight overhead legs of about 48 min, setup and fsck). The two can run side by side only if vstart is on this node, or on node5 outside the timed runs.

## One change to your condition, for you to confirm

You asked for less than 10 % of the time **at 1 million entries per OSD during steady release with 20-min windows.** The 10 % is realistic: at 1 million entries I expect 3 to 5 s of scanning a minute, 5 to 8 % (from the offline reader, with half as much again for client load). **But not all of the million can have 20-min windows:** that needs 833 releases/s per OSD, and 30 objects per 0.03 s, with nothing for the commit, is 1,000/s. So the draft uses 1 million standing entries plus a 20-min stream. The scan has to list them all either way.
