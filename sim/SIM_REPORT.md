# ReplicaVault trace simulator: report (S7)

**Status: complete draft for review, 2026-12-22.** The model's count of retained bytes and records was checked against the real system (S6, §3): identical, record for record, on one 3 h slice of one volume. **Release, the `warm` and `lower` modes, deletes on RBD and the costs of the baselines were not checked**, and rest on the reports and code the model cites.

Sources: `sim/TRACES.md` (traces), `sim/MODEL.md` (model; §-numbers below are MODEL's unless stated), `sim/LOG.md` (run log), `sim/results/` (derived results), `sim/figures/` (figures). RC = `results/rc/RC_REPORT.md`, OW = `results/ow/OW_REPORT.md`, P5 = proposal revision 5, PLAN = `notes/eval/plan.md` (all on `main`).

---

## 0. Findings in one page

1. **ReplicaVault is the cheapest system at every matched recovery point, on both block traces.** Alibaba, 7-day window, epoch = snapshot interval = 60 min (`warm` mode): ReplicaVault costs 8.4 × live (6.4 × with the retainer's window at a quarter of the primary's), in-cluster snapshots (B1) 11.0 ×, and a second cluster (B3) 16.4 × as built (10.4 × ideal). The ordering holds in all three bounding modes (§4.1).
2. **But retention on these block workloads is expensive in absolute terms.** 94 % of Alibaba's block writes overwrite data, and the fleet writes 21 TB/day onto about 24 TB of live data. A 7-day window holds about 140 TB of vault, 5.8 × live; a 1-day window holds 0.85 × live (§4.2).
3. **A few volumes set the fleet's cost.** The top 10 % of Alibaba volumes hold 92 % of the vault, and seven volumes hold 48 %. Tencent is less skewed (top 10 %: 77 %) (§4.1, §5).
4. **The system's answer is per-pool fixed windows** (Vlad's decision, option (a)). On Alibaba, a 14-day window for every volume costs 13.2 × live (`warm`) to 5.3 × (`upper`). Giving a 1-day window to the volumes whose own 14-day cost exceeds 7 × cuts the fleet to 4.6 × (`warm`) to 3.6 × (`upper`). Those volumes lose protection beyond one day. They are 50 % of live data in `warm`, and 9 % of capacity in `upper` (§5).
5. **Dynamic windows do not pay off for the system as built.** The threshold rule of P5 §4.6 is dominated by fixed windows. A rule relative to each pool's own history (rule (b)) catches 82–98 % of full encryptions and 80–99 % of image deletions at 10–12 % of a fixed 14-day window's capacity. It extends about 8–9 % of unattacked pools, but only when each pool is a single RBD image. With 10 or more images per pool, the attack is diluted below the pool's own variation, and catch rate ≈ false-extension rate. Slow drips are never caught. Rule (b) per image is reported as a simulation result, and per-image counters as future work. No Ceph change is made in this phase (§6). **Judged as the dynamic build judges it, on each OSD's own share with 10-min epochs, the rule does worse, and how much worse depends on the size of the shares** (§6.4): with 100 OSDs, every object of a fully encrypted image is saved in 45 % (`warm`) to 98 % (`upper`) of attacks, and 72 % to 21 % of never-attacked images are extended on at least one OSD.
6. **On object storage, deleted objects are mostly never wanted again, and churn pools are where ReplicaVault loses on cost.** In IBM trace 045, nearly every object is deleted within an hour of its PUT; ReplicaVault keeps them all (20.7 × live at T = 1 d), while snapshots never capture them. RGW's per-PUT tail retention makes large, frequently rewritten objects cost like versioning (direction 9 failed, confirmed in the source, §2.3) (§4.4, §7).

---

## 1. Traces

| Trace | Source and citation | License | Size | Used for | Notes |
|---|---|---|---|---|---|
| **Alibaba Cloud block traces** | github.com/alibaba/block-traces; J. Li, Q. Wang, P. P. C. Lee, C. Shi, "An In-Depth Analysis of Cloud Block Storage Workloads in Large-Scale Production", IEEE IISWC 2020 | CC BY 4.0 | 194.3 GB compressed; 20.23 B requests; 1,000 volumes, 997 with writes; 31 days (January 2020) | the main trace: S3, S5 | R/W only, no discards; volume capacities in `device_size.csv` |
| **Tencent Cloud Block Storage** | SNIA IOTTA trace 27917; Y. Zhang et al., "OSCA: An Online-Model Based Cache Allocation Scheme in Cloud Block Storage Systems", USENIX ATC '20 | SNIA Trace Data Files Download License | 212.6 GB compressed, 216 hourly files (one known missing hour); 33.6 B requests; 4,995 volumes; 9.04 days (2018) | S3, T ≤ 1 d only | R/W only; no capacities (the highest byte touched is used, a lower bound) |
| **IBM Cloud Object Storage** | SNIA IOTTA key-value set 36305; O. Eytan, D. Harnik, E. Ofer, R. Friedman, R. Kat, "It's Time to Revisit LRU vs. FIFO", HotStorage '20 | SNIA Trace Data Files Download License | 98 traces, 29.8 GB compressed; 7 days each (2019) | S3 (object model), S4 | 68 of 98 traces destroy data; study set 058, 052, 094, 002, 045, 083, 075 |

URLs, sha256 sums, formats, the per-trace census and the selection rules are in `TRACES.md`. No raw trace is in git. Only scripts and small derived results are committed.

**Selection.**
- **All volumes** of both block traces are simulated. No sample is used.
- **IBM:** seven traces, chosen by a rule fixed before the census (`TRACES.md` §1.5, §1.5a). They are:
  - the most destroyed bytes per day (058);
  - the highest destroyed share among traces with ≥ 1,000 destruction events (052);
  - the median (094);
  - a small trace with known answers (002);
  - three added by Vlad: 045 (churn), 083 (large, few deletes) and 075 (all deletes of unsized keys).

---

## 2. The model

`MODEL.md` is the full definition, approved by Vlad on 2026-12-10 (S2), with the S5 addendum (§10) approved on 2026-12-11. This is a summary.

### 2.1 What each system keeps

- **ReplicaVault, block (§1).**
  - Per 4 MiB object and epoch E, the first write to each 4 KiB block that existed at the epoch start retains that block once (OW §1.1; P5 §4.4).
  - One record exists per (object, epoch) touched.
  - There are two copies, on the primary and the rank-1 retainer, with windows T1 and T2 (P5 §4.1, §4.6). Vault data is not replicated further.
  - A record expires at its epoch's end + T (RC §3, §7).
  - Deletes retain the object's bytes from the delete time, zero-copy (P5 §4.2).
  - Epochs are wall-aligned, the design adopted after P0 (PLAN, amendment 2026-12-07).
- **ReplicaVault, objects (§2, §11).**
  - A DELETE retains the object × 2.
  - A PUT over a key overwrites the RADOS head in place, which follows the epoch rule. RGW sends the old version's tails to GC, and ReplicaVault retains each tail from its removal, 2–3 h later.
