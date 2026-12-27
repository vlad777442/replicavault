# Phase 5 protocol: dynamic windows on the evaluation cluster (draft, 2026-12-22)

Vlad's scope (2026-12-22): release build, config B, client overhead, census time with many objects, and d01. No d03. Written before any contact with the evaluation nodes. Report only; `DYN_CRITERIA.md` has no Phase 5 condition.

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
