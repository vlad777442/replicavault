# AB1, one retainer or two: report (2026-12-08)

Criteria: `EVAL_CRITERIA_P0.md` §AB1. Protocol: `notes/eval/plan.md` §5 and its 2026-12-07
amendment (committed in `928d7bd` before any counted trial). Runs: `results/eval/ab1/<set>/`,
`batch.log`. Build `rc-eval` (`8fa1b44`, all 8 OSDs), profile `rv-full-wallep` plus
`rv_retain_policy` and `rv_stray_retention` (profiles `ab1-<set>`), config A, fsid
93d06126-dd6a-45ae-8bf8-f17c0091e5e3, AB1 policy file (48 h windows, nothing released before
the end-of-set scan), balancer off after balancing. One fresh deployment per set. 8 sets,
2026-12-07 15:36Z–23:44Z. The shakedown (`dev/replica-strayoff`) is not counted.

## Result: criteria 1 and 2 pass; criterion 3 checked on the last set only

| Criterion | Result |
|---|---|
| 1. `both` and `all`: 0 lost deletes in every trial | **Pass.** 0 lost of 2,608 acknowledged deletes over 163 trials (4 sets: `both` and `all`, stray off and on) |
| 2. Wipe of one OSD: `both` and `all` lose 0 retained objects, ≥ 5 runs per k | **Pass.** k = 2 (`both`): 0 of 80 lost in 5 runs; k = 3 (`all`): 0 of 80 in 5 runs |
| 3. Every fsck clean | **Not fully evidenced.** The driver had no fsck step; each set redeployed the previous set's OSDs. A deep BlueStore fsck of the last set's 8 OSDs (`all-strayon`): 8/8 clean. The other 7 sets' OSDs were not checked and no longer exist |

Every set reached 20 straddling trials per sequence within 22 trials (stopping rule: 20
straddling or 100). Kill delay ~ U(0, D), D = 9.5–10.9 ms per set (calibrated on the acks).

## Lost deletes, stray retention off (the causal test)

Lost = acknowledged, and no intact vault entry on any OSD whose bytes match the client's sha256.

| Policy | Kill the designated replica: trials (straddling) | lost / acked | Kill the primary: trials (straddling) | lost / acked |
|---|---|---|---|---|
| `both` | 22 (20) | **0** / 352 | 20 (20) | **0** / 320 |
| `replica` | 21 (20) | **200** / 336, in 18 trials | 20 (20) | 0 / 320 |
| `primary` | 22 (20) | 0 / 352 | 20 (20) | **31** / 320, in 19 trials |
| `all` | 20 (20) | **0** / 320 | 20 (20) | **0** / 320 |

