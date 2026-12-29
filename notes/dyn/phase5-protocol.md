# Phase 5 protocol: dynamic windows on the evaluation cluster (draft, 2026-12-22)

Vlad's scope (2026-12-22): release build, config B, client overhead, census time with many objects, and d01. No d03. Written before any contact with the evaluation nodes. Report only; `DYN_CRITERIA.md` has no Phase 5 condition.

## Change of 2026-12-27: Phase 5 runs on its own cluster

Vlad set up a separate CloudLab experiment, **`vlad777-332410`**: six c220g2, node0 is `c220g2-011302`, expires 2027-01-03 22:11 (`geni-get status`). **The evaluation cluster (`vlad777-330408`) is not used and stays off limits.** So the conditions below about its slot, the teardown of its cluster and step 6 (hand back) no longer apply. Every script must check that `/var/emulab/boot/nickname` ends in `.vlad777-332410.scidm-PG0` before it writes anything.

Read-only survey, 2026-12-27 22:25 CST:

- All six: 2 x E5-2660 v3 (40 threads), Ubuntu 24.04, kernel 6.8.0-149, one 10 GbE port up (`enp6s0f1`, 10.10.1.1 to .6), RTT 0.17 ms. Kernel and network as on the evaluation cluster.
- RAM 157 GiB on node1 to node5, **125 GiB on node0** (client and build host only).
- `sda` holds the OS. **`sdb` (1.2 TB HDD) and `sdc` (480 GB SSD) are empty on all six:** no partitions, no signatures.
- node0 reaches the others as vlad777, not as root; the deploy scripts need root.
- Clocks were up to 0.6 s off just after boot; step them before use.

| Node | Role | Written to |
|---|---|---|
| node0 | client, load, build | `sdb`: XFS on `/build` |
| node1 to node4 | one SSD OSD each; MON on 1 to 3; MGR on 1 and 2 | `sdc`: `rv-mon` 20 G, `rv-db0/1` 60 G each (unused), `rv-flash` 300 G, as on the evaluation cluster |
| node5 | spare | nothing |

The HDDs of node1 to node5 and every `sda` stay as they are. `rc-eval` and `dyn` are both built and measured here; **absolute numbers are not to be mixed with E2's,** because the SSDs are other units.

### Fixed before any measurement (2026-12-27, evening)

- **Vlad's go** the same evening: format those five disks, root SSH from node0 to node1 to node4, install Ceph, run the measurements.
- **Only the SSDs are partitioned** (`scripts/dyn/p5/prep-ssd.sh`), not the HDDs, which the evaluation's `prep-disks.sh` would also take. Drivers: `scripts/dyn/p5/`; benchmark tool, cluster creation, PG-layout replay and fsck are the evaluation's (`origin/main` at `abaa53c8`).
- **Client overhead: six legs instead of three, in the order rc, dynF, dynD, dynD, dynF, rc.** Three legs in one order can't tell a system from drift of the SSDs over the day. Each leg: new cluster, the first leg's PG layout, 100 GiB image, five rounds of the three workloads, deep fsck. So 10 runs per system and workload.
- **Reading it:** per workload, the median of the 10 runs per system, all points shown, bootstrap 95 % intervals of the ratio to rc, and the two legs of each system separately. The gap between a system's own two legs is the noise floor: a difference between systems smaller than that is reported as not resolved.
- **CPU:** OSD process CPU seconds, sampled every second on each host, over the measured part of each run, per client operation. The reclaimer thread is sampled by itself.
- dynD uses the default parameters (w 1 h, L 3 d, k 30). Nothing can trigger, because no group is 3 days old: this measures counting and the census, not extension.
- **Census:** 1 million, then 4 million objects of 4 KiB in a dynamic pool; RBD 4 KiB random writes on a fixed pool, five times during a census and five times without, alternating which comes first.
- **d01:** three pools aged together, attacked one after another; one set of offline scans serves all three. Three images, not three independent clusters: to be said with the result.

## Before the slot: all must hold

1. The Phase 4 report is final, with d12 and d13, and no open question in it.
2. **Vlad or the evaluation session confirms that the cluster is free.** `origin/main` of 2026-12-22 13:05 shows E3 about to run (about 17 h), with E2 legs 3 to 8 after it. This work tears the cluster down, so a wrong guess would destroy a measurement.
3. **The experiment outlives the slot.** `notes/eval/environment.md` (`origin/main`) records 2026-12-25 about 11:00.
4. How to reach node0 is agreed. The key used on 2026-12-19 was temporary and has been deleted.

First commands in the slot, read only: hostname, `/etc/ceph/rv-eval.state`, the running cluster's fsid, running drivers, logged-in sessions. **Anything running: stop, touch nothing, tell Vlad.**

**Epoch length:** 600 s throughout. Never shorten it on this cluster and set it back: epoch numbers don't return to the wall clock's (LOG 2026-12-26).

## Steps and time (estimates)

| # | Step | Hours |
|---|---|---|
| 1 | Release build `dyn` on node0 from `rc/* + eval/* + dyn/*` with `scripts/eval/build/build.sh` (RelWithDebInfo); the commit must equal the development tree's, `3b5dd4b7aeeae778c7323dedda5c73beefa5e946` (31 patches); RV unit tests; `push-build.sh dyn` | 1 |
| 2 | `teardown.sh --fsid`, after checking the fsid; SMART; precondition the four `rv-flash` partitions (one full write, then random writes until throughput is stable); SMART again | 2–3 |
| 3 | Client overhead | 6 |
| 4 | Census | 2 |
| 5 | d01 | 6 |
| 6 | Hand back: tear down, recreate the config, build and profile found in step 0, smoke test, tell the evaluation session | 1 |

