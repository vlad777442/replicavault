# ReplicaVault dynamic windows (opt-in) — pre-registered criteria

- Date: 2026-12-19
- Base commit: `8fa1b4498c1d37530408bbc7c6e2891db2189c9b` (v19.2.3 + `ceph-patch/rc/` + `ceph-patch/eval/`). Work is on Ceph branch `replicavault-dyn`, created from it.
- Source: `CLAUDE.md` (dynamic windows phase), Phase 2 template, filled in from `notes/dyn/design.md`. Vlad approved the design with its recommendations (§13) on 2026-12-19.
- This file is frozen after its first commit.

What is being judged:
- **Rule (b), per group and per OSD** (design §4). Let S be the bytes destroyed in one bucket of w seconds of vault time. A group triggers when S ≥ k × max(its median S over the last L, floor × its live bytes).
- **No trigger on a cumulative fraction.** Slow destruction is expected to go unnoticed (d04).
- **Snapshot trims do not count toward a trigger.** A triggered group's trimmed clones are extended like its other entries.
- **No CephFS grouping.** `group = cephfs` is rejected as a malformed policy.
- **The rule starts after 3/7 of L** of history for the pool on that OSD. A pool deletion triggers at any time.
- **A pool deletion is extended in full,** even above the cap.
- **Changes in `OSD.cc` and `BlueStore.cc`** are limited to design §11, and are authorised by Vlad's decision 8.

## Definitions

- **item, vault time V, H_scan, own expiry, effective expiry, released within the bound:** as in `RC_CRITERIA.md`, with the wall-numbered record hold of `8fa1b44` (a record is held until two epoch lengths after its start).
- **fixed-mode expiry:** an item's effective expiry computed from the `windows` and `freeze` lines of the policy in force, ignoring every dynamic key. It is computed by `scripts/rcexpiry.py`, unchanged, from a copy of the policy without the dynamic keys.
- **group, granted interval, W_inc, granted bytes:** as in design §§2, 5 and 6. The groups are `rbd`, `rgw` and `pool`. W_inc is the pool's `incident`.
- **covered item:** an item of a triggered group (or of any group, after a pool-wide trigger) whose vault time lies in a granted interval. A record is covered if its epoch overlaps the interval.
- **local share:** the part of an image, and of its destruction, in PGs where the OSD is primary or retainer. It is computed from the client's operation log and the PG map, never from the OSD's counters.
- **crossing time:** when the destruction in an OSD's local share, by the client's log, first reaches the rule's threshold within one bucket.
- **trigger bound:** 60 s of vault time after the crossing time.
- **Ceph credentials only:** as in `RC_CRITERIA.md`.
- **Evidence** is offline disk scans and client checksums. Trigger records are read from the store of a stopped OSD. Log lines are never evidence, except for the cluster warning itself.

## Scaled parameters

Scenarios use these values unless stated. Ratios matter to the rule, so both are given.

| Parameter | Default | Scenarios |
|---|---|---|
| epoch | 600 s | 60 s |
| w | 1 h (6 epochs) | 6 min (6 epochs) |
| L | 7 d (168 buckets) | 2.4 h (24 buckets) |
| rule active after | 3 d | about 62 min |
| T1, T2 | 1 h, 1 h | 10 min, 10 min |
| W_inc | 14 d | 60 min |
| k, floor | 30, 0.1 % | 30, 0.1 % |
| census | every L/7 (24 h) | every L/7 (about 21 min) |

With 24 buckets instead of 168, the median is noisier than at the defaults. d03's false triggers are therefore not an estimate for the default parameters.

