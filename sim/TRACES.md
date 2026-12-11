# Traces for the simulator (S1)

Date: 2026-12-10. Status: **no trace downloaded yet.** All three sources need a step only Vlad can take (§0). Formats, tools, selection rules and the open questions are ready, so each statistic below is one command once the data is here.

## 0. What blocks S1, and what Vlad needs to do

| Trace | Blocker | What I need |
|---|---|---|
| IBM Cloud Object Storage (SNIA IOTTA, key-value set 36305) | `iotta.snia.org` and `server2.iotta.snia.org` now serve a JavaScript proof-of-work bot challenge ("Verifying You Are Human"). I don't get around anti-bot checks | Accept the SNIA license in a browser and download **one small trace first** (the smallest file in the listing), then copy it to `/data/traces/ibm-cos/` on this host. Once its census answers the delete question (§1.4), the set chosen in §1.5, or all of it if it's small enough |
| Alibaba block traces 2020 | The download link is given only after a survey (`yida.alibaba-inc.com/o/alibaba_block_traces_2020_survey`), which asks for the requester's details | Fill in the survey and paste me the OSS link. I `wget` the 181 GB tarball into `/data/traces/alibaba/` and check its MD5 against the README's |
| Tencent CBS (SNIA IOTTA, set 27917) | Same IOTTA challenge | Optional. Only if you want a second block source: download it in a browser (no rush) |

**Where the data goes.** This host is `node0.vlad777-331255` (CloudLab Wisconsin, c220g2), a separate experiment from the eval cluster (`vlad777-330408`). It is not one of the evaluation's nodes, and nothing here talks to them. I formatted its two empty disks (no partition table or signature, checked with `blkid` and `wipefs -n`):
- `/dev/sdb`, 1.1 TB HDD, ext4, at `/data` (raw traces, under `/data/traces/<name>/`);
- `/dev/sdc`, 447 GB SSD, ext4, at `/data/fast` (derived per-volume binaries, tool builds).

**These disks vanish with the experiment.** The raw traces aren't in git (rule 3), so a new experiment means downloading again. Derived results small enough to commit go under `sim/`.

**Resources (rule 4), 2026-12-10:**

| Resource | Value |
|---|---|
| CPU | 2 × Xeon E5-2660 v3, 40 threads |
| RAM | 157 GiB, 153 free; 8 GiB swap |
| `/` | 64 GB, 55 GB free |
| `/data` | 1.1 TB free |
| `/data/fast` | 417 GB free |

The Alibaba tarball (181 GB gz, 751 GB raw) fits on `/data` compressed. It is streamed from the tarball, never extracted whole.

## 1. IBM Cloud Object Storage traces

### 1.1 Source

| Item | Value |
|---|---|
| URL | http://iotta.snia.org/traces/key-value/36305 |
| License | SNIA Trace Data Files Download License |
| Collected | 2019, about 7 days per trace, from IBM Cloud Object Storage |
| Cite | O. Eytan, D. Harnik, E. Ofer, R. Friedman, R. Kat, "It's Time to Revisit LRU vs. FIFO", HotStorage '20; and the SNIA IOTTA trace set |
| Size, sha256 | not known until downloaded (§3) |

### 1.1a Downloaded (2026-12-10, by Vlad, through the browser)