About 19 h without failures.

## Client overhead

- Three systems on config B (4 OSDs): `rc-eval` (`8fa1b44`), `dyn` with the pool fixed, `dyn` with the pool dynamic. Profile `rv-full-wallep`, windows 2 h / 2 h.
- E2's conventions (`notes/eval/e2-protocol.md`): fresh OSDs per system, the same PG placement, 30 s + 120 s, 5 rounds, median and bootstrap interval, every point plotted.
- Workloads: RBD 4 KiB random write, RBD 70/30 mix, RADOS 4 KiB delete. The first and the last make one destructive operation per request, the worst case for the counters.
- Also CPU time per operation of the OSD processes: a cost under a microsecond does not show in latency.
- Expected: `dyn` fixed equals `rc-eval` within noise; dynamic adds no measurable latency.

## Census

- A dynamic pool with 1 million 4 KiB objects (about 500,000 judged per OSD), then 4 million if the space allows. Census duration, OSD CPU and client p99 during it, against the same load without one.
- Design §4.3 estimates a throttle of 2,000 objects/s, so about 250 s per census at 1 million. The development node measured only three small images.

## d01

- 12 images of 4 GiB, a background of 0.5 % per w, one image encrypted with A6. 3 runs. Evaluation epoch (600 s).
- Real time parameters do not fit a slot (L = 3 d). Scaled: w = 10 min, L = 4 h, incident 4 h, windows 1 h / 1 h. The result still has scaled time, on real networking and separate hosts.
- Checked as in d01: triggers and bound, other groups, `rcexpiry.py`, `rv-early.py`, restore after the fixed windows, fsck.

## Limits to state

- Config B is small: four SSD OSDs, 400 GiB raw.
- One census size range, one device model.
- No real-time L.

**Changes from the trial runs (2026-12-28, before any measurement).**
- E2 ran on config A, which has more OSDs. On config B's four, three pools of 128 PGs exceed `mon_max_pg_per_osd`. `bench-rbd` and `bench-del` keep 128 PGs; `bench-rados`, which no workload here uses but `bench.py` requires, gets 32 and stays idle.
- So neither the SSD units nor the OSD layout are E2's: only ratios between the systems measured here are used.
- `osd_log` leaves out the per-object lines, which would have pushed the census lines out of the record. The expected commit prefix of the dyn build had a typo.
- In `dynD` nothing becomes eligible within a leg (one full L of 3 d is needed), so the legs measure counting and the census, not a trigger.

**Added after the six legs and the first census attempt (2026-12-28; these additions are not pre-registered).**
- First census attempt, stopped in round 4 by a race in the driver (an OSD loaded the new policy before the driver took its reference time). Kept as `census-attempt1`. Its rounds 1 to 3 showed the client *faster* during the census (7.2 k to 7.3 k IOPS, against 3.3 k to 5.3 k). Cause: the census runs in the reclaimer thread, so no reclaimer pass runs meanwhile, and the passes are what slows the client.
- Four legs `rcNP, dynDNP, dynDNP, rcNP` (`overhead.py legsnp`): as the six, but `rv_reclaim_interval` = 86400, so no periodic pass. They answer two questions: rcNP against rc, what the passes cost the client (same build, same policy); dynDNP against rcNP, what counting costs, without the noise of the passes.
- The census is repeated in full with that interval, and each load waits until the reclaimer thread is idle: census against nothing, not census against passes.

**d01, changed after watching the trial and before the real run (2026-12-28).** The probe before the end of the incident window (`preinc`) starts 60 min before it, not 15. The OSDs are probed one after another, and the trial took 6 to 11 min per OSD, so with 15 min the last OSDs would be read after their entries were due and the check would fail for a reason that has nothing to do with the build. What the check asks (every copy still there) is unchanged. 
**The d01 trial failed, by its own settings.** It had `history = 24m` with `w = 2m`, a ratio of 12; the parser wants 24 to 2160 (`src/os/RVPolicy.cc:472`, verified). Every OSD refused the policy, said so in the cluster log every 10 min and released nothing. So there were no triggers, and `trigger_on_every_crossed_osd_in_bound`, `others_released_in_bound` and `released_after_incident` failed. All its copies were still there at every probe, every restore was exact and the deep fsck was clean on the four OSDs. The trial therefore tested the attack, the probes, the restores and the judge, but not triggers or releases. The real run has 4 h / 10 min = 24, which is valid. The driver now asserts the ratio, and stops during the ageing if an OSD refuses the policy or counts no pool. Trial kept in `results/dyn/phase5/d01-trial/`.

**Added after the census at 4 M objects (2026-12-29; not pre-registered).** The client was at 1.06, 0.89, 0.52, 0.99 and 0.76 of its comparison run. The two low values (rounds 3 and 5) are both the third load within about 10 min, because the order alternates, and no third load ever ran without a census. So the design can't tell the census from the order. Control, `census_ctl.py`, on the same cluster: five blocks of three loads with the same gaps, each after 20 min without load; the third load without a census in blocks 1, 3 and 5, with one in 2 and 4. Reading, fixed before the run: if the third loads without a census are as slow as rounds 3 and 5, the order explains it; if they stay near the first two, the census does.
