# The early-release checker (Phase 2 step 4), validated 2026-12-05

`scripts/eval/rv-early.py`. The expected-entry manifest is built from the client's side, never from the vault:
- **What was destroyed:** the workload manifest.
- **Where:** each object's PG, mapped locally (`scripts/pgmap.py`, checked against `ceph osd map`), and the acting sets from a stamp taken just before the incident.
- **Holders:** the acting primary and the retainer, rank 1 after the primary (`replicavault::retainer_osd`; `rv_retain_policy` respected).
- **Deadline bracket per holder:**
  - lo = vault time at the stamp before + window;
  - hi = vault time at the stamp after + window, where the window is T1 for the primary role and T2 for the retainer, as in the policy file;
  - records also get the two-epoch hold.

  The chain rule only lengthens a deadline, so lo is a safe floor.

Observation: there is no online listing of vault entries (the OSD has only `rv clock dump` and `rv counters dump`, and a new command would be a code change outside the ablation options). So each probe stops one OSD (noout), scans its vault offline with `vault-scan.py --list-only` and the build's `ceph-objectstore-tool`, and restarts it.
- **Downtime:** 4–5 s per probe in these tests.
- **Reclaimer:** it runs only inside the OSD (`OSD::rv_reclaim_start`), so a scan never releases anything.
- **Vault clock:** the rc tool does run the store's vault clock while mounted (RC_REPORT §8 rule 4), so each probe records the OSD's clock dump just before the stop. The observation time is bracketed by [vault time at the dump, + wall time until the stop].

**Schedule:** one pre-probe per cluster of deadlines on each OSD, `margin` vault seconds before the earliest. Primary (T1) and retainer (T2) entries on one OSD therefore get separate probes. One post-probe follows at the latest deadline + the release bound + 2 min.

**Verdicts:**
- **early:** absent at a probe below lo. The criteria's failure.
- **ok:** present below lo, absent after hi.
- **straddle**, **late**, **never_seen** (the last counts as early unless an initial probe showed the entry was never created).
- **Resolution:** each ok entry records how long before lo it was last seen (`presence_margin_s`). The result's maximum is the check's resolution: a release inside that margin is not seen.

## Validation

Both runs used windows of 30 min (T1) and 20 min (T2), on the rc-eval primary `5eb26ecf…` (config A).

**Run 1** (`results/eval/phase2/rv-early-test/`, `test-rv-early.sh`):

| Pool | What | Expected | Checker |
|---|---|---|---|
| ed | 40 deletes | ok | 80 holder copies ok, 0 early |
| ew | 20 overwrites (records) | ok | 40 ok, 0 early |
| en | 40 deletes, then root shortens en's windows to 1 min | early (intended) | 80 ok: **inconclusive**, see below |

Two findings from run 1:
- **en was not released early enough to be seen.** Every deleted object also leaves an overwrite record. The record is held two epochs from its epoch start, and through the chain rule it holds the delete entry too. So the shortened window could release en no earlier than 10–20 min after the incident, after the pre-probes at about 10 min. The OSDs were right. The test's timing was wrong.
- **The resolution was 1,195 s.** Run 1 had one pre-probe per OSD, before its earliest (T2) deadline, so the T1 entries were last seen 20 min before their own deadline. Fixed: one pre-probe per deadline cluster, and the margin is now reported.

**Run 2, the negative control** (`results/eval/phase2/rv-early-neg/`, `test-rv-early-neg.sh`): the incident was placed 8 min into every OSD's epoch (`rv-epochs.py wait`, G = 4.2 s), then en2's windows were shortened to 1 min. The forced release followed about 12 min after the incident, before the pre-probes at deadline − 5 min. **Checker: 80 of 80 holder copies early, pass = false**, e.g. osd.5's primary copy absent 261 s of vault time before its earliest deadline.

Not yet run with the fixed scheduler: a positive case. Run 1's ed and ew passed with one probe per OSD, and the scheduler change only adds probes. The first windowed experiment (P0 or E1) is its first full use.

Cost in experiments: each probe takes an OSD down for about 5 s (degraded PGs, then recovery of what was written meanwhile). This matters for performance runs, so the checker runs only in windowed experiments (E1, E4, AB), never during E2 measurements.
