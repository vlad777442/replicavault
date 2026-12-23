# Simulator log

## 2026-12-10: S1 (partly blocked) and S2; STOP for Vlad

**Setup.**
- Working in `/users/vlad777/research/replicavault`, on branch `sim`. It is the only clone on this host, and was already on `sim`.
- The root `CLAUDE.md` here is still `main`'s eval file. I left it alone and worked from `CLAUDE-sim.md`. **Vlad:** rename it to `CLAUDE.md` on `sim` if you want it to load automatically in later sessions.
- **Host:** `node0.vlad777-331255` (CloudLab Wisconsin). This is not one of the eval experiment's nodes (`vlad777-330408`), and no command went to those nodes.
- **Disks:** I formatted the two empty disks, `sdb` at `/data` and `sdc` at `/data/fast`, both ext4, after checking with `blkid` and `wipefs -n` that they had no partitions or signatures. Their contents are lost when the experiment ends.

**S1: no trace downloaded.**
- IOTTA (the IBM and Tencent traces) now serves a JavaScript proof-of-work bot challenge on both of its hosts. I did not try to get around it.
- The Alibaba trace's link comes only after a survey that asks for the requester's details.
- Everything else for S1 is ready:
  - the formats are documented: Alibaba's from its README; IBM's and Tencent's inferred from third-party parsers, marked as such;
  - two streaming C++ analyzers, `sim/tools/ibmstat.cc` and `sim/tools/blkstat.cc`, are checked against hand-computed answers;
  - the selection rules are fixed in advance;
  - throughput (1.3 M lines/s worst case) makes all 1,000 Alibaba volumes feasible.
- **Found:** neither block trace records discards (R/W only).
- **Details:** `TRACES.md` §0.

**S2: `MODEL.md` written.**
- **One change from CLAUDE-sim, for Vlad to decide:** a PUT over an existing key is a RADOS overwrite. It therefore follows the epoch rule (OW §1.1; P5 §4.4): it is retained once per object per epoch, not once per PUT.
- **P0 already answered** the epoch-alignment question: wall-numbered epochs were adopted (plan amendment 2026-12-07). Aligned epochs are therefore the default, and a phase spread is optional.
- **B3 is modeled as the eval built it:** two images on the secondary, and a history at 4 MiB granularity (B3V). An idealized variant is reported alongside.
- **Open decisions:** five, in `MODEL.md` §9.

**STOP.** Waiting for Vlad:
1. Approval of the model, and the five decisions in `MODEL.md` §9.
2. The downloads in `TRACES.md` §0:
   - IBM: one small trace first;
   - Alibaba: the survey link;
   - Tencent: optional.

## 2026-12-10 (later): first IBM traces

**The files.**
- Vlad downloaded traces 002 and 004 and the README.
- They arrived inside the repository (`./data/traces/ibm-cos/`), most likely through a relative path. I moved them to `/data/traces/ibm-cos/` and removed the empty directory, so nothing was committed.
- Checksums are in `TRACES.md` §1.1a.
- The README confirms the format: 98 traces and about 88 GB in total.

**Census** (`TRACES.md` §1.4a):
- **Deletes exist, but the rate varies widely.** 002 deletes 119 objects against 126 PUTs. 004 has 0 deletes in 9.9 M requests.
- **PUT over an existing key is rare:** 14 and 2.
- **Ranges appear on GETs only.**
- **Selection needs the census of all 98 traces.**
  - Proposal: Vlad fetches the whole set with IOTTA's Unix download script (≈ 88 GB; `/data` has 1.1 TB). I read the script first, then run `ibmstat` on all 98 and choose by §1.5.

**Finding for S4: time to first miss is not observable in these traces.**
- The README says only successful (HTTP 200) requests are listed. A GET of a deleted key fails, so it never appears.
- Indeed 0 of 002's 119 deletes is followed by any request for the key.
- Options, for Vlad:
  - (a) **Predicted time to first miss.** For each deleted key with at least 2 GETs before its delete, take its own inter-GET gaps, and use the gap from its last GET as the estimate of when it would next have been read.
    - It is labelled as a model.
    - It covers only keys read at least twice before deletion.
  - (b) **Age at deletion:** the time from a key's last access to its delete, and from its PUT to its delete. That measures how live deleted data was, not when a user would notice.
  - (c) Drop S4's time-to-first-miss figure, and keep only the share of deleted bytes held, against window length.

  I'd do (a) and (b), both labelled, and say plainly that the traces cannot show a real miss.