Every loss was in a straddling trial, and every lost delete was of the straddling kind
(acknowledged after the kill, absent from the killed OSD's log). 0 lost in the 5
non-straddling trials (kills after both commits). Each single-retainer policy loses exactly
in the sequence that kills its own retainer, as expected.

- `replica`: 200 of the 267 deletes acknowledged after the kill were lost (the correctness
  study: 164 of 320).
- `primary`: 31 of 297, 1–2 per trial. Fewer, probably because after the kill the client
  resends to the new primary, which retains. The 31 are the deletes that had already
  committed on the replicas (as non-retainers) before the kill *(mechanism inferred, not
  traced)*.

## Special cases (unretained deletes)

| Set | Size 1 (3 runs) | `primary-temp` (4 runs) |
|---|---|---|
| `both`, stray off / on | 0 / 24, 0 / 24 | 0 / 20, 0 / 20 |
| `replica`, stray off / on | **24 / 24**, 0 / 24 | **10 / 20**, **10 / 20** |
| `primary`, stray off / on | 0 / 24, 0 / 24 | 0 / 20, 0 / 20 |
| `all`, stray off / on | 0 / 24, 0 / 24 | 0 / 20, 0 / 20 |

- `replica` under `primary-temp` loses retention in exactly the 2 runs (of 4, in both sets)
  where the pin made the up set's rank 1, the designated replica, the primary. Stray
  retention does not help: nothing becomes a stray.
- Size 1 with stray retention on: the copies dropped by the size reduction are retained as
  strays (2–3 holders), so nothing is unretained under any policy. The plan ran these cases
  in the stray-off sets; the driver ran them in every set, and the stray-on rows are extra.

## Permanent device loss (wipe), stray retention off, 5 runs per set

16 deletes in one PG, then one OSD purged and its devices wiped; recovery; a scan of every
remaining OSD.

| Policy | k (retainers) | Victim | Lost / acked | Holders left |
|---|---|---|---|---|
| `replica` | 1 | rank 1 | **80 / 80** | 0 |
| `primary` | 1 | the primary | **80 / 80** | 0 |
| `both` | 2 | primary and rank 1, alternately | **0 / 80** | 1 |
| `all` | 3 | primary and rank 1, alternately | **0 / 80** | 2 |

Cluster clean after the loss in all 20 runs.

## Stray retention on

0 lost deletes under every policy, both sequences (8 sequences, 162 trials). But for the
single-retainer policies the rescued copy is a **stray copy on the killed OSD**:
`replica-strayon`, kill the designated replica: 286 of 286 straddling-kind deletes held only
by the killed OSD (it still held the objects when it returned, and its PG removal vaulted
them). It covers a process restart. It would not survive that OSD's permanent loss. The plan
ran no wipes in the stray-on sets, so this was not tested.

## Finding for C8: under `both`, a retainer failing mid-operation leaves one copy at acknowledgement

The holders of each acknowledged delete, by role in the acting set before the kill (P, R1 =
the designated replica, R2), stray retention off:

| Set, sequence | Straddling kind: holders | Others |
|---|---|---|
| `both`, kill R1 | **P only: 183**; P+R1: 96 | P+R1: 73 |
| `both`, kill P | **R1 only: 28**; R1+R2: 211; P+R1: 56 | P+R1: 25 |
| `all`, kill R1 | P+R2: 174; P+R1+R2: 86 | P+R1+R2: 60 |
| `all`, kill P | R1+R2: 129; P+R1+R2: 157 | P+R1+R2: 34 |

Under `both`, 211 of 672 acknowledged deletes had one retained copy. When R1 dies before
committing, the primary waits, R1 is marked down, and the delete is acknowledged in the new
interval. R2 had committed it as a non-retainer, so only the primary holds it. Killing the
primary gives the mirror case. None was lost: criterion 1 counts losses after a restart. But
the permanent loss of the remaining holder within the window would lose them. The wipe runs
did not test this, since they wipe after a clean burst.

So the C8 sentence "both copies are durable at acknowledgement" holds when no retainer fails
during the operation. When one does, the operation is acknowledged with one retainer, a
degraded case the plan's definition ("an acting set of one") does not cover. `all` kept at
least two copies of every delete in every trial.

**For `EVAL_CRITERIA.md` (stage 2), definition only:** C8's ordinary replicated case should
read "two distinct retaining OSDs **that both committed the operation**". A retainer failing
during the operation gives one copy, reported with the degraded cases. This changes a
definition, not a threshold. Alternatively `all` could become the default retention policy,
which would be a design change for Vlad.

## fsck

`ceph-bluestore-tool fsck --deep true` on each of the 8 OSDs of the last set (`all-strayon`),
one at a time under noout, after its final scan (2026-12-08 00:00Z): **8/8 "fsck success"**,
36–44 s each (`results/eval/ab1/all-strayon/fsck-final.json`; `ab1.py fsck`, added after the
batch). Those OSDs had gone through 40 kills, the special cases and two full scans. The other
seven sets' OSDs, including every wiped and recreated OSD, were redeployed before any fsck:
criterion 3 has no evidence for them. `ab1-batch.sh` now runs the fsck after each set's judge.

## Deviations, all logged in `batch.log`

- `replica-strayoff`'s wipe 2 failed at its first step: the driver read osd.0's config 1 s
  after wipe 1 had recreated osd.0, before the OSD reported its config. Nothing had been
  written or deleted. Fix (`ab1.py` `config_of`): read every OSD, wait for a new one, and fail
  if they disagree. The batch resumed at wipe 2 (`ab1-batch.sh` now resumes a judged set at
  its wipes and never redoes its final scan). No run was dropped or repeated.
- fsck: see criterion 3.

## What this shows, and what it does not

- **Causal:** with stray retention off, changing only `rv_retain_policy` turns 0 lost deletes
  (`both`, `all`) into 200 (`replica`, killing its retainer) and 31 (`primary`, killing its
  retainer), on the same build, sequence and kill timing. A single retainer, the per-device
  design, loses acknowledged deletes when that retainer fails during the operation, and
  everything it held when its device is lost.
- **Two retainers** survive one permanent device loss (0 of 80), and every restart (0 lost).
  But a delete can be acknowledged with one retained copy when a retainer fails mid-operation
  (211 of 672 here). `all` keeps two copies in every case measured.
- **Stray retention** hides the single-retainer loss after a restart, with one copy on the
  OSD that failed. It is not a second retainer.
- **Not tested:** permanent loss combined with a mid-operation kill; k ≥ 2 simultaneous
  losses; wipes with stray retention on; asymmetric windows (AB4).