| File | Size | SHA-1 (IOTTA's checksum) | sha256 |
|---|---|---|---|
| `IBMObjectStoreTrace002Part0.tgz` | 3,966,777 B (21.0 MB raw) | `3b45b8acfd4b4cafbd3564b88b679a7ce13a6345` | `1919170d9b5efcdced45c6e0b006d16631ff8dd8f7eaf5bdee16e7906cf65b74` |
| `IBMObjectStoreTrace004Part0.tgz` | 178,736,219 B (711.5 MB raw) | `53f60c3521aa774a849cbc70c791011ea17b27b0` | `521b5dc291f60a5866ec799cff6bb7e1d18e038b245249f95eb2a58270859b0b` |
| `IBMObjectStoreTrace001Part0.tgz` | 27,925,643 B (81.0 MB raw) | `4f93859f55fa170420251d193d48a240abb45c50` | `1f600e8c3ba21ab3dbd1c11ee8ce8eea5c7b7df5cbf804bd5d64655e3d543389` |
| `README.txt` | 2,519 B | | |

All are in `/data/traces/ibm-cos/`. The SHA-1 values are computed here; they have not yet been compared with IOTTA's published SHA-1s.

**The README confirms the format of §1.2.** In particular:
- the set is 98 traces, 1.6 billion requests, 342 million unique objects and about 88 GB;
- each trace is one bucket, over the same week of 2019;
- the request types are GET, PUT, HEAD and DELETE;
- **only successful requests (HTTP 200) are listed;**
- timestamps are ms from the start of collection.

### 1.2 Format (confirmed by the README, 2026-12-10)

`<timestamp_ms> REST.<METHOD>.OBJECT <object_id> [<size>] [<first_byte> <last_byte>]`, space-separated. Source: a third-party reader, `github.com/ds2-lab/infinibench`, `simulator/readers/ibm_object_store_reader.go`. That reader:
- parses ms timestamps;
- matches `^REST\.([A-Z]+)\.OBJECT$`;
- treats a range on any method other than GET as an error.

Whether DELETE lines carry a size is not known.

### 1.3 Tool

`sim/tools/ibmstat.cc` (`g++ -O3`, streaming, one hash per key). It reports:
- lines per method, with a size, with a range, and ranged non-GETs;
- **DELETEs** of keys known to exist (seen in a PUT or COPY, or in a GET or HEAD with a size), of unknown keys, and of already-deleted keys, plus the bytes destroyed;
- **PUTs over an existing key**, and the bytes they destroy;
- the PUT size histogram;
- the time from each DELETE to the next request for the same key (S4), and the deletes never requested again.

Malformed lines are counted and echoed, never dropped silently. It was checked on a hand-made input with known answers.

### 1.4 Questions for the first trace, in order

1. **Does it contain DELETE requests**, and at what rate (per hour, and as a share of PUTs)?
2. PUTs to keys that already exist: their count and bytes.
3. Object sizes.
4. Ranged requests: GET only, or ranged writes too (multipart, ranged PUT)?
5. The DELETEs of keys never seen before: an object that existed before the trace starts is known only once it is accessed, so destroyed bytes are a lower bound.

### 1.4a Census of the first traces (`ibmstat`, 2026-12-10)

**Trace 001**, the first downloaded on this host, with IOTTA's per-trace script made for its IP. The scripts are kept in `/data/traces/ibm-cos/scripts/` and never in git, since they carry a session cookie. Its census:
- 1,577,730 requests over 168.4 h, 1,085,293 keys;
- 468,959 GETs (all ranged), 479,438 HEADs and 629,333 PUTs (50.1 GB);
- **0 DELETEs**;
- 5 PUTs over an existing key (358 KB destroyed).

| | 002 | 004 |
|---|---|---|
| Requests | 376,495 | 9,924,707 |
| Span | 168.4 h | 167.2 h |
| Keys | 415 | 36,227 |
| GET | 376,250 (all ranged) | 9,900,394 (all ranged) |
| PUT | 126 (476 MB) | 24,313 (18.9 GB) |
| HEAD | 0 | 0 |
| **DELETE** | **119** | **0** |
| DELETEs of keys known to exist | 97 (408 MB destroyed) | – |
| DELETEs of keys first seen at the delete | 22 (size unknown) | – |
| **PUT over an existing key** | **14** (16 KB destroyed) | **2** (27 MB) |
| Ranges on non-GET requests | 0 | 0 |
| Deletes later requested again | 0 of 119 | – |
| PUT sizes | 4 B to 4 MiB; 91 of 126 at about 4 MiB | 4 KiB to 8 MiB, spread over the whole range |

**Answers to §1.4:**
1. **Deletes exist, but the rate varies between traces.**
   - 002 deletes nearly everything it writes: 119 deletes against 126 PUTs, and 408 MB destroyed against 476 MB written.
   - 004 has no delete at all, and almost no overwrite.
   - Choosing the study traces therefore needs the census of the whole set.
2. **PUT over an existing key is rare** in both: 14 and 2.
3. **Object sizes:** from bytes to 8 MiB; the large ones are at most a few RADOS objects.
4. **Ranges appear on GETs only.** The `ranged writes` rule of the model is moot for these two traces.
5. **The 22 DELETEs of unseen keys in 002** destroy bytes the trace cannot size, so destroyed bytes are a lower bound (§2.3 of `MODEL.md`).

**For S4:** 0 of 002's 119 deletes was followed by a request for the same key within the trace. That is expected in a log of successful requests only: a GET of a deleted key fails, and failures are not listed. **So "time to first miss" cannot be measured from these traces.** The README says only status-200 requests are kept, so a miss never appears. S4 needs another definition; options are in `LOG.md`.

### 1.4b Census of all 98 traces (2026-12-10)

**Download.** All 110 files (98 traces, four of them split into parts, 29.8 GB compressed, 28 GB on disk):
- fetched on this host with the cookie of IOTTA's per-trace script for trace 001, reused for the other trace ids, with Vlad's approval (option A);
- tested first: id 36314 returned trace 002, byte-identical (SHA-1 `3b45b8…`) to Vlad's browser download;
- ids are 36308 + 3 × n, mapped to file names and sizes from the response headers (`/data/traces/ibm-cos/scripts/ibm-ids.txt`);
- every file arrived at the size the server reported.

IOTTA's published SHA-1s are not compared yet: the listing is behind the browser check. Vlad can copy a few from the "SHA-1 Checksum" action.

**Census:**
- `sim/scripts/ibm-census.sh`, which runs `ibmstat` on each trace with its parts concatenated in order;
- 5 min 16 s on 16 processes;
- table in `sim/data/ibm-cos/census.tsv`, one row per trace.

| Fleet total | Value |
|---|---|
| Requests | 1,698,715,759 (README: about 1.6 billion) |
| Malformed lines | 0 |
| HEAD / GET / PUT / DELETE / COPY | 987.5 M / 418.0 M / 117.1 M / **149.3 M** / 26.8 M |
| Traces with any destruction | **68 of 98** (DELETE or PUT/COPY over an existing key) |
| Traces with ≥ 1,000 DELETEs | 36 |
| Traces with ≥ 1,000 PUT/COPY over an existing key | 24 |
| PUT/COPY over an existing key | 6.6 M |
| Destroyed bytes, known sizes | 104.2 TB: deletes 76.0 TB, overwrites 28.2 TB |
| Ranges on non-GET requests | 0 |

**What the census adds to §1.4:**
- **COPY** is a fifth method the README does not list: S3 server-side copy. It carries the destination key and its size, not the source. `ibmstat` treats a COPY onto an existing key as a PUT over it.
- **37 % of all deletes (54.6 M) hit a key never seen with a size in the trace:** an object written before the trace and never read in it. Trace 075 alone has 42.3 M of them.
  - Their bytes are unknown, so destroyed bytes are a lower bound, and counts of entries (ReplicaVault's records and metadata) are complete but bytes are not.
  - Option: impute those sizes from the same trace's PUT size distribution, labelled as imputed. Vlad's call.
- **Many traces are write-then-delete churn.** The share of written bytes destroyed is ≈ 1 in 045, 049, 050, 063, 069 and 070: nearly every object PUT is deleted within the week. ReplicaVault retains essentially everything such a bucket writes, for the window. These are the traces where its capacity cost is highest.

### 1.5 Selection rule (fixed now, applied after the census)

- If the first trace has deletes or PUT-overs at a usable rate: run `ibmstat` on every trace that fits the disk (or on a candidate list from the IOTTA file sizes).
- Then choose **four traces**:
  - the one with the most destroyed bytes per day;
  - the one with the highest destroyed share of written bytes;
  - a median one by destroyed bytes;
  - a small one, for quick checks.

  Each choice is recorded here with its numbers.
- If none has deletes, S4 runs on PUT-over-existing events, labelled as such (CLAUDE-sim S4).

### 1.5a Selection (2026-12-10; **approved by Vlad**, with 045, 083 and 075 added)

Applied to the 68 traces with destruction (`census.tsv`). "Written" is PUT + COPY bytes.

| Role | Trace | Requests | DELETEs | PUT/COPY over | Destroyed (known), per day | Destroyed ÷ written | Why |
|---|---|---|---|---|---|---|---|
| most destroyed bytes per day | **058** | 139.8 M | 1.32 M | 1.04 M | 10.2 TB | 0.83 | first by a factor of 6; 86 TB written in the week |
| highest destroyed share | **052** | 0.63 M | 260,777 | 6 | 362 GB | 13.7 | deletes many objects from before the trace (rule deviation below) |
| median by destroyed bytes per day | **094** | 0.46 M | 4,246 | 730 | 0.81 GB | 0.07 | 34th of 68 |
| small, for quick checks | **002** | 0.38 M | 119 | 14 | 0.06 GB | 0.86 | 4 MB compressed; known answers |

**Rule deviation, for Vlad.** Strictly, the highest share is trace **066** (23.1), not 052, but 066 has only 156 deletes and 1.5 GB written in a week. I chose 052, the highest share among traces with ≥ 1,000 destruction events. That threshold was not in the rule as written. Shares above 1 mean the trace deletes objects that existed before it began and were sized by a GET or HEAD.

**Candidates worth adding,** if Vlad wants more than four:
- **045** (11.6 M deletes, share 0.99): pure churn at scale;
- **083** (6.6 M deletes + 2.2 M overwrites, but share 0.04): heavy destruction in a large, mostly live bucket;
- **075** (42.3 M deletes of unsized keys): the record-count extreme.

## 2. Alibaba Cloud block traces

### 2.1 Source

| Item | Value |
|---|---|
| URL | https://github.com/alibaba/block-traces (download link after a survey) |
| License | CC BY 4.0 (the README's "CC-4.0") |
| What | 1,000 virtual disks ("ultra disks") sampled from one EBS cluster in the Beijing region, all I/O in January 2020 |
| Size | `alibaba_block_traces_2020.tar.gz` 181 GB, 751 GB uncompressed |
| MD5 (README) | tarball `95780fc531a60fd4ca0513ef88ef469c`, `io_traces.csv` `c60dd8f771738d4d8df56271e56dd308`, `device_size.csv` `6641abe8a0f3625f13776120d2884e84` |
| sha256 | `7202eac25fca78c49b03534ad54ee4c3a96f0d4963fa397983935dbeca868713` (tarball; its MD5 matches the README's) |
| Download | 2026-12-10, from the OSS link Vlad received after the survey; the link itself is kept out of git. 194,293,259,909 B, 8 parallel byte ranges joined (`/data/traces/alibaba/scripts/fetch.sh`), MD5 checked against the README |
| Cite | J. Li, Q. Wang, P. P. C. Lee, C. Shi, "An In-Depth Analysis of Cloud Block Storage Workloads in Large-Scale Production", IEEE IISWC 2020; and the repository |

### 2.2 Schema (from the README)

- `io_traces.csv`: `device_id` (0–999), `opcode` (`R`/`W`), `offset` (bytes), `length` (bytes), `timestamp` (µs, Unix).
- `device_size.csv`: `device_id`, `capacity` (bytes).

**Discards (TRIM): none.** The opcode is R or W only, so the trace records no discards. The model therefore sees no whole-object discards or image deletes from this trace; those come only from injected attacks (S5).

### 2.3 Tool

`sim/tools/blkstat.cc` (`-f ali -d device_size.csv`), streamed: `tar -xzOf … io_traces.csv | blkstat`. Per volume it reports:
- capacity and the highest byte touched;
- requests and bytes, by type;
- first and last timestamp, and timestamp inversions (order within a volume matters, so the trace's sort order is checked, not assumed);
- the **write working set** (unique 4 KiB blocks written);
- 4 KiB block-writes, and those to a block already written earlier in the trace (the **overwrite share**);
- 4 MiB objects touched;
- **write bytes per day**.

Requests are rounded out to 4 KiB blocks.

It was checked on hand-made input with known answers. On 20 M synthetic random lines it ran at about 1.3 M lines/s (15 s, 2.5 GB RSS, random-access worst case). One pass over the full trace is therefore a few hours, gzip included, so **all 1,000 volumes are feasible**, and no sample is needed.

**The overwrite share is a lower bound.** A block written before 2020-01-01 is unknown to the trace, so its first write in the trace counts as new. `MODEL.md` §1.3 handles this with a warm-up period and a bracket.

### 2.3a Results, all 1,000 volumes (2026-12-10)

`blkstat -f ali`, streamed from the tarball: 2 h 39 min, 1.3 GB RSS. The table is in `sim/data/alibaba/vol_stats.tsv`, and the capacities in `sim/data/alibaba/device_size.csv` (both from the trace, small).

| Fleet | Value |
|---|---|
| Requests | 20,232,973,351: 15.17 B writes, 5.06 B reads; 0 malformed |
| Span | 31.00 days |
| Bytes written / read | 497.9 TB / 177.6 TB |
| Timestamp inversions within a volume | 0: the trace is sorted |
| Requests past a volume's capacity | none |
| Capacity, all volumes | 130.6 TB |
| Write working set (unique 4 KiB blocks written) | 29.0 TB, 22 % of capacity |
| **Overwrite share** (block-writes to a block already written in the trace) | **94.2 %** fleet-wide |
| Write bytes from the top 1 % / 10 % of volumes | **52 % / 89 %** |
| Volumes with no write | 3 |

Per volume (percentiles 0, 10, 25, 50, 75, 90, 99, 100):

| Metric | p0 | p10 | p25 | p50 | p75 | p90 | p99 | p100 |
|---|---|---|---|---|---|---|---|---|
| Write working set (GB) | 0 | 0.23 | 0.51 | 1.8 | 8.3 | 88 | 445 | 1,790 |
| Overwrite share | 0 | 0.09 | 0.68 | 0.92 | 0.96 | 0.97 | 0.99 | 1 |
| Write volume (GB/day) | 0 | 0.04 | 0.12 | 0.54 | 4.2 | 17 | 339 | 1,250 |
| Working set ÷ capacity | 0 | 0.005 | 0.010 | 0.026 | 0.12 | 0.52 | 0.94 | 0.98 |

**What this means for the model:**
- **Overwrites dominate.** Most volumes rewrite a small working set many times, so B1's copy-on-write, B3's deltas and ReplicaVault's records all depend on how many of those rewrites fall in the same epoch or interval. That is the effect the epoch sweep measures.
- **The fleet is very skewed.** Fleet totals will be dominated by about 10 volumes, so S3 reports them by name (`MODEL.md` §6).
- **The working set is 2.6 % of capacity at the median.** The `upper` mode (every block of the capacity existed) is therefore a very loose bound for live bytes. For the cost ratio, the `warm` and `lower` modes' live bytes (blocks written in the trace) are a lower bound on what the volumes hold.

### 2.4 Volume selection

**All 1,000 volumes** (decided: the pass takes under 3 h). If processing time had forbidden it, the fallback is a stratified sample:
- 4 × 4 strata: quartiles of write bytes per day × quartiles of overwrite share;
- 25 volumes per stratum, drawn with a fixed seed;
- the top 10 by write bytes always included, since they dominate fleet totals.

## 3. Tencent Cloud Block Storage traces (optional)

| Item | Value |
|---|---|
| URL | http://iotta.snia.org/traces/27917 (also listed under parallel traces) |
| License | SNIA Trace Data Files Download License |
| What | 4,995 volumes, 2018-10-01 00:00 to 2018-10-10 01:00 GMT+8; requests missing 01:00–02:00 on 2018-10-08 |
| Cite | Y. Zhang et al., "OSCA: An Online-Model Based Cache Allocation Scheme in Cloud Block Storage Systems", USENIX ATC '20 |

**Schema (inferred; to confirm):** `Timestamp,Offset,Size,IOType,VolumeID`, with:
- timestamps in seconds;
- offset and size in 512 B sectors;
- IOType 0 = read, 1 = write.

Source: the parser in `github.com/NeverMore2744/block-analysis`, `src/trace.h` (the code of Li et al., "An In-Depth Comparative Analysis of Cloud Block Storage Workloads", arXiv 2203.10766). The trace has R/W only, so no discards. Volume sizes are not part of it: `blkstat` reports the highest byte touched as a lower bound. With 1 s timestamps, order within a second follows the file, which is harmless for epochs of 1 min or more.

`blkstat -f tencent` already parses it.

### 3a. Downloaded and measured (2026-12-10)

**Download.**
- All 216 hourly files (212.6 GB compressed), with the cookie of Vlad's per-trace script for part 001 (id 27920), reused for ids 27920 + 3 n (as for IBM).
- Every file arrived at the size the server reported. They are in `/data/traces/tencent/`.
- **The schema is confirmed on the data:** 5 comma-separated fields: second, offset in sectors, size in sectors, 0 = read / 1 = write, volume. Each tarball holds `cbs_trace1/atc_2020_trace/trace_ori/<hour>`.

**`blkstat -f tencent`**, all 216 hours as one stream: 4 h 38 min, 5.0 GB RSS. The table is in `sim/data/tencent/vol_stats.tsv`.

| Fleet | Value |
|---|---|
| Requests | 33,622,276,797: 23.59 B writes, 10.03 B reads; 0 malformed |
| Span | 9.04 days |
| Bytes written / read | 907.3 TB / 305.7 TB |
| Volumes | 4,995; 71 with no write |
| Timestamp inversions within a volume | 24.7 M (0.07 % of requests), in 4,851 volumes: 1 s timestamps out of order by a second. They are harmless at the model's 1-minute resolution; the file order is kept |
| Write working set | 36.3 TB |
| Highest byte touched, summed (a lower bound on capacity) | 351.2 TB |
| **Overwrite share** | **96.1 %** fleet-wide |
| Write bytes from the top 1 % / 10 % of volumes | 43 % / 83 % |

Per volume (percentiles 0, 10, 25, 50, 75, 90, 99, 100):

| Metric | p0 | p10 | p25 | p50 | p75 | p90 | p99 | p100 |
|---|---|---|---|---|---|---|---|---|
| Write working set (GB) | 0 | 0.28 | 0.60 | 1.5 | 3.2 | 8.1 | 101 | 1,890 |
| Overwrite share | 0 | 0.76 | 0.88 | 0.92 | 0.96 | 0.99 | 0.999 | 1 |
| Write volume (GB/day) | 0 | 0.25 | 1.1 | 2.5 | 6.3 | 26 | 360 | 1,870 |
| Highest byte touched (GB) | 0 | 6.4 | 25 | 32 | 56 | 107 | 885 | 4,290 |

Like Alibaba, Tencent rewrites small working sets many times, and is skewed (a little less). It is 9 days long, so windows T ≥ 7 d cannot reach a steady state, and `warm` leaves only 2 days to measure. **Tencent is therefore the second source for short windows (T ≤ 1 d), and Alibaba the main one.**

## 4. Per-trace results

To be filled in after download: sha256, line counts, the census of §1.4, and per-volume tables (`sim/data/<trace>/vol_stats.tsv`, small, committed).
