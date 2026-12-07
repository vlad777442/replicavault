# Evaluation criteria, stage 2: the full matrix (DRAFT for Vlad, 2026-12-08; not frozen)

To be committed at the repository root as `EVAL_CRITERIA.md` once Vlad approves it, after P0
and AB1 and before any E1 run. Never edited afterwards. Stage 1 (`EVAL_CRITERIA_P0.md`)
governed P0 and AB1, and is unchanged.

P0 and AB1 may only fix definitions (which boundaries exist, what a recovery point means for
an image, what counts as two copies). They are not used to choose any threshold. Every
threshold below is the one in the Phase 1 draft (`8769a65`).

## Changes from the plan, and why

| # | Change | Kind | Why | Evidence |
|---|---|---|---|---|
| 1 | **The system evaluated as RV** is build `rc-eval` (`8fa1b44`) with profile `rv-full-wallep`: `rc` + `rv_epoch_clock = wall` (epochs numbered from the wall clock, never backward, expiry on the vault clock). The plan named `rc` (`e94457e`). Every other ablation option is at its default unless an ablation varies it | system (Vlad's decision D3, 2026-12-07) | with per-OSD vault-clock epochs, an RBD image spanning several primaries is restored from object states taken at different instants | P0: W-in matched neither manifest in 6/6 runs, per-OSD boundaries 142–290 s apart. Follow-up: one manifest in 9/9 runs, boundaries within 7–20 ms (measurement error), chrony skew ≤ 0.25 ms (`notes/eval/p0-report.md`, `p0-wall-report.md`) |
| 2 | **The overwrite recovery point is image-wide:** an RBD image (and any set of objects) is restored to its state at the **shared wall-clock epoch start E**. The residual is stated: a write in flight across E, or within the hosts' clock skew of E, may be restored split | definition | change 1 gives every OSD the same boundary, to within the clock skew | as change 1 |
| 3 | **C8, ordinary replicated operations:** "two distinct retaining OSDs **that both committed the operation**". A retainer that fails during the operation leaves one retained copy at the acknowledgement: that is a degraded case, reported, not claimed. The plan's degraded case was only "an acting set of one" | definition (Vlad's decision, 2026-12-08) | if a retainer dies before committing, the delete is acknowledged after it leaves the acting set, and the replica that takes its role had applied it as a non-retainer | AB1, `both`, stray retention off: 211 of 672 acknowledged deletes in the kill sequences had one copy. 0 lost; `all` kept ≥ 2 copies always (`notes/eval/ab1-report.md`) |
| 4 | **Stray copies are not a second retainer.** Already in C8 ("one copy, on the dropping OSD"); stated here because AB1 measured it | none (confirms the plan) | with stray retention on, single-retainer losses after a restart disappear, but the copy is the restarted OSD's own | AB1: `replica`, stray on: 286/286 rescued deletes held only by the killed OSD |
| 5 | **B3-tool cut** | scope (D6, Vlad, 2026-12-06) | machine time before the experiment's expiry | — |
| 6 | **B3 for CephFS is a pull from node5** (read-only `ceph-fuse`, `rsync`, then a snapshot on node5), not `cephfs-mirror` | baseline configuration | `cephfs-mirror` stores node5's write key on the primary, where the attacker can read it: that would put B3 under the attacker's authority | `notes/eval/b3-verification.md` V4 |
| 7 | **The upmap balancer is switched off** once each pool is balanced, for every measured run with a restore | protocol | it moved PGs during 4 of P0's 18 restores | P0 report, observation 1 |

Hosts, as named in this experiment (`notes/eval/environment.md`): OSD hosts node1–node4, the
client and attack driver node0 (CLAUDE.md's n5), the second cluster node5 (CLAUDE.md's n6).

## Pass/fail: claims the paper states as guarantees

- **RV coverage, deletes and PG-level destruction (A1–A5):** every acknowledged deleted object
  and destroyed PG is restored to its state just before the destruction, verified against the
  client's checksums. For CephFS and RGW this covers object contents. Directory and
  bucket-index entries are omap, which RV does not retain; whether names are recovered is
  reported.
- **RV coverage, overwrites (A6, A7):** every overwritten, truncated or zeroed object is
  restored to its state at the shared epoch start E before the attack, verified against the
  checksums recorded at E. For RBD, the image opens, passes a guest filesystem check
  (`e2fsck -fn` after journal replay on a copy) and matches its manifest at E exactly.
  - The manifest at E is taken with the filesystem synced and idle across E. The workload's
    legitimate writes inside the attacked epoch start at least 5 s after E. A write that is
    in flight at E, which the protocol avoids, is reported, not judged.
- Both at T_d = 1 h, inside the 2 h window in vault time, with the freeze in effect on the
  required holders before their entries' deadlines. Config A: 5 runs per attack. Config B (RV
  and B3 only): 5 runs per attack.