## 2026-12-10 (later): all IBM traces fetched and counted; Tencent downloading

- **IBM, option A** (the cookie of one per-trace script, reused; Vlad's approval). It was tested first: id 36314 returned trace 002, byte-identical to Vlad's download.
- **All 110 files are here:** 98 traces, 29.8 GB.
- **Census in 5 min** (`TRACES.md` §1.4b):
  - 68 of 98 traces destroy data: 149 M DELETEs, 6.6 M overwrites, ≥ 104 TB destroyed;
  - 37 % of the deletes hit keys of unknown size;
  - COPY is a fifth method.
- **Proposed study set:** 058, 052, 094, 002 (§1.5a), with one rule deviation (052 instead of 066) for Vlad to confirm.
- **Tencent:** Vlad provided its per-trace script (part 001).
  - All 216 hourly files (212.6 GB; the known missing hour) were mapped the same way.
  - They are downloading to `/data/traces/tencent/`, one at a time.
- **Decisions for Vlad:**
  - impute the sizes of unsized deleted keys, or keep the bytes as a lower bound?
  - the study set.
- **Alibaba:** Vlad sent the OSS link from the survey.
  - The link is kept out of git.
  - The tarball is 194.3 GB. It is downloading as 8 parallel ranges at about 58 MB/s (one connection gave 12.8 MB/s), then the ranges are joined and checked against the README's MD5.

## 2026-12-10 (later): STOP lifted. Vlad approved the model and all eight decisions as recommended

- Recorded in `MODEL.md` §9, with hashed placement for per-OSD peaks in a new §7a.
- **IBM study set:** 058, 052, 094, 002, plus 045, 083 and 075.
- Unsized deletes: known bytes as the main number, imputed sizes reported alongside.
- S4: options (a) and (b).
- **Next: S3.** The block traces' S1 stats passes are still running (Alibaba about 2 h, Tencent about 4–5 h).

## 2026-12-10 (evening): S3 under way

**Tools.**
- `blksplit`, `blksim` and `blkpost` for block traces; `objsim` and `objpost` for object traces.
- Each is tested: `sim/tests/` holds a naive reference, a brute-force recomputation, direction 1 (exact by construction) and a hand-checked trace. All pass.

**S1, block traces.**
- Alibaba done (`TRACES.md` §2.3a): 94 % of block-writes are overwrites; the top 10 % of volumes write 89 % of the bytes.
- Tencent's stats pass is still running.

**S3 on the IBM study traces** (`sim/results/s3/ibm/`). Cost ratio = physical ÷ live, with E = I = 60 min and known sizes:

| Trace | Live | Deleted/day | RV T = 1 d | B1 I = 60 | B3 rgw I = 60 | RV T = 7 d | B3 rgw T = 7 d |
|---|---|---|---|---|---|---|---|
| 058 | 70 TB | 7.3 TB | 3.21 | 3.04 | 5.03 | 4.20 | 5.15 |
| 052 | 282 GB | 363 GB | 5.53 | 6.86 | 7.61 | 12.0 | 14.0 |
| 094 | 38 GB | 0.8 GB | 3.04 | 3.05 | 5.04 | 3.08 | 5.08 |
| 045 | 175 GB | 1.66 TB | **20.7** | 4.47 | 5.98 | **67.9** | 8.36 |
| 083 | 59 TB | 192 GB | 3.01 | 3.01 | 5.01 | 3.03 | 5.02 |

- **Churn buckets are where ReplicaVault loses on cost.** In 045, nearly every object is deleted within an hour of its PUT. ReplicaVault keeps all of them for the window, while B1 and B3 never capture an object that lives between two snapshots or syncs. That is the other side of RV's recovery point of 0 for deletes: B1 and B3 cannot restore those objects at all. The paper must show both sides.
- The case for per-pool windows (short for churn pools) follows directly.
- **075:** all 42 M deletes are of unsized keys, so its known-size ratio is 3.00 and only the imputed run says anything.
- **The IBM traces last 7 days,** so a 14-day window never expires in them, and "steady" is not reached for T ≥ 7 d.

## 2026-12-10 (night): Alibaba S3 and figures S-A to S-D

- **Tencent S1 done** (`TRACES.md` §3a): 33.6 B requests, 9.04 days, 96 % overwrites. Tencent is the second source for T ≤ 1 d only (9 days of trace). Its split is running, on `/data`.
- **Alibaba:** split (2 h 12 min, 0 malformed lines), `blksim` (9 min, 997 volumes), `blkpost` in three modes (7 min). Per-volume writes, working sets and objects agree with `blkstat`, and the figure series agree with the JSON exactly.
- **Figures** in `sim/figures/`: S-A (cost against median and p95 overwrite recovery point, T = 7 d; also for lower and upper), S-B (vault over the trace), S-C (records and bytes against the epoch), S-D (S4 CDFs).
- **Results:**
  - **Matched recovery point (60 min, T = 7 d, warm):** RV costs 8.4 × live, 6.4 × with asymmetric windows. B1 costs 11.0 ×, B3 as built 16.4 ×, B3 ideal 10.4 ×. RV is the cheapest at every matched recovery point, in all three modes.
  - **Absolute cost is high on these block traces** (94 % overwrites, 21 TB/day written onto about 24 TB live). A 7-day window at E = 60 holds about 140 TB of vault for 24 TB live. The 1-day window costs 3.8 ×.
  - **The epoch is the lever on records.** At T = 14 d, E = 1 holds about 900 M live records; E = 60, about 120 M.
  - **Volume 61** (90th percentile of write bytes) shows how bursty one volume's vault is.
  - **Concentration:** the top 1 % of volumes (10) hold 55 % of the fleet vault (T = 7 d, E = 60), and the top 10 % hold 92 %. The largest five are 225, 144, 58, 141 and 107.

## 2026-12-10 (night): the expected directions of MODEL §8, checked

`sim/scripts/check_directions.py`; the outputs are in `sim/results/s3/directions-alibaba-{warm,lower,upper}.txt`. Section 8 is unchanged; the outcomes are recorded here.

| # | Outcome |
|---|---|
| 1 | **Held, exactly** (by construction): B1/RV = 1.500000000000 at all 12 matched points |
| 2 | **Held:** asymmetric/symmetric = 0.623–0.628 (predicted about 0.625) |
| 3 | **Held:** B3's floor is 7.14 as built and 5.06 ideal, and RV < B3 at every matched point with T ≤ 7 d. **But the stated reason was wrong:** vault ≤ live does not hold (5.8 × live at E = 60, T = 7 d). RV still wins because B3's history grows with the same overwrites |
| 4 | **Held:** RV and B1 medians are E/2; B3's median is above B1's, and its p95 is above 0.95 I |
| 5 | **Partly held:** at T = 1 h the vault grows with E once E ≥ 6 h. **Records fall much more slowly than 1/E** (×7.6 from E = 1 to 60 min at T = 7 d, not ×60): most objects are not written in most short epochs, so the prediction's own condition does not hold fleet-wide. The figure reports the measured curve |
| 6 | **Held:** at E = I, B3 loses more legitimate bytes than RV, at every interval |
| 7 | **Held:** the top 10 % of volumes hold 92 % of the history |
| 8 | **Held:** B3's primary-side snapshot bytes are non-zero but well below B1's history |
| 9 | **Failed for IBM 058 and 083.** The RGW variant costs *more* than RADOS there: 19.5 TB against 14.5 TB of vault for 058 at T = 1 d. Each PUT over a large key sends the old version's tail objects to GC, and ReplicaVault retains each one, once per PUT, not once per epoch. In 058, PUTs over existing keys destroy 20.9 TB counted per PUT; under the RADOS epoch rule that merges to 1.8 TB. B3's full RADOS exports cost far more than `rgw` everywhere, as predicted |

**For the paper (D9):** on RGW, ReplicaVault's epoch merging applies only to heads (≤ 4 MiB). Frequently rewritten large objects keep every version's tails for the window, like versioning. This rests on the inferred RGW delete/GC path (MODEL §2.2), which should be confirmed against `rgw_rados.cc` or in S6.

## 2026-12-11: Tencent S3 (T ≤ 1 d)

- **Runs:** `blksplit` 3 h 26 min (33.6 B lines, 0 malformed, 702 records 1 s before the base clamped to 0); `blksim` 1 h 22 min (4,924 volumes with writes); `blkpost` 11 min.
- **Checks:** every volume's writes and working set agree with `blkstat`.
- **Upper bound:** Tencent publishes no device sizes, so `upper` uses each volume's highest byte touched, rounded to 4 KiB (a lower bound on capacity). That makes `upper` here a lower bound on the true `upper` cost ratio's denominator.

Cost ÷ live, warm, at matched E = I:

| | RV | RV asym | B1 | B3 as built | B3 ideal |
|---|---|---|---|---|---|
| T = 1 h, E = I = 60 | 3.07 | 3.06 | 3.11 | 7.82 | 5.18 |
| T = 1 d, E = I = 60 | 3.85 | 3.57 | 4.28 | 13.91 | 5.92 |
| T = 1 d, E = I = 1440 | 3.46 | 3.39 | 3.69 | 7.81 | 5.64 |

- ReplicaVault is the cheapest at every matched point with T ≤ 1 d, in all three modes (directions 1, 3, 4 and 6 held).
- **Skew is a little lower than Alibaba's:** the top 10 % of volumes hold 76–77 % of the history, and the top 1 % 41–44 %. The largest are 12455, 22923, 13494, 1730 and 2313.
- **Out of range, not failures:** direction 2 (0.99–1.00 in warm) and direction 8 (I = 1440) "fail" on Tencent only at T ≥ 7 d. With 9 days of trace and costs from day 8, nothing in those windows expires before the end. As decided in `TRACES.md` §3a, Tencent results are used for T ≤ 1 d only; the T ≥ 7 d rows stay in the JSON, unused.

## 2026-12-11: per-volume S3 (`sim/results/s3/pervol/`)

Each volume's own ReplicaVault cost, warm, E = 60, symmetric windows. Cost = (3 live + vault) / live.

**Alibaba (T = 7 d is steady):**
- **Seven volumes dominate:** 225, 144, 58, 141, 107, 178 and 52 each write 0.7–1.25 TB/day onto 350–420 GB of live data. Together they hold 48 % of the fleet vault, each at a cost of 18–30 × live at T = 7 d and 5.5–7.6 × at T = 1 d.
- **The median volume** (live > 1 GB, n = 506) costs 3.34 × at T = 1 d and 5.04 × at T = 7 d; p90 is 4.29 and 11.0.
- 29 % of volumes cost more than B3's floor of 7 × at T = 7 d.

**Tencent (T ≤ 1 d is used):**
- At T = 1 d, the median volume costs 3.83 ×, p90 5.25 ×, p99 12.4 ×.
- **The largest vaults sit on large volumes:** 12455, 22923 and 13494 each have about 1.9 TB live and write 0.85–0.9 TB/day; they cost about 3.5 ×.
- **The extreme ratios are small, write-heavy volumes:** 9850 writes 1.87 TB/day onto 22 GB (26.7 × at T = 1 d).

**For the paper:**
- A fleet-wide window is set by a handful of volumes that rewrite their working set several times a day.
- Per-pool or per-volume windows (S5) would cut most of the fleet's cost while leaving the median volume's window long.

## 2026-12-11: S5, dynamic windows (`sim/results/s5/`, figure S-E)

**Model:** `MODEL.md` §10, written after the S2 approval and **for Vlad to review**.
- The signal is the implementable one, built from the OSD's counters: bytes retained in H_d ÷ the pool's live bytes.
- k thresholds double the window, which never shortens. An extension also lengthens entries already in the vault (RC §9.1).
- Detection delays: 4 d (Sophos, 2025 Active Adversary Report, ransomware IR median) and 14 d (Mandiant, M-Trends 2026, global median).
- **Tests:** `sim/tests/test_s5.py` checks `expiry()` and `window_series()` against brute force: PASS. The fixed-window fleet vault equals blkpost's, to the ratio 1.0000.

**Runs:** Alibaba, `warm` and `upper` (denominator = stored data written since the trace start, or device capacity: a bracket); pools of 1, 10 and 50; 1,000 attacks per kind; about 110 s each.

**Results:**
- **Normal traffic alone extends most pools.** With thresholds of 5–50 %, 79–100 % of pools are extended in `warm`, and 50–100 % in `upper`. Even 100–800 % extends 5–15 % of pools in `upper` and 67–90 % in `warm`. Alibaba volumes retain several times their live data per week (in `warm`, the median volume's peak 7-day fraction is 215 %).
- **The extended pools are the heavy-churn ones, which dominate the vault** (S3 per-volume table). So whenever the rule catches attacks, it costs close to a fixed window at its cap.
- **A base of 1 h never catches anything at d ≥ 4 d.** Its cap, 8–16 h, is shorter than the detection delay. Any rule whose cap is below d cannot catch, whatever its signal.
- **The best dynamic case:** `upper`, N = 1, base 1 d, thresholds 5-20-50-100 %. It catches 100 % of full encryptions at d = 14 d with a 256 TB vault, against 295 TB for a fixed 14-day window: 13 % less. But it catches only 5 % of intermittent encryption and 27 % of a 2 %/day drip at 14 d: 10 % encryption crosses one threshold, which is one doubling, too short.
- **Dilution:** at N = 50, full encryption at d = 4 d is caught 75 % of the time (`upper`, thresholds 5-20-50), against 100 % at N = 1. The catches at N = 50 come mostly from false extensions.
- **Of 960 dynamic points** (modes × N × attacks × delays), 14 sit above the fixed-window curve, all by small margins (the largest is the 13 % case above).

**Conclusion for Vlad (a recommendation; the call is his):**
- On this trace, **the deletion-driven rule as specified does not separate attacks from normal churn.** The fraction normalised by live data is high for legitimate heavy writers, and an attack on a quiet volume inside a pool is diluted.
- It buys at most about 13 % capacity against a fixed window at the cap, and only for full encryption on single-volume pools.
- Options, not built:
  1. normalise against the pool's own history: an anomaly on the rate, not an absolute fraction;
  2. a signal of distinct blocks destroyed in the horizon, which an OSD cannot compute today;
  3. present dynamic windows in the paper as a negative or limited result, and recommend per-pool fixed windows: short for heavy-churn pools, the detection delay for the rest (S3 per-volume table).
- Tencent (9 d) and IBM (7 d) are too short for d = 14 d. They are not run for S5 (MODEL §10.7).

**STOP before S6:** S6 needs half a day of cluster time on the rc build, which Vlad schedules with the evaluation session. S7 (`SIM_REPORT.md`) follows S6.

## 2026-12-11: Vlad's decisions; RGW source check; S5 rules (b) and (b′)

**Decisions (Vlad):**
1. **The S5 model is approved as written** (MODEL §10). Two rules are added before any conclusion: (b), relative to the pool's own history, and (b′), by kind (MODEL §10.8).
2. **Presentation:** present (b) or (b′) if one of them gives a useful catch rate at a low false-extension rate. Otherwise present option (a): a limited result, plus per-pool fixed windows. Not (c).
3. **S6:** after the evaluation's E1 config-A runs, before the redeploy for E2. Vlad confirms the slot.
4. **RGW source check:** done (MODEL §11). The S6 add-on draft is `sim/s6/rgw-overwrite-check.md`.
5. **Push `sim`:** attempted on 2026-12-11 and **failed**. This host has no GitHub credentials (no gh, no SSH key, no credential helper), so Vlad pushes from a machine that has them.
6. **The experiment will be extended** (Vlad).
7. **The root CLAUDE.md is renamed CLAUDE-eval.md** (`95c12f5`). References inside frozen files are unchanged.

**RGW (MODEL §11):** confirmed in the v19.2.3 source.
- A PUT over a key `write_full`s the head in place. The old version's tails, under a random per-upload prefix, go to GC: eligible after 2 h, processed hourly. GC removes them through `cls_refcount_put` → `cls_cxx_remove`.
- ReplicaVault's delete hook reads the ObjectStore transaction (`OP_REMOVE`), so it retains these removals.
- So direction 9's failure is real. Two approximations are now labelled: multipart objects (all data in tails) and COPY-shared tails (refcounted).

**S5, three rules** (Alibaba, `warm` and `upper`, pools of 1, 10 and 50, 1,000 attacks per kind, plus the sixth attack, image deletion). Tests (brute force for all rules): PASS. Figures: `sim/figures/fig-se-{warm,upper}-N{1,10}-d{14,4}.pdf`.

Best configurations with at most 10 % of pools extended without an attack. Catch rate at d = 14 d; the vault as a share of a fixed 14-day window's:

| | N = 1 | N = 10 | N = 50 |
|---|---|---|---|
| `warm` | full 0.82, image deletion 0.80, intermittent 0.24, drip 0.09; 9 % extended; vault 12 % | full 0.16; 7 %; 9–16 % | full ≤ 0.12 |
| `upper` | full 0.98, image deletion 0.99, intermittent 0.92, drip 0.04; 8 % extended; vault 10 % | full 0.64; 3 %; 9–15 % | full ≤ 0.07 |

All of these are rule (b) with k = 30 and w = 1 h; L = 3 d and L = 7 d perform the same.

**Rule (a), thresholds:** dominated, as before.

**Rule (b), relative:**
- **Useful only per image.** It catches sudden attacks (full encryption, image deletion) on single-volume pools. Each pool's own trailing median absorbs heavy legitimate churn.
- **It cannot catch slow drips.** A drip doesn't spike, by design.
- **Pools of 10 or more:** its points lie on the diagonal (catch rate ≈ share of pools extended without an attack). What it catches there comes from false extensions, not detection: the attack is diluted below the pool's own variation.

**Rule (b′), by kind:**
- **Delete signal:** it catches image deletion at N = 1 every time (`warm` and `upper`), and 58 % / 32 % / 20 % at N = 10 for θ = 1 / 5 / 20 %.
- **Its zero false extensions on Alibaba hold only because the trace contains no deletes.** For context, six of the seven IBM buckets delete more than 20 % of their live data within 7 days (from 15 % in 094 up to 66 × live in 045; 083: 2 % known). So on object pools, a delete signal would extend most of them.
- **Its overwrite part** is rule (b) and behaves as above.

**Assessment for Vlad (the call is his):**
- **Rule (b) meets "a useful catch rate at a low false-extension rate" only at the granularity of one RBD image,** and only for sudden destruction. It catches about 80–98 % of full encryptions and image deletions, with 8–9 % false extensions, at 10–18 % of a fixed 14-day window's capacity.
- **That granularity is a design change.** RC §9's counters are per pool, so the rule needs per-image counters, or one pool per image. The prefix of an RBD object's name identifies its image, but the OSD does not count per prefix today.
- **For multi-image pools**, the result is (a): limited, plus per-pool fixed windows.
- **A possible framing:** "relative per-image extension catches sudden destruction cheaply; slow destruction needs a fixed window as long as the detection delay."

## 2026-12-11: Vlad's decisions on presentation and S6; S7 drafted

**Decisions (Vlad):**
- **Push:** done by Vlad.
- **Dynamic windows:** option (a) for the system: per-pool fixed windows, sized from the per-volume costs. Rule (b) with per-image counters is reported as a simulation result: catch rate, false extensions, capacity, and the dilution at 10 or more images per pool. Per-image counters (keyed by object-name prefix; omap keys in meta; no format change) are sketched as future work. **No Ceph change in this phase.**
- **S6:** not confirmed yet. Vlad gives the slot when the evaluation session reports E1 config A complete. No cluster access until then.

**S7 draft:** `sim/SIM_REPORT.md`, with S6 as a placeholder (§3).
- **New:** `sim/scripts/s7_perpool.py` → `sim/results/s7/perpool-alibaba-warm.json`.
  - Per-pool fixed windows on Alibaba, each volume its own pool, days 22–31 (S5's capacity period). The sums equal S5's fixed vaults.
  - **Results:** 14 d everywhere costs 13.2 × live. 14 d, but 1 d where a pool's own 14-day cost exceeds 7 ×, costs 4.6 ×. That gives 567 pools (50 % of live) 1 d only.
- **Correction to the previous entry:** "six of the seven IBM buckets delete more than 20 % of their live data within 7 days" was wrong. By known sizes it is four of seven (058, 002, 052, 045); with imputed sizes, all seven. The report uses the corrected statement.

## 2026-12-12: per-pool windows, `upper` bracket

- `s7_perpool.py` takes a mode argument, using S5's definitions:
  - `upper`: live = device capacity, retained = `uniq`;
  - `warm`'s output is unchanged, byte for byte;
  - `upper`'s fixed-window sums equal S5's (295.0 TB at 14 d).
- **Result:** `sim/results/s7/perpool-alibaba-upper.json`.
  - 14 d everywhere costs 5.28 × capacity, already below B3's floor of 7.
  - With X = 7, 48 pools (9 % of capacity, 79 % of the 14-day vault) get 1 d, and the fleet costs 3.62 ×.
  - The `warm` figures are 13.18 ×, 567 pools (50 % of live) and 4.57 ×.
- `SIM_REPORT.md` §0 item 4 and §5 now give both modes.

## 2026-12-13 to 12-18: S6 slot; young-object rule (v2 candidate)

- **S6 slot (Vlad):** after the evaluation's campaign 3, before the redeploy for E2. The evaluation session hands over the cluster, and Vlad confirms the start. No cluster access until then.
- **Young-object rule:** a delete or RGW tail removal of an object created within the current epoch is not retained (MODEL §12; SIM_REPORT Appendix A). Main results are unchanged.
  - **Code:**
    - `objsim` gained per-epoch `yd_*` and `yt_*` series. The 232 existing output files of 002/045/052/058 are byte-identical, and so is `objpost`'s JSON.
    - `objpost.py`'s `main()` is now guarded, so it can be imported.
  - **IBM, T = 7 d, E = 60:**
    - 045: 67.9 → 6.40 × (rados). RGW: 47.6 × judged at the OSD (GC time), 6.34 × at request time.
    - 058: 4.20 → 3.16 ×.
    - 052: unchanged (deletes are of old objects).
    - Young deletes are 90–94 % of deletes in 045 and 058. Their recovery point is uniform below E (median 30 min, p95 56–57 min at E = 60), where today's rule gives 0.
  - **Alibaba:** unchanged by construction (no deletes). For image deletion, the bound on the lost share is a mean of 0.3 % at E = 60 and 6.1 % at E = 24 h.
  - **Finding:** at E ≤ 60 min, GC's 2-hour delay means the OSD never sees an RGW tail as young. Most of the RGW saving needs request-time knowledge from RGW.

## 2026-12-21: S6 prepared (`sim/s6/`); the evaluation session runs it

- **Vlad's settings:** `rc-eval` `8fa1b44`, `rv-full-wallep`, config A, epoch 600 s, windows 48 h; a 3 h slice at real speed; a librbd replayer from `scripts/dyn/d03.py` (branch `dyn`); full pre-fill; the prediction committed before the run; 10 % target. The evaluation session runs S6 and returns the results, so this session never logs in to the cluster.
- **S6 validates retained bytes and records, not release** (SIM_REPORT §3).
- **Slice, by a rule fixed before any candidate was seen** (`pick_slice.py`; the rule is in `s6/README.md`). `slicescan` covered 136,623 windows of 909 volumes (corrected 2026-12-22; it said 983); 17 volumes with split files over 1.5 GB (more than 125 M writes) were left out as too busy. 192 windows in 5 volumes pass. The seeded draw gave volume 132, day 27, 21:00–24:00.
- **Original timestamps:** the split files keep whole seconds and whole blocks, so the slice was cut from the raw archive again (`rawslice.cc`).
- **Two settings d03 leaves at their defaults matter here.** librbd's write-around cache acknowledges a write before the OSDs have it, and its `simple` scheduler merges writes in flight. The S6 replayer turns both off, so that the logged times bound when the OSDs applied each write.
- **Two corrections to earlier work of mine:**
  - **The RGW add-on's draft was wrong.** With all four PUTs in one epoch, version 1's head was created in that epoch, and nothing of it is retained. Version 1 is now written one epoch earlier.
  - **MODEL §11, item 2, refined.** A PUT over an existing key removes and recreates the head in one op. Retained bytes are as modelled; there are extra empty records, one per PUT.
- **Checks, all without the evaluation's cluster:**
  - the S6 model equals `slicescan` on the slice, and equals `blksim` and a byte map on synthetic writes;
  - `run_s6.py` runs every step, a failed scan with its resume, and `cleanup` on a simulated cluster. This found a bug in `cleanup` that would have left the 48 h policy in place;
  - `replay.py` ran against real librbd on a throwaway vanilla 19.2.3 cluster on this host (Ubuntu's packages, unpacked and not installed; loopback only; removed afterwards). 2,500 writes were each issued within 0.6 ms of their time and logged once, and the image read back byte for byte;
  - `rgw_check.py write` ran against a real RGW 19.2.3 there: 15 tails per version, 45 in GC, 16 objects left.
- **Not tested before the run:** the real build's records, the scan over ssh, and the policy change on real hosts.
- **Prediction, committed before the run:** per copy 2,154 records and 6,704,910,336 bytes, over 19 epochs (`s6/prediction.tsv`). The cut slice equals the split file's writes, 54,596 of 54,596.

## 2026-12-22: S6 done; simulator and disk identical

- **Run by the evaluation session** on config A with the `c612507d` tools; results on `main` (`e0b4a409`, `results/eval/s6/20261222T145230Z/`).
- **Per copy:** 2,154 records and 6,704,910,336 bytes, predicted, simulated and measured, with all 2,154 (object, epoch) pairs identical on the primary and the retainer. The run was valid, and the RGW check passed.
- **Rechecked here:** `compare.py` reproduces `compare.json` byte for byte; separate code on the raw log and both scans gives the same records; the OSDs' used data grew by the retained bytes + 0.02 %.
- **m_rec:** 9 KB per record at most, rough (RocksDB +38.8 MB for 4,308 records, PG logs included). Results still use 0.
- **No model change was needed.** Not validated: release, `warm` and `lower`, sub-4 KiB writes, writes at a boundary, contents of the retained bytes (SIM_REPORT §3).

## 2026-12-22: S5b, rule (b) as the dynamic build runs it

- **Vlad's settings:** 10-min epochs, k = 30, w = 1 h, L = 3 d, floor 0.1 %, base 1 h, incident 14 d, eligibility after L; per OSD on 8 and 100 OSDs; an image is caught only if every attacked object is extended on a holder; an attack on all images at once, with and without a cap.
- **Order of commits:** model and expectations `05d6af33`, code and tests `9b6ccc90`, then the runs.
- **Code:** `tools/sharesim.cc`, `scripts/s5b.py`, `s5b_check.py`, `s5b_why.py` (written after the first results, to explain them), `tests/test_s5b.py`. The tests compare with brute force and with a transcription of the build's trigger and cap code. All seven planted bugs are caught, one only after the drip test was strengthened.
- **The first run stopped at its own check:** I had hard-coded 998 volumes, counting `summary.tsv`. There are 997, as in S5. The check now compares with blksim's list. No result existed at that point.
- **Results:** SIM_REPORT §6.4, `results/s5b/`. With 100 OSDs, full encryption caught 0.45 / 0.98 (`warm` / `upper`), images falsely extended 72 % / 21 %. Several expectations missed, mostly in `warm`.
- **For the dynamic build:** its cap counts an image's last 3 days even when they are already released, and the example cap of 200 GB fills from false triggers alone. The 60-min numbers in `DYN_REPORT.md` §7 should be replaced.

## 2026-12-23: S5c, a minimum trigger size and the changed cap

Vlad: "proceed with recommendations" (replace `DYN_REPORT.md` §7's figures, change the cap's accounting and example, both on `dyn`; the minimum size was offered as optional and is run here).
- **Minimum trigger size: not recommended.** By the criterion committed first (`f37318d8`), the half variant loses 0.024 of full encryptions in `warm` on 100 OSDs, against 0.02 allowed. SIM_REPORT §6.5.
- **The changed cap works as intended:** at 100 % of live data it catches as much as no cap, except in `warm` on 100 OSDs.
- **Checks:** no minimum equals S5b exactly; the no-cap pool runs too; all brute-force tests pass, with a new one for the minimum.
- Results: `results/s5c/`. Runs: `scripts/s5b.py --min F [--half]`, `--backs 3` for the changed cap.
