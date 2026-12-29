# What a reclaimer pass costs: measurement plan

2026-12-29, written before any run. Vlad's request, item 1: how a pass splits between listing names, `getattrs`, `stat` and retired collections, at 100,000 and 1 million entries, overwrite records with many extents included. **No code change:** the installed Release build `3b5dd4b` runs as it is.

**Where:** Phase 5 cluster (experiment `vlad777-332410`), four OSDs, one SATA SSD each. Its census cluster (fsid `b43a3604-…`, results already in the repository) is torn down for this. **Pools deleted:** only two made for this measurement (`ret100k`, `ret1m`), because a retired collection only comes from a deleted pool.

## Two instruments

1. **Live pass:** `bpftrace` probes on the running OSD, only in the thread `rv_reclaim`: wall time and number of calls of `collection_list`, `getattrs`, `stat`, `omap_get_values`, `scan_meta`, `scan_retired`, `compute_expiry`, `pass`, and the time the thread was off the CPU. A pass is started without changing the build: by an OSD restart (cold, page cache dropped) or a policy edit (warm). One pass per stage has probes only on `scan_meta`, `scan_retired` and `pass`, which gives the cost of the probes.
2. **Offline reader** (`scripts/dyn/p5/rvscan.cc`): a separate program linked with the unmodified libraries of the same build. It mounts a stopped OSD's store and times: listing alone; today's loop; listing, parsing every name and estimating its expiry; and then reading the attributes of a chosen share of the entries, by whole objects. It releases nothing.

## Stages

Entries per OSD are averages; the counted number is what is reported. Overwrite retention is off while objects are created, because each creation would leave a record too. Epoch 120 s from the cluster's creation on.

| Stage | Added per OSD |
|---|---|
| D100k | 100,000 deleted objects |
| D1m | deletes up to 1 million |
| R100k | 100,000 records of 128 extents (1 MiB objects, every other 4 KiB block overwritten) |
| Rbig | 5,000 records of 512 extents (4 MiB objects, as RBD's) |
| R1m | 1 million records of 16 extents |
| T100k, T1m | retired collections with 100,000, then 1 million objects |

A million records of 128 extents would be 512 GB per OSD and don't fit. Time per entry is taken by kind and pool from the entry's name, so stages that add up can still be told apart. Each stage: one cold and three warm passes on all four OSDs, then the offline reader on one OSD (cold and warm). At D1m, also one pass while a client does 4 KiB random writes.

## Decision rule, fixed now

The release bound is 10 min for up to 10,000 due entries (RC_REPORT §1.2). A scan may take 10 % of the time only if the time between scans is nine times its length, so a scan of 20 s already needs a gap of 3 min.

- **Listing is cheap** if listing alone takes at most one third of today's scan **and** at most 20 s at 1 million entries, cold, median of the runs. Then step 3 (names first) is the design to revise.
- **Otherwise it is expensive:** stop, and show the numbers with a new proposal.

Every run is reported, failed ones too. Every OSD gets a deep fsck at the end.
