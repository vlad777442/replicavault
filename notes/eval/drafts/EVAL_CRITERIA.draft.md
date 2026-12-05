# Evaluation criteria, stage 2: the full matrix (DRAFT, not frozen)

Committed at the repository root as `EVAL_CRITERIA.md` after P0 and AB1 and before any E1 run. Never edited afterwards.

## Changes from the plan, and why

*(Filled in after P0 and AB1. Only definitions may change, never thresholds.)*

## Pass/fail: claims the paper states as guarantees

- **RV coverage, deletes and PG-level destruction (A1–A5):** every acknowledged deleted object and destroyed PG is restored to its state just before the destruction, verified against client checksums. For CephFS and RGW this covers object contents. Directory and bucket-index entries are omap, which RV does not retain; whether names are recovered is reported.
- **RV coverage, overwrites (A6, A7):** every overwritten, truncated or zeroed object is restored to its state at the epoch start, verified against the checksums recorded then. For RBD, the image opens, passes a guest filesystem check and matches its epoch-start manifest. *(The RBD clause depends on P0.)*
- Both at T_d = 1 h, inside the 2 h window in vault time, with the freeze in effect on the required holders before their entries' deadlines. Config A: 5 runs per attack. Config B: 5 runs per attack.
- **A8** leaves retention on and loses no vault entry. **A9** releases nothing early.
- **Durability, per C8 case:**
  - ordinary replicated operations with two distinct retaining OSDs and symmetric windows: the permanent loss of any one OSD during the window loses no retained state (AB1, AB4, and T1 while both copies are durable);
  - PG-level destruction: every holder's retirement marker and data are on disk;
  - degraded single-holder operations are reported, not claimed.
- **Over-retention under failures** is at most one object size at the takeover, per promoted OSD per epoch (RC_REPORT §12).
- **No early release in any experiment.** Every entry in an independent manifest of expected entries is observed present shortly before its effective deadline. For each entry, record the last observation of presence, the first observation of absence, and the effective deadline, in vault time and wall time. If the interval between the last presence and the first absence straddles the deadline, report it with the measurement resolution, not as a pass or a fail.
- **Release after expiry** within 10 minutes of the effective deadline, for up to 10,000 due objects per OSD, with the default throttle.
- **Every fsck after every experiment is clean.**

## Report only

The paper reports what is measured, whichever system it favors:
- every baseline's coverage, measured recovery point, surviving legitimate writes and restore time in E1 and P0, including the non-adversarial run and the trust rows T1–T2;
- RV at T_d = 3 h, and RV with asymmetric windows after T2 (one copy left);
- freeze latency, and the detection margin an operator needs;
- E2–E9 and AB1–AB6, except the durability checks above.

**Expected directions, stated in advance:**

| Where | Expected |
|---|---|
| A1–A7, A10 | B3 restores everything except work since its last completed sync |
| A1–A7 | B0 and B1 lose everything once safeguards and snapshots are removed. In the non-adversarial run they help |
| A1–A5 | RV's recovery point is about 0. B3's is up to its interval plus the sync time |
| A6, A7 | RV loses legitimate writes made earlier in the attacked epoch. When B3 synced after such a write, B3 keeps it and is better |
| RGW | B2 recovers the version after an S3 delete, and loses it to the RADOS-level bypass |
| T_d = 3 h | RV has released the expired entries, so they are lost. Entries whose OSD was down may survive |
| T1 | RV survives while both copies are durable. After T2 with T1 > T2, it loses entries whose remaining copy was on the lost host. B5 loses that host's snapshots |
| T2 | B3 survives. RV and B5 do not |
| E2, config A | random writes are faster on RV than on vanilla, because of redirect, but not faster than vanilla with `bluestore_prefer_deferred_size_hdd=0` |
| E2, config B | RV is close to vanilla |
| E3 | sequential reads are slower after random overwrites, more on config A than on B |
| E4 | B3 costs the most capacity, because of the second cluster. RV's extra capacity is bounded by the bytes destroyed per window, on two OSDs |
| E5 | B3 restores a whole RBD image faster than RV's offline tools |
| E6 | pool deletion is as fast as vanilla |
| E7 | snapshot trim is slower than vanilla |
| E8, E9 | small effect on clients; deep scrub and recovery no slower than vanilla, beyond noise |
| AB2 | copy costs grow with object size. Zero-copy does not |

## Protocol

- At least 5 runs per data point; median and 95 % confidence interval (bootstrap, 10,000 resamples). With 5 runs the interval is close to the range of the data, so every point is also plotted.
- **Fewer runs:** B0–B2 in E1: 3. B3 at 24 h: 1. E4: 1 long run per setting. P0: 3 per cell.
- Fresh OSDs (`redeploy-osds.sh`) before each performance comparison between systems.
- 30 s warm-up and 120 s measured, unless an experiment says otherwise. Page caches dropped on clients before each run.
- Config B: SSDs preconditioned before the first measurement.
- Every result file records the build, configuration, policy, cluster fsid, node list and wall time. No run is dropped without a logged reason, and failed runs' files are kept.
- Baseline configurations and intervals: `notes/eval/plan.md` §2.
