# ReplicaVault — trace simulator (instructions for Claude Code)

You are helping Vlad (PhD student, GSU) with **ReplicaVault**, a Ceph prototype that keeps hidden, bounded-lifetime copies of destroyed data so that an attacker with Ceph admin credentials cannot destroy it irreversibly. The paper targets USENIX FAST '28 (spring deadline expected mid-March 2027).

**This session builds a trace-driven simulator.** A separate session is running the evaluation on a CloudLab cluster at the same time; **this session never touches that cluster** (until step S6, and only with Vlad's go-ahead). The cluster can only run scaled windows of hours. The simulator answers what it can't: what retention costs, and what recovery point it buys, over weeks of real workload, against the alternatives; and how dynamic windows would behave.

Read first, from `main` (read-only for this session):
- `results/rc/RC_REPORT.md` §§7, 9 (the system as built; the hooks for dynamic windows);
- `results/ow/OW_REPORT.md` §§1–2 (overwrite retention: epoch-start records, redirect);
- `notes/eval/plan.md` and the root `CLAUDE.md` of `main` (the evaluation, especially E4 and the systems B1 and B3);
- the proposal, §§4.4, 4.6 (`docs/` or Vlad's project copy of revision 5).

---

## Setup and ground rules

1. **Work in a separate clone, on branch `sim`.** In that clone this file is the root `CLAUDE.md`. All work lives under `sim/`. Never commit to `main`; Vlad merges `sim/` later.
2. **No cluster access.** Do not log in to, or run commands against, any CloudLab node or node5. S6 (validation) needs cluster time and is scheduled by Vlad.
3. **Traces are data, not code.** Download each into its own directory outside the repository (for example `/data/traces/<name>/`). Record its URL, license, size and sha256 in `sim/TRACES.md`. Never commit raw traces to git; commit scripts and small derived results only. Respect each license (SNIA Trace Data Files Download License; Alibaba's CC-4.0); cite every trace in the results.
4. **Performance.** The Alibaba trace is large. Stream it, never load it whole. Hot loops (per-request state updates) go in C or C++ (`-O3`), or in vectorized chunked numpy; plain Python loops over billions of requests are not acceptable. Check free disk and RAM before downloading, and record them.
5. **Every claim about ReplicaVault's behavior** that the model relies on cites the report section or code it comes from. Where the model simplifies, say so in `sim/MODEL.md`.
6. **Stop at every STOP.** Write findings to `sim/LOG.md` and wait for Vlad.
7. **Git.** Small commits on `sim`; push only when Vlad says to.

---

## S1 — the traces (1 day)

1. **IBM Cloud Object Storage traces** (SNIA IOTTA, key-value section; collected 2019, 7 days per trace; from Eytan et al., "It's Time to Revisit LRU vs. FIFO", HotStorage '20).
   - Download **one small trace first**. Document its format, and **count its request types**. The question to answer before anything else: does it contain DELETE requests? Also: PUTs to keys that already exist (a PUT over an existing object destroys the old one, so it is a destruction event even without DELETE), object sizes, and ranged requests.
   - If the traces contain deletes or overwrites at a usable rate, select traces for the study: a few of different sizes and destruction rates. Record why each was chosen.
2. **Alibaba Cloud block traces** (github.com/alibaba/block-traces; 1,000 virtual disks of Alibaba's elastic block service, January 2020, 4 KiB granularity).
3. **Tencent Cloud Block Storage traces** (2018, 4,995 volumes, 9 days) if downloadable without delay; optional, as a second block source.

For each block trace, document the schema; whether it records discards (TRIM); the volume sizes; and per volume: write working set, the share of writes that overwrite a previously written block, and write volume per day. Select volumes:
- all volumes, if processing time allows;
- otherwise a stratified sample (by write volume and overwrite share), with the sampling rule stated.

Write `sim/TRACES.md` with all of this.

---

## S2 — the model (1–2 days) — **STOP after this step**

Write `sim/MODEL.md`. It defines exactly what each system retains, what it costs, and what recovery point it gives, as a function of the trace.

### ReplicaVault

**Block workloads (RBD).** A volume of size V is an RBD image of 4 MiB objects; object = LBA ÷ 4 MiB.
- **Epochs:** length E. Per object per epoch, the first write to each **previously written** 4 KiB block retains that block's old content (the record's retained bytes). A write to a block never written before fills a hole: the record notes it, but retains no data. Later writes to the same block in the same epoch retain nothing (OW_REPORT §1).
- **Records:** one per (object, epoch) touched. Count them: they are metadata cost and drive the meta collection's size.
- **Copies:** two (primary and retainer), each on its own OSD, never further replicated. Windows T1 (primary) and T2 (retainer).
- **Vault time and expiry:** a record's vault time is its epoch's end; it expires at epoch end + T (RC_REPORT §3). At time t, the vault holds every record whose expiry is later than t, on each copy with its own window.
- **Deletes and discards:** deleting an image, or a whole-object discard, retains the object's current bytes for the window, on both copies.
- **Epoch alignment:** model epochs as aligned across OSDs, and state that this is the design under question in P0. Optionally, a phase-spread parameter to show its effect on image-wide recovery points.
- **Not modeled:** failures, role changes, the chain rule (which only matters after role changes), and compression. State each.

**Object workloads (RGW or RADOS).** A DELETE retains the object's size × 2 copies for the window. A PUT over an existing key retains the old object's size × 2. A ranged write, if present, follows the block rule.

### Baselines

- **B1, in-cluster snapshots:** interval I, history H (matched to ReplicaVault's window, as in the evaluation). Copy-on-write cost: the previously written blocks overwritten in each interval. **Snapshot data is replicated by the pool, like all data** (size 3), so physical cost is × 3. State it, and cite Ceph's documentation or code for the replication of clone data.
- **B3, separately administered copy:** interval I. A full baseline copy of every volume on the second cluster (its own replication factor, a parameter; default 2), plus history snapshots kept on the secondary for H (copy-on-write deltas × that factor), plus the network transfer per interval: the blocks written since the last sync. A sync completes after transfer bytes ÷ link bandwidth (a parameter; default 10 Gb/s shared), so its source time and completion time differ.
- **B0:** no history (reference only).

### Recovery point, per incident

- ReplicaVault: deletes 0; overwrites, the time since the epoch start of the attacked epoch.
- B1: the time since the newest snapshot older than the incident.
- B3: the time since the source time of the newest **completed** sync older than the incident.

Model incidents at uniformly random times. Report distributions (median, 95th percentile, maximum), never one fixed phase.

### Expected directions, stated before running

Write them down here, so results cannot move them. For example: at the same epoch and interval, ReplicaVault's history bytes are about 2/3 of B1's (two copies against a pool replicated 3 times); B3 always pays a full second copy; ReplicaVault's overwrite recovery point is bounded by E, B3's by I plus the transfer time.

**STOP.** Wait for Vlad's approval of the model before running it on full traces.

---

## S3 — cost against recovery point (2 days)

Run the approved model on the selected traces.
- ReplicaVault epochs: 1, 5, 10, 30 min, 1 h, 6 h, 24 h. B1 and B3 intervals: 15 min, 1 h, 6 h, 24 h. Windows T: 1 h, 1 d, 7 d, 14 d; symmetric (T1 = T2) and asymmetric (T2 = T1 / 4).
- For each point: history bytes; total physical bytes, including baseline copies; peak bytes over the month; records per epoch and in total (ReplicaVault); bytes transferred per day (B3); recovery-point distribution.
- **Figure S-A:** storage cost (physical bytes ÷ live bytes) against median and 95th-percentile recovery point, every system on one plot, for the 7-day window.
- **Figure S-B:** vault size over the month for one representative volume and the fleet, symmetric against asymmetric.
- **Figure S-C:** sensitivity of ReplicaVault's cost to the epoch length (records against bytes).

Report per volume and fleet-wide (sum over volumes), and say which volumes dominate.

---

## S4 — how long must a window be? (1 day; object traces, only if they contain deletes)

For every deleted object in the IBM traces: the **time to first miss**, the time from the delete until the next request for that object, if there is one. A window longer than that catches a mistaken delete before a user notices it.
- **Figure S-D:** CDF of time to first miss, with the share of deletes never requested again.
- The share of deleted bytes held, against window length, and its capacity cost.

If the traces have no deletes, say so plainly, and do S4 with PUT-over-existing-key events instead, labelled as such.

---

## S5 — dynamic windows (2 days)

The rule to evaluate (proposal §4.6; RC_REPORT §9). A pool's windows lengthen when its **cumulative destroyed fraction** over a horizon H_d (for example 7 or 30 days) crosses thresholds (for example 5 %, 20 %, 50 %). Each crossing doubles the windows, up to a cap. Windows **never shorten automatically**. The base window is the floor. Make the thresholds, horizon and cap parameters.

- **Pools:** group volumes into pools of N (for example 1, 10 and 50), so the dilution of one image's attack inside a large pool is visible.
- **Injected attacks**, at random times, on random volumes:
  - full encryption of a volume (all blocks overwritten within minutes);
  - intermittent encryption (10 % of each 1 MiB);
  - slow drip: X % of a volume destroyed per day, for X below and above the first threshold;
  - mass delete (object traces).
- **Metrics:**
  - catch rate: the share of attacked data still held at a modeled detection time (4 days and 14 days, the medians from Sophos's ransomware cases and Mandiant's M-Trends; cite them);
  - false extensions: extensions on pools with no injected attack, per pool per month;
  - the capacity cost of extensions.
- Compare: fixed windows (base); dynamic with each parameter set; fixed windows at the cap length (an upper bound).
- **Figure S-E:** catch rate against capacity, for fixed and dynamic windows.

---

## S6 — validation against the cluster (half a day of cluster time) — **STOP before it**

A simulator is credible only if it matches the real system. **Stop and ask Vlad to schedule cluster time.** The evaluation session owns the cluster, so this step is coordinated through him. Then:
- replay a 2–4 hour slice of one Alibaba volume on an RBD image on the rc build (fio's iolog replay, or a small librbd replayer), with a short epoch;
- measure vault bytes and record counts from the disk scan;
- simulate the same slice;
- report the difference. Agreement within 10 % is the target. If it doesn't agree, find out why and fix the model, not the measurement.

---

## S7 — report (half a day)

Write `sim/SIM_REPORT.md`:
- the traces used, with citations and licenses;
- the model, its simplifications, and the S6 validation;
- each figure (in `sim/figures/`, PDF, two-column size, colorblind-safe palette, no titles inside figures, axes with units), with a draft caption and a paragraph the paper can use;
- the expected directions, and which held;
- for dynamic windows, a recommended parameter set with its catch rate, false-extension rate and capacity cost, or a plain statement that dynamic windows don't pay off;
- the limits of every number, stated plainly.

---

## Out of scope

- Any change to the Ceph code, or to the evaluation's scripts.
- Failures, role changes and repair in the model (the cluster evaluation covers them).
- Access-pattern-driven windows: the attacker controls access patterns (proposal §4.6), so they are not evaluated as a shortening rule.