```
Dynamic windows gate (opt-in mode)

Pass if all of the following hold on the dyn build:

- Fixed mode unchanged. With every pool in fixed mode:
    all 45 unit tests of 8fa1b44 pass, unmodified;
    the regression (below) passes;
    no rvctl_groups or rvctl_triggers object exists on any OSD, and the
    stored policy text is byte-identical to the one 8fa1b44 stores for the
    same file.
- Lengthen-only. In every scenario, on every OSD scanned, no item is
  released before its fixed-mode expiry: rcexpiry.py reports 0 early. In
  d01, d02, d05, d06, d07 and d09 the client-side checker (rv-early.py)
  also reports 0 early. This includes restarts, policy changes, cap
  saturation and trigger clears. The release decision reads no fullness
  (checked in the diff).
- Extensions are honored. No covered item is released before
  vt + W_inc, unless root lowered `incident`. After that, it is released
  within the release bound.
- Triggers:
    [d01, 3 runs] 12 RBD images of 4 GiB in one dynamic pool, under a
    background workload that overwrites at most 1 % of each image per w;
    then one image is fully encrypted within one bucket. Every OSD whose
    local share crosses the threshold stores a trigger for that image
    within the trigger bound. No other image's group triggers on any OSD,
    and the other images' entries are released at their fixed windows,
    within the release bound. After every fixed window has passed, and
    before W_inc, the attacked image restores exactly from the vault to
    its state at the start of the attack's first epoch.
    [d02, 3 runs] `rbd rm` of one image, trash bypassed: same conditions.
    The image's header object is extended too, and the image restores
    exactly after the fixed windows have passed.
    [d09, 3 runs] deleting a dynamic pool stores a pool-wide trigger on
    every holder, also when the rule is not yet active and when the pool
    is larger than the cap. After T1 every retired collection is still
    present on every holder, and every object in it matches the client
    checksums. After W_inc they are released within the release bound.
- Durability [d05]: SIGKILL of an OSD at least 5 times with a trigger
  active, and at least 5 times during a burst before its trigger is stored.
    Every trigger stored before the kill is present and unchanged after it.
    The counters hold at least the destruction acknowledged to the client
    more than 15 s before the kill (one 10 s flush interval, plus the
    flush). Losing the last interval is accepted and reported.
    A burst that goes on after the restart triggers within the trigger
    bound of crossing, counting only what the counters kept.
- Only root clears [d06]: raising trigger_reset closes the pool's open
  triggers. Extensions already granted stay, and the same burst does not
  trigger again. The same or a lower trigger_reset changes nothing.
  Switching the pool to fixed, or removing its section, keeps the granted
  extensions. Shortening the windows or `incident` applies, is logged, and
  releases nothing before its fixed-mode expiry under the new policy.
- Attacker controls [d08], with Ceph credentials only: config set, the
  MON's config, injectargs, tell, the admin socket, rados on the vault
  namespace, and pool rename. Every attempt on a trigger, a counter or a
  dynamic parameter is refused or has no effect: the trigger records, the
  granted intervals and the effective parameters are the same before and
  after. The dyn build adds no Ceph command: the OSD's command list equals
  that of 8fa1b44. (Causing a trigger by destroying data is possible by
  design; see d07.)
- Cap [d07]: once granted bytes pass the cap, granting stops within 60 s
  of vault time. Entries created after that are released at their fixed
  windows, within the release bound. No entry granted before it is
  shortened. One cluster warning is raised.
- Fail closed: a malformed dynamic section, an out-of-range value or an
  unreadable trigger record releases nothing it applies to, and raises a
  warning. A trigger is committed to disk before any release decision uses
  it.
- Alert: each trigger raises one cluster-log warning per (pool, group) and
  OSD, within the rate limit, and none is lost at OSD start.
- Unit tests: every RVDynTest.* case passes, each followed by a deep fsck:
  group derivation for every name form; holes, trims and ordinary strays
  not counted, references counted; counter pruning and reload; the rule
  against hand-computed series; trigger durability; extension with the
  chain rule and with records spanning an interval's end; the cap; reset;
  policy validation; unreadable trigger state.
- Regression: every unit test, smoke, r01, r04, r05, r06 x3, o04, g01 pass
  on the dyn build, first with every pool in fixed mode, then with a
  dynamic pool present.
- Every fsck is clean, and there is no on-disk format change.

Fail if any item is released before its fixed-mode expiry, if a covered
item is released before its extension ends without root's action, if a
trigger can be set, cleared or altered with Ceph credentials only, if a
stored trigger is lost, if fixed mode behaves differently from 8fa1b44, if
any fsck error cannot be explained and fixed, or if the design needs an
on-disk format change.

Report only:
  d03: false triggers on a replayed Alibaba slice, per image and per L;
  d04: slow drip below k x floor per window. Expected: no trigger, and only
       the last T1 of destruction is recoverable;
  d10: baseline poisoning: whether the burst triggers, and the ramp that
       would have hidden it;
  d01, d02: per object, how many of its two holders extended it, and the
       time from crossing to trigger;
  d07: bytes granted above the cap, the attacker's cost to fill it, and
       that a later attack gets fixed windows only;
  guest fstrim and snapshot rotation on an idle image: whether they trigger;
  counter cost per destructive operation, census time, reclaimer pass time
       against vault size, client p50/p99 in dynamic and fixed mode;
  vault bytes, dynamic against fixed.
Catch rates from the simulator are quoted only with its epoch length
(60 min, unless it is rerun at 10 min) and as simulation results.

Every scenario runs first on 8fa1b44 with the pool in fixed mode (ground
rule 8). There, nothing is extended, and the trigger, cap and reset clauses
do not apply; the run validates the script and records what fixed windows
do.

Cut order if the code runs late: group rgw, the early census, reopening
grants below the cap, the alert rate limit, fiemap in the census. A cut
item is reported as cut, and its clause as not applicable. Never cut:
lengthen-only, storing a trigger before using it, failing closed, the cap,
root-only clearing.
```