- **B1, in-cluster snapshots (§3).**
  - Copy-on-write of the blocks overwritten after each snapshot. This is the same function as ReplicaVault's retention at E = I.
  - Replicated × 3 like all PG data (`PrimaryLogPG.cc` `make_writeable` → `_make_clone`).
  - The snapshots are kept for H = T + I, so the oldest restorable state matches ReplicaVault's.
- **B3, second cluster, as the evaluation built it (§4; B3V).**
  - Two images per volume on the secondary × r2 = 2.
  - A 4 MiB-granular history, plus the primary's mirror snapshots.
  - Syncs complete in FIFO order on a shared 10 Gb/s link.
  - "B3 ideal" is the stronger variant: one image, block-granular history. It is not possible on 19.2.3.
- **Recovery point (§5).**
  - Incidents are drawn uniformly over the measured period, and distributions are reported.
  - ReplicaVault: 0 for deletes; the time since the attacked epoch's start for overwrites.
  - B1: the time since the newest snapshot.
  - B3: the time since the source time of the newest *completed* sync.

### 2.2 Bounding modes for the unknown pre-trace contents (§1.3)

A block trace does not say which blocks held data before it began. Every system is costed under the same three assumptions:
- **`warm`** (main): days 1–7 only build the set of existing blocks; costs are measured from day 8.
- **`lower`**: no block exists before the trace.
- **`upper`**: every block below the volume's capacity exists.

### 2.3 Simplifications

All are listed in `MODEL.md` §7. The ones that move numbers:
1. **Pre-trace contents:** bracketed by the three modes.
2. **No failures, role changes, chain rule, compression, strays or fragmentation.**
3. **Release exactly at expiry:** the release rate is flagged, not modeled.
4. **Record metadata m_rec = 0.** S6 gives a rough 9 KB per record at most (§3); RocksDB amplification is not modeled. **Every ReplicaVault cost in this report is data only.**
5. **B3:** fleet-wide FIFO sync queue; transfer at extent granularity; the initial full copy is not modeled.
6. **Placement is hashed, not CRUSH:** it affects per-OSD peaks only.
7. **Object traces:** live bytes are a lower bound (keys are known only once a request carries their size). 37 % of deletes are of unsized keys, so known bytes are a lower bound and an imputed number is given beside them.
8. **RGW (§11, checked in the v19.2.3 source):**
   - multipart objects keep all their data in parts, which the model's head = min(size, 4 MiB) understates;
   - tails shared by server-side COPY are refcounted, which the model overstates.

---

## 3. Validation against the cluster (S6): **simulator and disk identical**

**Result (2026-12-22):** on both the primary and the retainer, the disk held exactly what the simulator computes: **2,154 records and 6,704,910,336 bytes per copy**, the same as the prediction committed before the run (`c612507d`). The target was 10 %; the difference is 0.

The evaluation session ran S6 on its cluster. Results: `results/eval/s6/20261222T145230Z/` on `main` (`e0b4a409`). Tools, slice and instructions: `sim/s6/`.

**What it validates, and what it does not.** S6 compares the **bytes and records retained** by the overwrite rule (MODEL §1.1) with the disk. The windows are 48 h, so nothing expires before the scan. **Release is not validated:** expiry times, release throughput and the vault's steady-state size at a window T remain model results. So do delete entries on RBD, since the trace has no deletes.

**Setup:**
- **System:** build `rc-eval` (`8fa1b44`), profile `rv-full-wallep`, config A, epoch 600 s on the wall clock.
- **Slice:** 3 h of Alibaba volume 132 (day 27, 21:00–24:00), drawn by a seeded rule fixed beforehand (`sim/s6/README.md`): 54,596 writes, 8.20 GiB written onto 2.79 GiB of distinct blocks, 24 % of it rewritten within its epoch. One volume and one evening: S6 tests the mechanism, not the fleet's mix.
- **Pre-fill:** every block the slice touches is written before the replay, and the replay starts just after an epoch boundary. This is the `upper` mode's assumption, made true on the cluster.
- **Replay:** at real speed through librbd, one write per trace write, with librbd's cache and write merging off. Issue and completion times are logged.

**Three numbers, per epoch and per copy:**
1. **predicted** from the trace alone, committed before the run (`sim/s6/prediction.json`);
2. **simulated** from the logged issue times;
3. **measured** by the disk scan (`scripts/owrestore.py`), on the primary and on the retainer.

The target is agreement of 2 with 3 within 10 %, for bytes and for records. If they disagree, the model is fixed, not the measurement. Writes in flight at an epoch boundary are flagged, because their epoch is not known.

**Checks made before the run, without the cluster:** on the slice, the S6 model equals `slicescan`, and on synthetic writes it equals `blksim`, record for record and block for block. The replayer was run against librbd 19.2.3 on a local vanilla cluster.

**Measured** (per copy):

| Quantity | Predicted from the trace | Simulated from the log | Primary | Retainer | Simulated vs measured |
|---|---|---|---|---|---|
| retained bytes (4 KiB units) | 6,704,910,336 | 6,704,910,336 | 6,704,910,336 | 6,704,910,336 | 0 % |
| records | 2,154 | 2,154 | 2,154 | 2,154 | 0 % |
| (object, epoch) pairs identical | | | 2,154 of 2,154 | 2,154 of 2,154 | |
| RGW: head records with data / tail entries | 1 / 45 | (same) | 1 / 45 | 1 / 45 | 0 |

- **The run was valid.** All 54,596 writes succeeded, each issued at most 18 ms late. None was in flight at an epoch boundary (the closest was 9 ms away). No PG moved, every record was readable, and the deep fsck was clean on all 8 OSDs. The image read back as written.
- **Checked a second time here,** from the raw files with separate code: the replay log against the slice, a recount of the blocks, and both disk scans (one OSD at a time, and with all OSDs stopped). Same records, same bytes, and none on the third replica.
- **Physical space agrees.** The OSDs' used data grew by 13,412,179,968 bytes over the replay, against 13,409,820,672 retained on the two copies: 0.02 % more.
- **RGW:** as MODEL §11 says. The head's epoch-start content was retained once, with three empty records from the three PUTs, and all 45 replaced tails were in the vault on both copies.

**Why exact agreement is plausible.** With a full pre-fill and no write at a boundary, the retained set follows from the epoch rule alone; nothing in it is a fitted parameter. S6 shows that the rule in the model is the rule in the code, including repeated writes within an epoch (24 % of the written blocks).

**What it does not show:**
- **Release** (above).
- **Blocks not written before the window** (`warm`, `lower`): the pre-fill made every block exist.
- **Writes under 4 KiB, or in flight at a boundary:** the slice had none.
- **Other volumes:** this is one volume, at a light load of 5 writes/s.
- **That the retained bytes are the right ones:** the scan read them back but did not compare them with the old contents.

