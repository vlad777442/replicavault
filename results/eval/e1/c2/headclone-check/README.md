# headclone-check: is the OSD abort of 2026-12-14 Ceph's or ReplicaVault's? (2026-12-15)

**Ceph's.** Vanilla 19.2.3 (c92aebb) and rc-eval (8fa1b44) abort identically.

The abort (`results/eval/e1/c2/a5-revalidate-2/STOPPED.md`): osd.5, `FAILED ceph_assert(head_obc)`
in `PrimaryLogPG::recover_missing`, recovering a snapshot clone whose head A5's
`mark_unfound_lost delete` had removed (pool c2r4s3-b1-p5, B1's copy: pool snapshots).

Scenario (`scripts/eval/headclone-check.sh`, identical on both builds, each on a fresh redeploy):
a pool; T's primary D stopped and marked out (it keeps a stale copy of T); pool snapshot,
overwrite every object, snapshot (clones everywhere but D); A5 on T (`--pg T`); D in and started;
15 min watch; abort scan of every OSD log written after D's start.

| dir | build | objects | D came back as | aborts |
|---|---|---|---|---|
| `vanilla` | vanilla | 300 | replica (`r=-1`, m=84, recovered in the background) | none |
| `rc-eval` | rc-eval | 300 | replica (background recovery) | none |
| `vanilla-100` | vanilla | 100 | **primary (`r=0`, m=42)** | **D: `FAILED ceph_assert(head_obc)`, PrimaryLogPG.cc:12390** |
| `rc-eval-100` | rc-eval | 100 | **primary (`r=0`, m=42)** | **D: same assert, PrimaryLogPG.cc:12425** (same code; line moved by the patches) |

Why the object count matters: with Ceph's default `osd_async_recovery_min_cost` (100), a returning
OSD more than ~100 log entries behind is left out of the acting set and recovered in the
background as a replica (300 objects: 151 - 37 = 114 behind). Closer than that, it stays
primary and recovers itself with `recover_missing`, which asserts on the clone of a deleted
head. The 2026-12-14 abort: osd.5 was 108 - 10 = 98 behind, primary, m=66.
`recover_missing` is byte-identical in the two trees. Vanilla also logs
`on_local_recover ... had no clone_snaps` when a replica recovers those clones (pair 1).
In both pair-2 runs the cluster serves T from the other OSDs (active+clean); D stays down
(restarting it re-runs the same recovery).

**Consequence for E1:** A5 on a pool with snapshots (B1's copy) leaves headless clones; an OSD
that later returns as that PG's primary with a short gap aborts, on vanilla Ceph too. It is a
Ceph availability effect of A5 against B1's configuration, not a ReplicaVault defect. Within a
campaign-2 run, later copies' A4 remaps (osd out/in) can create exactly that return.

Invalid or aborted attempts kept: `vanilla-invalid-1`, `vanilla-invalid-2` (D did not hold A5's
PG), `vanilla-100-aborted-1` (PG stats not ready). Each has its WHY file.
