# ReplicaVault: no reclaimer pass when nothing can be due — criteria (DRAFT)

**Draft for Vlad's review, 2026-12-29. Not frozen, no code written.** After approval it is committed as `RP_CRITERIA.md`, unchanged from then on, before the first line of code.

- Base: `8fa1b4498c1d37530408bbc7c6e2891db2189c9b`. New Ceph branch `replicavault-rp` from it; patches in `ceph-patch/rp/`.
- Source: `notes/dyn/reclaimer-pass-design.md`, step 1 and §8. Steps 2 and 3 are not built.
- Dynamic mode is not part of this. Bringing the change to the dyn build is a later step with its own tests (the pool-deletion trigger and the cap's count depend on passes).

## What is built

**One new option, `rv_reclaim_skip_idle`:** boolean, **default false**, `flags: startup`, on the locked-options list. Off, the reclaimer behaves as in `8fa1b44`. On:

After a **complete** pass that began at vault time V, the next pass runs at the earliest of
1. `next_due` of that pass (as today);
2. V − 60 s + Wmin, where Wmin is the smallest T1 or T2 in the policy, default section included, and never sooner than `rv_reclaim_interval` after the pass;
3. a policy change, an unfreeze included (as today);
4. 6 h after the last pass.

After an **incomplete** pass, `rv_reclaim_interval` applies as today. Incomplete means: no valid policy, no vault clock, an entry or a collection that could not be read, a failed release, or a retired collection that was due and is still there. A pass cut at `rv_reclaim_max_per_pass` is followed by the next at once, as today. After an OSD start, the first pass runs at once, as today.

The vault-fullness warning moves from the pass to a timer of `rv_reclaim_interval`. It reads statistics, not entries.

**What does not change:** the scan, expiry, chain rule, freeze, epoch hold, release transactions and throttle. No on-disk format change. No new Ceph command. Expected in `OSD.cc`, `RVReclaim.{h,cc}`, the option files and tests only; anything else: stop and ask.

## Definitions

- **early release, effective expiry, released within the bound, H_scan:** as in `RC_CRITERIA.md`, with the wall-numbered record hold of `8fa1b44`.
- **on / off:** the rp build with the option true / false.
- **idle:** the CPU time of the thread `rv_reclaim`, sampled each second from `/proc`, grows by less than 0.1 s over any 15 s. This is how a skipped pass is shown; log lines are not evidence.

## Gate

```
Pass if all of the following hold on the rp build:

- Off is 8fa1b44: the 45 unit tests of 8fa1b44 pass, unmodified, and the
  smoke test passes. In the diff, every change of behavior is behind the
  option, except where the vault warning is computed.
- No early release, with the option on: in every scenario below and in the
  regression, the disk scan (rcexpiry.py) and, where it applies, the
  client-side checker (rv-early.py) report 0 early.
- Release bound kept, with the option on: every item is released within
  the bound of RC_CRITERIA.md (10 minutes, for up to 10,000 due).
- Unit tests RVSkipTest.*, on the function that computes the next pass:
    nothing in the vault; next_due before and after the Wmin term; Wmin
    from T2, from a pool section and from the default section; windows of
    0 or below 60 s (falls back to the interval); frozen pools; an
    incomplete pass; a truncated pass; the 6 h limit; saturating times.
  And on a store, each followed by a deep fsck:
    an entry staged after the scan began, with the shortest window, is
    released by the pass this function asks for, and not before its expiry.
- Scenarios on vstart, option on, 60 s epochs. Each runs first with the
  option off, to validate the script:
    [rp01] A vault of at least 5,000 entries, windows 30 min, no new
      writes: the reclaimer is idle from the end of the pass that follows
      the last write until the first expiry, and everything is released
      within the bound.
    [rp02] Deletes and overwrites arrive all the time for 60 min, on three
      pools with windows 10 min / 10 min, 30 min / 10 min and 30 min /
      30 min: nothing early, everything released within the bound.
    [rp03] With the reclaimer idle, root shortens a window; unfreezes; and
      adds a section with a shorter window. Each time, what is due is
      released within the bound after the policy file changed.
    [rp04] SIGKILL while idle, 5 times, some entries falling due while the
      OSD is down: after the restart they are released within the bound,
      and nothing early.
    [rp05] The policy file is made invalid while idle, then valid again:
      nothing is released meanwhile, and release resumes within the bound.
    [rp06] A dropped pool whose retired collections fall due while the
      reclaimer is idle: released within the bound, none left over.
- Regression, option on: smoke, r01, r04, r05, r06 x3, o04, g01 pass.
- Every deep fsck is clean.

Fail if any item is released before its effective expiry, if the release
bound is broken in any scenario, if an fsck error cannot be explained and
fixed, or if the option, when off, changes behavior.

Report only:
  Client throughput, p50/p99 and OSD CPU, on against off, same build, on
    the Phase 5 cluster (four SSD OSDs), with Phase 5's workloads:
    A. windows 2 h, nothing falls due: legs off, on, on, off.
       Expected: on/off about 1.6 for random write, 1.2 for the mix, 1.45
       for delete, as Phase 5's legs without passes.
    B. windows 20 min, so entries are released during the leg: legs off,
       on, on, off. Expected: a much smaller gain than in A, perhaps none.
  How many passes ran, and how long they took, on and off.
  The size of the vault over time, on and off.
```

**Never cut:** the unit tests, rp01 to rp04, r06, the disk scans. **Cut order if time is short:** report-only B, rp05, rp06.

## If it passes

- `rp` with the option off is meant to be equivalent to the evaluated build; with it on, it is a new profile for config B. **Whether the evaluation uses it is Vlad's decision, and its `CLAUDE.md` needs that approval written down.** Config A stays as measured on `8fa1b44`, and the paper names both builds.
- If report-only A shows no gain, the change is not worth a second build, and I would recommend dropping it.

## Where it runs

- Build, unit tests, scenarios and regression need a development node with vstart. **This one expires on 2026-12-31.**
- The overhead legs, about 48 min each plus setup and fsck, so about 8 to 9 h for A and B, use the Phase 5 cluster, up until 2027-01-03 22:11.