**Metadata per record, m_rec: about 9 KB at most, a rough figure.** After a full compaction, the OSDs' RocksDB had grown by 38.8 MB over the replay, for 4,308 new records with 21 extents each on average. That is 0.3 % of the retained bytes. It also includes PG logs and object metadata, so a record itself costs less, but BlueFS allocates in large units, so the figure is imprecise. Results still use m_rec = 0.

---

## 4. Results and figures

Figures are in `sim/figures/`, as PDF, two-column width (7.0 in), 7 pt text, in an 8-slot colorblind-safe palette (`sim/scripts/plots/common.py`). They have no titles inside, and every axis carries units. Each figure script is in `sim/scripts/plots/` and is run on the derived results.

### 4.1 Figure S-A: cost against recovery point

Files:
- `fig-sa-cost-vs-rp.pdf` (`warm`), with `-lower` and `-upper` variants;
- `.points.json` beside each, with the plotted values.

**Draft caption.** *Storage cost (physical bytes ÷ live bytes) against the overwrite recovery point: (a) median, (b) 95th percentile. Alibaba fleet, 997 volumes, 7-day window; B1 and B3 keep history H = T + I. ReplicaVault points are epochs of 1 min to 24 h; B1 and B3 points are intervals of 15 min to 24 h. Steady state: every quantity is averaged from the end of the first full window to the end of the trace. ReplicaVault's delete recovery point is 0 and is not shown.*

**Paragraph for the paper.** At every matched recovery point, ReplicaVault is the cheapest way to keep a week of history on the Alibaba fleet. At a 60-minute epoch or interval, it costs 8.4 × the live bytes, against 11.0 × for in-cluster snapshots and 16.4 × for a second cluster as deployed (10.4 × for an idealized one). The retainer's window can be a quarter of the primary's, which brings ReplicaVault to 6.4 ×. The gap to snapshots is the replication factor: both pin the same overwritten blocks, but snapshot clones are replicated three times and ReplicaVault's records twice. The gap to the second cluster is its full baseline copy. The ordering holds when every block below each volume's capacity is assumed to exist before the trace (`upper`: 4.1 / 3.7 / 4.7 / 8.9 / 6.1 ×), and when none is (`lower`: 8.6 / 6.6 / 11.5 / 17.0 / 10.7 ×). On the Tencent trace, at a 1-day window, the values are 3.85 / 3.57 / 4.28 / 13.91 / 5.92 ×.

| T = 7 d, E = I = 60 min | RV | RV asym | B1 | B3 as built | B3 ideal |
|---|---|---|---|---|---|
| Alibaba `warm` | 8.36 | 6.37 | 11.04 | 16.36 | 10.43 |
| Alibaba `lower` | 8.64 | 6.55 | 11.47 | 17.02 | 10.71 |
| Alibaba `upper` | 4.13 | 3.71 | 4.69 | 8.94 | 6.14 |
| Tencent `warm`, **T = 1 d** | 3.85 | 3.57 | 4.28 | 13.91 | 5.92 |

### 4.2 Figure S-B: vault over time

File: `fig-sb-vault-over-time.pdf`.

**Draft caption.** *ReplicaVault's vault (both copies) over the Alibaba trace, epoch 60 min, windows T1 = 1 d and 7 d, symmetric (T2 = T1) and asymmetric (T2 = T1/4) windows. (a) The fleet, in TB, with live bytes (one copy) for scale. (b) Volume 61, at the 90th percentile of bytes written, in GB. Costs are measured from day 8 (`warm`).*

**Paragraph for the paper.** Over the fleet, the vault is steady once the window has filled. At T = 7 d it averages 140 TB (peak 146 TB) on 24 TB of live data; the asymmetric windows hold 88 TB. A single volume is much burstier. Volume 61 has about 104 GB live, and its 7-day vault swings between 138 and 260 GB; at a 1-day window, it swings between 13 and 47 GB. Capacity planning per pool must therefore budget for peaks, while the fleet total is predictable.

### 4.3 Figure S-C: the epoch length

File: `fig-sc-epoch-records-bytes.pdf`.

**Draft caption.** *The two costs of the epoch length, Alibaba fleet, symmetric windows, steady state: (a) live vault records (millions), (b) vault bytes (TB, both copies), against epoch length E from 1 min to 24 h, one line per window T.*

**Paragraph for the paper.** The epoch trades recovery point against records, not bytes. From E = 1 min to 60 min, at T = 14 d, live records fall from about 908 M to 119 M (× 7.6, not × 60). Most objects are not written in most short epochs, so the record count falls far more slowly than 1/E. Vault bytes fall by about a quarter over the same range at T = 7 d (from 7.4 × to 5.4 × live), because overwrites of the same block within one epoch merge. At long windows, bytes keep falling with E. At T = 1 h, they rise once E ≥ 6 h: a record lives E + T, and the lifetime term dominates.

### 4.4 Figure S-D: how long a deleted object stays wanted (S4)

File: `fig-sd-s4-cdf.pdf`.