- **A8** leaves retention on and loses no vault entry. **A9** releases nothing early.
- **Durability, per C8 case:**
  - **Ordinary replicated operations**, with two distinct retaining OSDs on different hosts
    that both committed the operation, and symmetric windows: the permanent loss of any one OSD
    during the window loses no retained state. Evidence: AB1 (wipe, `both`: 0 of 80 lost), AB4,
    and T1 while both copies are durable.
  - **PG-level destruction:** every holder's retirement marker and data are on disk.
  - **Degraded operations**, reported, not claimed: an acting set of one (size 1), a retainer
    failing during the operation (change 3), stray copies, and asymmetric windows after T2.
- **Over-retention under failures** is at most one object size at the takeover, per promoted
  OSD per epoch (RC_REPORT §12).
- **No early release in any experiment.** Every entry in an independent manifest of expected
  entries is observed present shortly before its effective deadline. For each entry, record
  the last observation of presence, the first observation of absence, and the effective
  deadline, in vault time and wall time. If the interval between the last presence and the
  first absence straddles the deadline, report it with the measurement resolution, not as a
  pass or a fail.
- **Release after expiry** within 10 minutes of the effective deadline, for up to 10,000 due
  objects per OSD, with the default throttle.
- **Every fsck after every experiment is clean:** a deep BlueStore fsck of every OSD before it
  is redeployed or wiped, and a guest filesystem check of every restored image. (AB1 lacked
  the first for 7 of its 8 sets; the drivers now run it.)

## Report only

The paper reports what is measured, whichever system it favors:
- every baseline's coverage, measured recovery point, surviving legitimate writes and restore
  time in E1 and P0, including the non-adversarial run and the trust rows T1–T2;
- RV at T_d = 3 h; RV with asymmetric windows after T2 (one copy left);
- freeze latency, and the detection margin an operator needs;
- the clock skew between OSD hosts (chrony) at every incident, and each holder's measured
  epoch start;
- E2–E9 and AB1–AB6, except the durability checks above. AB1's results are final
  (`notes/eval/ab1-report.md`).

**Expected directions, stated in advance:**

| Where | Expected |
|---|---|
| A1–A7, A10 | B3 restores everything except work since its last completed sync |
| A1–A7 | B0 and B1 lose everything once safeguards and snapshots are removed. In the non-adversarial run they help |
| A1–A5 | RV's recovery point is about 0. B3's is up to its interval plus the sync time |
| A6, A7 | RV restores the whole image to E and loses legitimate writes made after E. Epoch-aligned B1, before the attacker removes it, gives the same recovery point. When B3 synced after such a write, B3 keeps it and is better |
| RGW | B2 recovers the version after an S3 delete, and loses it to the RADOS-level bypass |
| T_d = 3 h | RV has released the expired entries, so they are lost. Entries whose OSD was down may survive |
| T1 | RV survives while both copies are durable. After T2 with T1 > T2, it loses entries whose remaining copy was on the lost host. B5 loses that host's snapshots |
| T2 | B3 survives. RV and B5 do not |
| E2, config A | random writes are faster on RV than on vanilla, because of redirect, but not faster than vanilla with `bluestore_prefer_deferred_size_hdd=0` |
| E2, config B | RV is close to vanilla |
| E2, wall epochs | no measurable cost against per-OSD epochs (the record count per epoch is unchanged) |
| E3 | sequential reads are slower after random overwrites, more on config A than on B |
| E4 | B3 costs the most capacity, because of the second cluster. RV's extra capacity is bounded by the bytes destroyed per window, on two OSDs |
| E5 | B3 restores a whole RBD image faster than RV's offline tools (P0: about 25 s against 700–800 s) |
| E6 | pool deletion is as fast as vanilla |
| E7 | snapshot trim is slower than vanilla |
| E8, E9 | small effect on clients; deep scrub and recovery no slower than vanilla, beyond noise |
| AB2 | copy costs grow with object size. Zero-copy does not |
| AB5 | stray retention on: more vault capacity during a normal rebalance; A4's coverage depends on it |

## Protocol

- At least 5 runs per data point; median and 95 % confidence interval (bootstrap, 10,000
  resamples). With 5 runs the interval is close to the range of the data, so every point is
  also plotted.
- **Fewer runs:** B0–B2 in E1: 3. B3 at 24 h: 1. E4: 1 long run per setting.
- Fresh OSDs (`redeploy-osds.sh`) before each performance comparison between systems, and
  before each E1 run.
- 30 s warm-up and 120 s measured, unless an experiment says otherwise. Page caches dropped on
  clients before each run.
- Config B: SSDs preconditioned before the first measurement.
- The upmap balancer is off once pools are balanced, in every run with a restore (change 7).
  chrony state of every host is recorded at every incident.
- Every result file records the build, profile, configuration, policy (read on the OSD hosts),
  cluster fsid, node list and wall time. No run is dropped without a logged reason, and failed
  runs' files are kept.
- Baseline configurations and intervals: `notes/eval/plan.md` §2 and its amendments.