**Draft caption.** *Deletes in the IBM COS study traces: (a) the predicted time from a delete to the next read the key would have received (a model: a periodic reader at the key's own mean inter-GET gap, for keys with at least two GETs before the delete); (b) the age of the object at deletion, since its last PUT. Traces with fewer than 50 values in a panel are left out of it. Dotted lines: 1 h, 1 d, 7 d.*

**Paragraph for the paper.** The traces list only successful requests, so a read of a deleted key, a "miss", is never observed. Panel (a) is therefore a model, not a measurement. Under that model, nearly every mistaken delete is noticed within hours:
- In 058, 98 % of the predicted-to-be-read deleted bytes would be read within 1 h, and all of them within 1 d. In 045 and 052, all are read within 1 h.
- 083 is the exception: 9 % within 1 h, 75 % within 1 d, and 100 % within 4 d.

Panel (b) shows the other side. In the two busiest buckets, deleted objects are short-lived: the median age at deletion is 9 s in 058 and 1 min in 045. In 052 it is 16 h, and in 083 3.7 d. The predicted time to first miss covers few deletes, though: 0.4 % of 058's, 52 % of 045's and 0.8 % of 083's. Most deleted keys are never read twice before deletion.

S4's capacity cost, as an estimate of the deletes-only vault: 2 copies × deleted bytes per day × W, ÷ live.

| Trace | W = 1 h | 1 d | 7 d | 14 d |
|---|---|---|---|---|
| 058 | 0.009 | 0.21 | 1.44 | 2.88 |
| 052 | 0.11 | 2.57 | 18.0 | 36.0 |
| 094 | 0.002 | 0.04 | 0.30 | 0.59 |
| 045 | 0.79 | 19.0 | 133 | 266 |
| 083 | < 0.001 | 0.007 | 0.05 | 0.09 |

Windows past 7 d extrapolate the 7-day trace.

### 4.5 Figure S-E: dynamic windows

Files:
- **main pair:** `fig-se-warm-N1-d14.pdf` (pools of one volume) and `fig-se-warm-N10-d14.pdf` (pools of ten);
- **variants:** the 4-day detection delay (`-d4`) and the `upper` mode.

**Draft caption.** *Three dynamic-window rules against fixed windows, Alibaba, pools of N volumes, detection 14 days after the attack. Top row: catch rate (share of the attack's bytes still held at detection) against the fleet vault, in TB, log scale. Bottom row: catch rate against the share of pools extended with no attack. Columns: full encryption, intermittent encryption (10 % of each MiB), a 2 %/day drip, image deletion. Markers: ▲ thresholds on the destroyed fraction (rule a), ● relative to the pool's own history (rule b), ◆ by kind (rule b′). Colors: base window. Fixed windows of 1 h, 1 d, 8 d and 14 d are the reference.*

**Paragraph for the paper.** See §6. In one sentence: a pool's own history separates a sudden attack from heavy legitimate churn only when the pool is one image, and nothing separates a slow drip.

### 4.6 IBM, object model (S3)

`sim/results/s3/ibm/`. Cost ÷ live, E = I = 60 min, known sizes:

| Trace | Live | Deleted per day | RV, T = 1 d | B1, I = 60 | B3 rgw, I = 60 | RV, T = 7 d | B3 rgw, T = 7 d |
|---|---|---|---|---|---|---|---|
| 058 | 70 TB | 7.3 TB | 3.21 | 3.04 | 5.03 | 4.20 | 5.15 |
| 052 | 282 GB | 363 GB | 5.53 | 6.86 | 7.61 | 12.0 | 14.0 |
| 094 | 38 GB | 0.8 GB | 3.04 | 3.05 | 5.04 | 3.08 | 5.08 |
| 045 | 175 GB | 1.66 TB | **20.7** | 4.47 | 5.98 | **67.9** | 8.36 |
| 083 | 59 TB | 192 GB | 3.01 | 3.01 | 5.01 | 3.03 | 5.02 |

**For the paper.** On object pools, ReplicaVault is close to B1 and cheaper than B3, except in churn pools. In 045, objects are deleted within minutes of creation; ReplicaVault keeps each one for the window, while B1 and B3 never capture them. This is the cost side of ReplicaVault's recovery point of 0 for deletes, which B1 and B3 cannot offer for such objects at all. It is also the clearest case for per-pool windows.

---

## 5. Per-pool fixed windows (the recommendation for the system)

Vlad's decision 2, option (a). Script: `sim/scripts/s7_perpool.py`; results: `sim/results/s7/perpool-alibaba-{warm,upper}.json`.

**Setup.**
- Alibaba, E = 60, symmetric windows, each volume its own pool.
- Every volume's vault is averaged over the same steady days 22–31, the period S5 uses. The sums equal S5's fixed-window fleet vaults in both modes.
- Two modes, bracketing the unknown pre-trace contents (S5's definitions):
  - `warm`: live data = blocks written since the trace start, 27.5 TB over those days;
  - `upper`: live data = device capacity, 129.5 TB.
- **The policy:** every pool keeps 14 d, except pools whose own 14-day cost exceeds X × live; those get a short window.
- A pool's cost depends on the mode's denominator, so the same X selects different pools in each mode.

| Policy | `warm`: pools short (share of live) | `warm`: fleet vault, cost | `upper`: pools short (share of capacity) | `upper`: fleet vault, cost |
|---|---|---|---|---|
| 14 d for all | — | 280 TB, 13.18 × | — | 295 TB, 5.28 × |
| 7 d for all | — | 141 TB, 8.11 × | — | 146 TB, 4.13 × |
| 1 d for all | — | 20.5 TB, 3.74 × | — | 21.1 TB, 3.16 × |
| 14 d; 1 d where own cost > 15 | 262 (29 %) | 77 TB, 5.78 × | 29 (6 %) | 115 TB, 3.89 × |
| 14 d; 1 d where own cost > 10 | 434 (35 %) | 63 TB, 5.27 × | 38 (8 %) | 88 TB, 3.68 × |
| **14 d; 1 d where own cost > 7** | 567 (50 %) | **43 TB, 4.57 ×** | 48 (9 %) | **80 TB, 3.62 ×** |
| 14 d; 1 d where own cost > 5 | 677 (70 %) | 25 TB, 3.92 × | 106 (18 %) | 55 TB, 3.42 × |
| 14 d; 7 d where own cost > 7 | 567 (50 %) | 153 TB, 8.57 × | 48 (9 %) | 180 TB, 4.39 × |

**For the paper.**
- **A per-pool window lets an operator keep the detection delay (14 d) for quiet data at close to the cost of a short window.**
  - With X = 7, the fleet costs 4.6 × (`warm`) to 3.6 × (`upper`), against 13.2 × to 5.3 × for 14 days everywhere.
  - The pools that keep 14 days hold 50 % (`warm`) to 91 % (`upper`) of the live data.
- **The bracket is wide, and it decides how much per-pool windows matter.**
  - In `warm`, 14 days everywhere costs nearly twice B3's floor. Shortening the heavy half is what makes ReplicaVault the cheaper choice.
  - In `upper`, 14 days everywhere already costs 5.3 ×, below B3's floor of 7 ×. Only 48 pools, 9 % of capacity, cross X = 7, and they hold 79 % of the 14-day vault.
  - In both modes, a few pools hold most of the vault.
- **The price is stated plainly:** the heavy-churn pools are then protected for 1 day only. An attack on them detected later is lost.
- **X = 7 is B3's floor,** the cost of a second cluster as built, so no pool that keeps 14 days pays more than that floor. Some heavy pools exceed it even at 1 d (volume 225: 7.6 × in `warm`).
- **Sizing rule:** read each pool's retained bytes per day from RC §9's counters, and set the pool's window to the longest that fits its capacity budget.

---

## 6. Dynamic windows

**Recommendation: dynamic windows do not pay off for the system as built (per-pool counters).** The system uses per-pool fixed windows (§5). Rule (b) with per-image counters is reported as a simulation result, and per-image counters as future work.

### 6.1 Rules evaluated

`MODEL.md` §10; Alibaba; pools of 1, 10 and 50 volumes; 1,000 attacks per kind; detection at 4 d (Sophos, *2025 Active Adversary Report*, ransomware median) and 14 d (Mandiant, *M-Trends 2026*, global median for 2025).

- **(a) Thresholds** on the destroyed fraction over 7 or 30 days, each crossing doubling the window (P5 §4.6; RC §9). **Dominated by fixed windows.**
  - Normal Alibaba traffic alone retains several times the live data per week. The median volume's peak 7-day fraction is 215 % in `warm`.
  - So the rule extends 50–100 % of pools without an attack.
  - Its best point (`upper`, N = 1) saves 13 % against a fixed 14-day window.
- **(b) Relative to the pool's own history.** The window jumps to 14 d when the last w hours' destruction exceeds k × the pool's trailing median over L days (floor 0.1 % of live).
- **(b′) By kind.**
  - A delete signal over 7 days, against θ of live.
  - Optionally plus rule (b) on overwrites.

### 6.2 The recommended parameter set, as a simulation result

**These are whole-volume figures with 60-min epochs. They do not describe the dynamic build; §6.4 does.**

Rule (b), per image: base window 1 h, k = 30, w = 1 h, L = 7 d (L = 3 d gives the same results).

| Pools of 1 volume (per-image counters) | `warm` | `upper` |
|---|---|---|
| catch, full encryption | 0.82 | 0.98 |
| catch, image deletion | 0.80 | 0.99 |
| catch, intermittent 10 % | 0.24 | 0.92 |
| catch, drip 0.5–10 %/day | 0.09 | 0.04 |
| pools extended without an attack | 8.9 % | 7.5 % |
| extensions per pool per 30 days | 0.11 | 0.09 |
| fleet vault (share of fixed 14 d) | 33 TB (12 %) | 31 TB (10 %) |

- Catch rates are the same at d = 4 d and d = 14 d: the rule jumps straight to the 14-day cap at the trigger.
- With a 1-day base, the vault rises to 16–18 %, and drips are caught 11–15 % of the time, from the base window alone.

**Dilution, in the same configuration:**

| Pool size | Full encryption caught (`warm` / `upper`) | Pools extended without an attack |
|---|---|---|
| 1 | 0.82 / 0.98 | 8.9 % / 7.5 % |
| 10 | 0.16 / 0.64 | 7.0 % / 3.0 % |
| 50 | 0.02 / 0.07 | 0 % / 0 % |

At N = 10 in `warm`, the catch rate is about the false-extension share: those catches are mostly pools that were extended anyway, not detections. In `upper`, some detection survives at N = 10 (0.64 at 3 % false extensions).

**Rule (b′):**
- Image deletion is caught every time at N = 1, and 58 / 32 / 20 % at N = 10 for θ = 1 / 5 / 20 % (`warm`).
- **Its zero false extensions on Alibaba hold only because the trace has no deletes.** By known sizes, four of the seven IBM study buckets delete more than 20 % of their live data within 7 days (058 72 %, 002 6.4 ×, 052 9.0 ×, 045 67 ×); with imputed sizes, all seven do. So on object pools, a delete signal would extend most pools.

**Paragraph for the paper:** replaced by the one in §6.4.

### 6.3 Future work: per-image counters (sketch, not built)

- RC §9 hook 3 keeps durable per-pool deletion counters per vault hour and kind, in `rvctl_counters`.
- Per-image counters would key the same counts by object-name prefix as well. For RBD this is the image's data prefix, `rbd_data.<image id>`.
- They would be stored as additional omap keys in the meta collection, with no change to the on-disk format of existing records.
- Rule (b) then reads a per-image series in place of the pool's. The extension can still be applied per pool (all images of the attacked image's pool), or per image if the window policy is extended to prefixes.
- **Cost:** one omap key per (image, hour, kind) with destruction on each retaining OSD. **Not modeled:** the counter's own metadata cost.

### 6.4 Rule (b) as the dynamic build runs it (S5b, 2026-12-22)

**Setup** (`MODEL.md` §13). 10-min epochs, k = 30, w = 1 h, L = 3 d, floor 0.1 %, base window 1 h, incident window 14 d, eligibility after one full L. Each OSD judges only its own share of an image: the objects whose primary or retainer it is. 997 images, hashed onto 8 or 100 OSDs. **Caught** means that every attacked object is extended on at least one holder. The expectations were committed before any code existed (`results/s5b/EXPECTATIONS.md`, `05d6af33`).

**One image attacked, no cap** (`warm` / `upper`):

| | whole volume, 60 min | whole volume, 10 min | 8 OSDs, 10 min | 100 OSDs, 10 min |
|---|---|---|---|---|
| **full encryption: caught** | 0.78 / 0.99 | 0.73 / 0.99 | **0.66 / 0.99** | **0.45 / 0.98** |
| partial | 0 / 0 | 0 / 0 | 0.23 / 0.00 | 0.53 / 0.01 |
| mean share of objects saved, all attacks | 0.78 / 0.99 | 0.73 / 0.99 | 0.81 / 0.99 | 0.92 / 0.99 |
| image deletion: caught | 0.78 / 0.99 | 0.73 / 0.99 | 0.65 / 0.99 | 0.44 / 0.98 |
| intermittent 10 %: caught | 0.21 / 0.91 | 0.19 / 0.90 | 0.18 / 0.90 | 0.16 / 0.75 |
| intermittent 10 %: partial | 0 / 0 | 0 / 0 | 0.22 / 0.01 | 0.78 / 0.22 |
| drip 10 %/day, found at 14 d: caught | 0.06 / 0.02 | 0.05 / 0.02 | 0.05 / 0.02 | 0.05 / 0.01 |
| drip 10 %/day: partial | 0.05 / 0.01 | 0.04 / 0.01 | 0.28 / 0.01 | 0.87 / 0.41 |

**False extensions and cost, no attack:**

| | whole volume, 60 min | whole volume, 10 min | 8 OSDs, 10 min | 100 OSDs, 10 min |
|---|---|---|---|---|
| **images extended on any OSD** | 8.8 % / 7.5 % | 8.4 % / 7.6 % | **28 % / 8.6 %** | **72 % / 21 %** |
| images with every object extended | 8.8 % / 7.5 % | 8.4 % / 7.6 % | 8.2 % / 7.5 % | 5.2 % / 2.6 % |
| **share of its images an OSD extends** | — | — | 13.5 % / 7.9 % | 50 % / 8.2 % |
| triggers per OSD per 30 days | — | — | 167 / 98 | 599 / 103 |
| **vault, both copies** | 34.8 / 30.6 TB | 36.6 / 32.4 TB | 36.7 / 32.5 TB | 45.4 / 33.6 TB |
| share of a fixed 14-day window | 12.4 % / 10.4 % | 11.6 % / 9.8 % | 11.6 % / 9.8 % | 14.4 % / 10.1 % |

- **The size of an OSD's share decides the result, not the epoch.** 10-min epochs cost at most 5 points of catch rate. Splitting the image costs up to 29 more.
  - With 100 OSDs, the median share is 25 MiB in `warm` and 1 GiB in `upper`.
  - The floor lets a quiet share trigger at 3 % of itself. For 25 MiB that is less than 1 MiB in an hour. The median false trigger in `warm` was a burst of 3 MiB.
  - Shares under 16 MiB are extended 67 % of the time, those of 1 GiB or more 16–18 % (`results/s5b/why.json`).
- **`warm` and `upper` bracket the truth, and here the bracket is wide.** `warm` knows only the blocks written since the trace began, so it makes images too small. `upper` takes every image as full.
- **Partial catches save most of the image.** With 100 OSDs in `warm`, a partly caught full encryption keeps 91 % of its objects on average. But an image with 9 % of its objects missing is not restored.
- **The vault barely grows,** because each false trigger extends only one small share.
- A second placement seed gives every catch rate within 0.02, partial rates within 0.03 and false extensions per image within 1 point.

**All images attacked at once, full encryption: share of images caught** (`warm` / `upper`, mean of ten attack times in days 8–17, with the false triggers since day 8 in place):

| Cap per OSD | 8 OSDs: at once | over 6 h | over 24 h | 100 OSDs: at once | over 6 h | over 24 h |
|---|---|---|---|---|---|---|
| **none** | 0.66 / 0.99 | 0.22 / 0.95 | 0.12 / 0.76 | 0.45 / 0.98 | 0.16 / 0.87 | 0.07 / 0.15 |
| 100 % of the OSD's live share | 0.65 / 0.99 | 0.22 / 0.47 | 0.12 / 0.76 | 0.44 / 0.98 | 0.06 / 0.41 | 0.05 / 0.15 |
| 50 % | 0.33 / 0.99 | 0.00 / 0 | 0.00 / 0 | 0.09 / 0.98 | 0 / 0 | 0.00 / 0 |
| 10 % | 0 / 0.79 | 0 / 0 | 0 / 0 | 0 / 0.60 | 0 / 0 | 0 / 0 |
| 200 GB (the design's example) | 0 / 0 | 0 / 0 | 0 / 0 | 0.12 / 0.30 | 0.00 / 0 | 0.00 / 0 |

"Live share" is the live data in the PGs where the OSD is primary or retainer. 0.00 is a rounded non-zero value; 0 is exactly zero.

- **Without a cap, an attack on every image is caught as often as an attack on one,** since each image is judged alone. Spreading it out helps the attacker: over 24 h an image loses 4.2 % an hour, just above the 3 % floor.
- **A cap below the size of the data gives up on this attack.** Once the cap is reached every open grant closes, so an attack lasting hours loses the end of every image. With a 50 % cap, no image is caught whole in `upper` over 6 h, though 42 % of the bytes are saved.
- **An attack within one evaluation overshoots the cap,** because everything that fires together is granted its backlog: up to 19 × the cap (`upper`, 100 OSDs, 200 GB).
- **False triggers alone use up a small cap, and then the mode protects nothing new.**
  - 200 GB on 8 OSDs: every OSD reaches it within 10 hours of the first triggers being allowed. After that an attack on a **single** image is never caught (0 in both modes).
  - 200 GB on 100 OSDs: about a week. Averaged over the ten attack times, single-image catches fall from 0.45 to 0.26 (`warm`) and from 0.98 to 0.79 (`upper`).
  - Triggers are never reset here. An operator who clears false ones would get some of this back.
- **The build's cap counts data that is already gone.** A trigger counts its image's whole last 3 days (L) toward the cap (`Triggers::granted_bytes`), but with a 1 h base window nearly all of it has been released. Counting only the last 2 hours instead:
  - cap at 100 %, attack over 6 h: 0.47 → 0.95 (8 OSDs, `upper`) and 0.41 → 0.87 (100 OSDs, `upper`), the same as without a cap;
  - 200 GB, 100 OSDs, one image: 0.26 → 0.34 (`warm`), 0.79 → 0.98 (`upper`);
  - 200 GB on 8 OSDs still fills within 1.5 days. That cap is simply too small.

**Expected and found.** Numbers as committed, `warm` / `upper`:

| | Expected | Found | |
|---|---|---|---|
| E1: 10-min epochs lower the catch rate | 0.82 → 0.72 / 0.98 → 0.96 | 0.78 → 0.73 / 0.99 → 0.99 | direction right in `warm`; no effect in `upper` |
| E2: deletion = full encryption, within 0.01 | equal | within 0.012 | about right; the draws differ |
| E3: shares lower "caught", 100 OSDs | 0.60 / 0.92 | 0.45 / 0.98 | direction right; worse in `warm`, better in `upper` |
| partial, 100 OSDs | 0.25 / 0.06 | 0.53 / 0.01 | **missed** |
| E4: images extended on any OSD, 100 OSDs | 60 % / 30 % | 72 % / 21 % | direction right |
| shares extended, 100 OSDs | 15 % / 8 % | 50 % / 8 % | **missed in `warm`** |
| E5: vault, 100 OSDs | 17 % / 13 % | 14 % / 10 % | right; lower than expected |
| E6: drip 10 % caught, 100 OSDs | 0.25 / 0.05 | 0.05 / 0.01 | **missed**: small images are saved in part, not whole |
| E7: all at once over 6 h, 100 OSDs, no cap | 0.45 / 0.85 | 0.16 / 0.87 | **missed in `warm`** |
| E7: over 24 h, 100 OSDs, no cap | 0.30 / 0.70 | 0.07 / 0.15 | **missed**, much worse |
| E8: 10 % cap, over 6 h and 24 h | < 0.05 | 0 | right |
| E9: 200 GB fills from false triggers | 2 days (8 OSDs), a week (100) | 10 hours, a week | right; faster on 8 OSDs |

**Checks:** 1 to 3 hold: all 997 volumes equal `blksim`, and the 60-min whole-volume results are within 0.03 of S5's. Check 4 asked for exact equality and is off by one image of about 825 in 3 of 40 cases, from rounding on shares that sit exactly on the threshold.

**What follows, by the criteria committed beforehand:**
- **The 60-min figures (82–98 % caught, 8–9 % extended) must not be quoted for the build.** False extensions exceed 25 % in `warm`. That includes the text in `DYN_REPORT.md` §7 (branch `dyn`).
- **The design's example cap of 200 GB defeats the mode.** A cap has to be about the OSD's primary and retainer live data to leave most of the protection intact, and the accounting should count only what is still held. Even then, `warm` on 100 OSDs drops from 0.16 to 0.12 for an attack over 6 h.

**Not modeled:** snapshots, discards, moved PGs, trigger resets, and attacks timed around bucket boundaries. All 997 volumes share one pool. An absolute minimum for the floor would suppress the 3 MiB triggers, at the price of missing attacks on small shares; it was tried in §6.5.

**Paragraph for the paper.** *In simulation over the Alibaba traces, with each OSD judging only its own share of an image, the rule saves every object of a fully encrypted image in 66–99 % of attacks on 8 OSDs and 45–98 % on 100. The range reflects how full the images are assumed to be. The vault stays at 10–14 % of a fixed 14-day window's. Between 9 % and 72 % of images that are never attacked are extended on at least one OSD: the smaller an OSD's share of an image, the more often ordinary bursts trigger it. Slow destruction is not caught. A capacity cap smaller than the protected data gives up protection against an attack on the whole pool.*

### 6.5 A minimum trigger size, and the cap as changed (S5c, 2026-12-23)

Model: `MODEL.md` §13.9–13.10. Expectations were committed first (`results/s5c/EXPECTATIONS.md`, `f37318d8`). With no minimum, the changed script gives S5b's numbers exactly.

**The rule stays as it is.** A minimum of F bytes per hour and share removes many false triggers, but the criterion set beforehand allowed a loss of at most 0.02 on full encryption, and the better variant loses 0.024 in `warm`. It also gives up much of the intermittent and slower attacks.
- **plain:** a share triggers only from F bytes on;
- **half:** from the smaller of F and half of the share's live bytes.

One image attacked, no cap (`warm` / `upper`):

| 100 OSDs | none | plain, 64 MiB | half, 16 MiB | half, 64 MiB | half, 256 MiB |
|---|---|---|---|---|---|
| full encryption: caught | 0.446 / 0.983 | 0.182 / 0.983 | 0.422 / 0.983 | 0.421 / 0.983 | 0.421 / 0.983 |
| intermittent 10 %: caught | 0.16 / 0.75 | 0.03 / 0.40 | 0.05 / 0.75 | 0.03 / 0.40 | 0.02 / 0.14 |
| images extended on any OSD | 72 % / 21 % | 5 % / 12 % | 65 % / 21 % | 56 % / 12 % | 54 % / 2 % |
| shares extended | 50 % / 8 % | 3 % / 4 % | 24 % / 8 % | 20 % / 4 % | 19 % / 1 % |
| vault, share of a fixed 14 d | 14 % / 10 % | 11 % / 10 % | 13 % / 10 % | 12 % / 10 % | 11 % / 9 % |

| 8 OSDs | none | plain, 64 MiB | half, 16 MiB | half, 64 MiB | half, 256 MiB |
|---|---|---|---|---|---|
| full encryption: caught | 0.658 / 0.988 | 0.470 / 0.988 | 0.658 / 0.988 | 0.658 / 0.988 | 0.658 / 0.988 |
| intermittent 10 %: caught | 0.18 / 0.90 | 0.08 / 0.90 | 0.14 / 0.90 | 0.09 / 0.90 | 0.07 / 0.90 |
| images extended on any OSD | 28 % / 9 % | 7 % / 9 % | 13 % / 9 % | 9 % / 9 % | 7 % / 9 % |

- **On 8 OSDs the half variant would be a good trade for full encryption:** at 16 MiB it loses nothing there and halves the images falsely extended in `warm`. The criterion was set on 100 OSDs, where shares are small.
- **Attacks on all images over hours suffer more.** Full encryption over 6 h, 100 OSDs, no cap: 0.163 → 0.057 / 0.874 → 0.836 with half, 64 MiB. A small share rarely loses half within one hour.

**The cap as changed** (`dyn/0006`, branch `dyn`: it counts what the vault still held, here 3 hourly buckets instead of 72). No minimum, all images at once, full encryption, caught (`warm` / `upper`):

| Cap per OSD | | at once | over 6 h | over 24 h | one image alone |
|---|---|---|---|---|---|
| 100 % of live, 100 OSDs | before | 0.44 / 0.98 | 0.06 / 0.41 | 0.05 / 0.15 | 0.45 / 0.98 |
| | **changed** | 0.44 / 0.98 | **0.12 / 0.87** | 0.07 / 0.15 | 0.45 / 0.98 |
| 100 % of live, 8 OSDs | before | 0.65 / 0.99 | 0.22 / 0.47 | 0.12 / 0.76 | 0.66 / 0.99 |
| | **changed** | 0.65 / 0.99 | 0.22 / **0.95** | 0.12 / 0.76 | 0.66 / 0.99 |
| 200 GB, 100 OSDs | before | 0.12 / 0.30 | 0.00 / 0 | 0.00 / 0 | 0.26 / 0.79 |
| | **changed** | 0.21 / 0.60 | 0.00 / 0 | 0.02 / 0 | 0.34 / 0.98 |
| 200 GB, 8 OSDs | before | 0 / 0 | 0 / 0 | 0 / 0 | 0 / 0 |
| | **changed** | 0.00 / 0.00 | 0 / 0 | 0 / 0 | 0.06 / 0.10 |

- **With a cap at the OSD's live data, the changed accounting catches as much as no cap,** except in `warm` on 100 OSDs (0.12 against 0.16 over 6 h).
- **200 GB stays too small** on 8 OSDs, whatever is counted.

**Expected and found:** the direction was right for F1 to F3 and F6 (3 buckets instead of 2 changes no catch by more than 0.002). Misses: the plain variant keeps more full encryption than expected on 100 OSDs in `warm` (0.18, not 0.10); the half variant leaves more images extended there (56 %, not 45 %) and loses 0.024, not under 0.02; F4 held only nearly (images extended 20.9 % → 20.7 %); and in `upper`, the loss over 6 h on 100 OSDs is 0.04, not "nearly the same".

---

## 7. Expected directions (`MODEL.md` §8, fixed before running)

Outputs: `sim/results/s3/directions-*.txt`, from `sim/scripts/check_directions.py`.

| # | Prediction | Outcome |
|---|---|---|
| 1 | B1 history = 3/2 × RV at I = E, H = T + E (by construction) | **Held, exactly** (1.500000000000 at all 12 matched points) |
| 2 | Asymmetric/symmetric ≈ 62.5 % | **Held:** 0.623–0.628 |
| 3 | B3 ≥ 7 × as built (5 × ideal); RV < B3 at every T ≤ 7 d | **Held,** but the stated reason was wrong: vault ≤ live does not hold (5.8 × at T = 7 d). RV still wins, because B3's history grows with the same overwrites |
| 4 | RV and B1 overwrite RP uniform on [0, E); B3 ≥ B1 plus lag | **Held** |
| 5 | Bytes non-increasing in E; records ≈ 1/E; at T = 1 h, vault grows with E for E ≥ 6 h | **Partly held:** records fall × 7.6 from 1 to 60 min, not × 60 (most objects are idle in most short epochs) |
| 6 | Lost legitimate bytes: B3 ≥ RV at E = I | **Held** |
| 7 | Top 10 % of volumes hold ≥ 50 % of history | **Held:** 92 % (Alibaba), 77 % (Tencent) |
| 8 | B3's primary-side snapshots are non-zero, below B1 | **Held** |
| 9 | Objects: `rgw` costs RV less than `rados` | **Failed** for IBM 058 and 083 (19.5 TB against 14.5 TB of vault for 058 at T = 1 d). RGW sends each replaced version's tails to GC, and ReplicaVault retains each one, once per PUT. Confirmed in the source (`MODEL.md` §11) |

Tencent's "failures" of directions 2 and 8 at T ≥ 7 d are outside the trace's range (9 days; nothing expires before the end). Tencent is used for T ≤ 1 d only.

---

## 8. Limits of every number

- **Validation covers retained bytes and records only** (§3): one volume, 3 h, every block pre-filled. Release and steady-state vault size are not validated.
- **Metadata is excluded.** m_rec = 0, so ReplicaVault's costs are data bytes only. At E = 1 min and T = 14 d, Alibaba holds about 900 M live records: at S6's rough upper figure of 9 KB per record (§3), that would be about 8 TB, against a vault of hundreds of TB. Small records may cost less: S6's had 21 extents on average. RocksDB amplification is unknown.
- **The pre-trace state is unknown:** every block-trace cost is bracketed by `lower` and `upper`. The two can differ by 2 × (Alibaba RV: 8.6 against 4.1). `warm` is a convention, not a measurement.
- **Two block traces from two providers,** 2018 and 2020, with no discards. Image deletes and discards appear only as injected attacks. Their rates in production are unknown, and they decide rule (b′)'s false extensions.
- **Trace lengths.**
  - Alibaba is 31 days. A 14-day window is in steady state for only 9–10 days of it.
  - Tencent (9 days) supports T ≤ 1 d only.
  - IBM (7 days) supports no steady state for T ≥ 7 d; its S4 windows past 7 d extrapolate.
- **Object traces** contain only successful requests:
  - a miss is unobservable, so S4(a) is a model;
  - live bytes are a lower bound, so the cost ratios are upper bounds;
  - 37 % of deletes are of unsized keys: the known-size numbers are lower bounds, and imputed sizes are given beside them.
- **Attacks are synthetic** (S5): six shapes, injected uniformly at random. Real attackers may pace below any relative trigger, as the drips show.
- **Detection delays** are medians of two vendor reports. Half of real incidents are detected later.
- **Not modeled:** B3's per-image rbd-mirror concurrency (B3 sync lag may be understated) and CRUSH (per-OSD peaks are approximate).
- **Per-pool windows (§5)** treat each volume as a pool and use the trace's own month to size windows. A real operator sizes from past counters, so the costs are those of a perfect forecast.

---

## 9. Reproducing

**Tools.** C++ tools in `sim/tools/`, built with `-O3`:
- `ibmstat` and `blkstat`: S1 statistics;
- `blksplit`: per-volume split;
- `blksim`: per-volume period counts;
- `objsim`: object traces.

**Post-processing and figures.** In `sim/scripts/`:
- `blkpost.py` and `objpost.py`: systems, windows and incidents;
- `s3_series.py`, `s3_pervol.py`, `check_directions.py`;
- `s5_dynamic.py`;
- `s7_perpool.py`;
- `plots/fig_*.py`.

**Tests.** In `sim/tests/` (brute-force references), all passing.

**Run times on node0**, 40 threads:
- Alibaba: split 2 h 12 min, `blksim` 9 min, `blkpost` 3–7 min per mode, S5 about 6–11 min per mode.
- Tencent: split 3 h 26 min, `blksim` 1 h 22 min.

---

## Appendix A. A v2 candidate: the young-object rule (not in the main results)

**The rule (Vlad, 2026-12-13):** a delete, or an RGW tail removal, of an object created within the current epoch is not retained. This matches the overwrite rule, which keeps only epoch-start state (OW §1.1).

**Code and outputs:**
- `objsim` now writes extra per-epoch series (`yd_*`, `yt_*`). Every series of the main run is byte-identical: 232 files compared, and `objpost`'s JSON from the new run equals the committed one.
- Scripts: `sim/scripts/young_object.py`, `sim/scripts/young_alibaba.py`.
- Results: `sim/results/young/{ibm,alibaba}-young.json`.
- **Setup:** known sizes, symmetric windows. Cost is the trace mean.

**RGW tails, judged two ways:**
- **At the destroying request.** This needs RGW to tell the OSD.
- **At GC removal.** This is what an OSD sees by itself: a RADOS object created and removed within one epoch. GC removes tails 2–3 h after the request (MODEL §11), so at E ≤ 60 min no tail is young when removed.

**IBM, cost ÷ live, T = 7 d** (T = 1 d in brackets):

| Trace, E | rados today | rados young | rgw today | rgw young, OSD (GC time) | rgw young, request time | Young share of deletes (of deleted bytes) |
|---|---|---|---|---|---|---|
| 045, 60 min | 67.9 (20.7) | 6.40 (3.95) | 66.8 (20.5) | 47.6 (15.3) | 6.34 (3.94) | 90 % (95 %) |
| 045, 10 min | 67.9 (20.7) | 18.9 (7.29) | 66.8 (20.5) | 50.9 (16.2) | 18.6 (7.25) | 76 % (76 %) |
| 045, 24 h | 67.9 (20.7) | 3.16 (3.05) | 66.8 (20.5) | 6.95 (4.08) | 3.16 (3.05) | 93 % (99.7 %) |
| 058, 60 min | 4.20 (3.21) | 3.16 (3.03) | 4.60 (3.28) | 4.58 (3.27) | 3.15 (3.03) | 94 % (90 %) |
| 058, 24 h | 4.17 (3.20) | 3.01 (3.00) | 4.60 (3.28) | 3.11 (3.02) | 3.01 (3.00) | 99.5 % (99.4 %) |
| 052, 60 min | 12.0 (5.53) | 12.0 (5.53) | 11.9 (5.50) | 11.9 (5.50) | 11.9 (5.50) | 0.1 % (0 %) |
| 052, 24 h | 12.0 (5.53) | 11.8 (5.47) | 11.9 (5.50) | 11.6 (5.44) | 11.6 (5.44) | 26 % (2.4 %) |

**Recovery point for deletes:**
- **Today's rule:** 0 for every delete.
- **Under the young-object rule:** a young delete restores to its epoch's start, where the object did not exist yet. Its recovery point is the time since that start, uniform below E. At E = 60 min, young deletes have a median of 30 min and a p95 of 56–57 min (045, 058).
- Because young deletes are 90–94 % of all deletes in 045 and 058, the p95 over *all* deletes rises from 0 to 56 min there. In 052, the p95 stays 0 for E ≤ 6 h.
- So in churn buckets, the rule gives deletes the same recovery point as overwrites (and B1 at I = E). The objects lost are the ones B1 never captures either.
- At E = 1 min, the recovery point rounds to 0 at the model's 1-minute resolution.

**Alibaba:**
- **The fleet is unchanged by construction.** The trace has no deletes or discards, and overwrites of blocks that were holes at the epoch start already retain nothing (MODEL §1.1).
- **The rule matters only for S5's injected image deletion.** The share of an image's bytes in objects created within the attack's epoch is at most the bytes first written since the epoch start. That bound, per volume and averaged over attack times, is:
  - E = 60 min: mean 0.3 %, p95 1.9 %;
  - E = 24 h: mean 6.1 %, p95 53 %, from volumes that are filling up.
- So at E = 60 min, image-deletion catch rates fall by at most a few tenths of a percent on average.

**Reading:**
- **Where deletes are of fresh objects, the rule removes nearly all of ReplicaVault's churn cost.** 045 falls from 67.9 × to 6.4 × at T = 7 d and E = 60 min; 058 falls from 4.2 × to 3.2 ×.
- **Where deletes are of old data, it changes nothing** (052, and Alibaba).
- **The price** is a non-zero delete recovery point, bounded by E, for objects that lived less than one epoch.
- **On RGW, most of the saving needs request-time knowledge.** Judged at the OSD, GC's 2-hour delay makes tails old by the time they are removed. Only head deletes are saved at E ≤ 60 min: 045 drops to 47.6 ×, not 6.3 ×.
- **One way to close the gap**, not checked in the source: RGW could remove a young version's tails inline rather than through GC.

