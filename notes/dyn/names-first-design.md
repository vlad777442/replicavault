# Reading names first: revised design for the reclaimer's scan

2026-12-29, **approved by Vlad on 2026-12-30 with eight changes** (criteria: `RP_CRITERIA.md`). §8 says how the changes are built, and where it differs from the text above it. Replaces the proposal in `reclaimer-pass-design.md` after Vlad's review. Base `3b5dd4b`. Citations are `path:line` there, marked **verified** (read in the code, or measured) or **inferred**.

## 1. In short

- **Listing names is cheap; reading attributes is what costs.** At 1 million entries per OSD, listing takes about 3 s of a scan of 22 to 29 s. By the rule fixed before the runs (at most a third of the scan, and at most 20 s), step 3 is the main fix, and that is what this note designs.
- **Proposed:** list the names, read the attributes only of objects that may have something due, and let today's code decide on them. Expected: about 3 s per pass at 1 million entries, plus about 25 µs for every entry read.
- **What decides about a release does not change.** The new code only chooses which objects are read.
- Step 1 is left out. Step 2 probably isn't needed either; the throttle sweep decides that.

## 2. What a pass costs

Measured on the installed release build `3b5dd4b`, four OSDs, one SATA SSD each. Plan and decision rule committed before the first run (`pass-cost-protocol.md`); all results, tables and the raw data in `results/dyn/phase5/passcost/` and `passcost-t1m/`. Every read was clean, and so was the final deep fsck.

**Without probes** (offline reader on one stopped OSD, page cache dropped, the installed build's libraries):

| Entries on the OSD | Today's scan | listing names | `getattrs` | `stat` | Listing, share |
|---|---|---|---|---|---|
| 122,000, all deletes | 2.6 s | 0.27 s | 2.3 s | 0.04 s | 10 % |
| 1,219,000, all deletes | 24.1 s | 2.8 s | 20.0 s | 0.3 s | 12 % |
| 1,331,000, of them 112,000 records of 128 extents | 31.4 s | 3.7 s | 26.3 s | 0.3 s | 12 % |
| 1,337,000, 6,000 records of 512 extents added | 30.4 s | 3.7 s | 25.3 s | 0.4 s | 12 % |
| 2,182,000, 845,000 records of 16 extents added | 62.4 s | 5.0 s | 54.4 s | 0.6 s | 8 % |

*Today's scan* and its parts are from one run, *listing names* from a run that only lists. Warm runs are about the same.

**On the running OSDs** (median of four, about 1.06 million deletes each): 34 to 35 s per pass with every call traced, 24.9 s with only the pass and the scan traced. In the traced passes, `getattrs` was 19 s, listing 1.5 to 2.8 s, `stat` 2.8 s (mostly the probe), expiry 1.4 s, reading the retired markers 2 ms.

- **It is CPU work, not I/O.** The thread was off the CPU for under 1 s per pass, even with a cold cache. One pass keeps one core busy throughout.
- **Many extents don't make a record dearer to read:** 22 to 23 µs with 128 or 512 extents, the same as a deleted object (22 to 24 µs) in the same passes. The scan doesn't read the extents.
- **Under client writes** (36,000 random 4 KiB writes/s) a traced pass took 51.5 s instead of 34 s.
- **Memory:** today's pass holds every entry in memory. During passes the OSDs' resident memory grew by about 0.4 to 1.2 GB at 1 million entries, and by up to 4 GB at 2.2 million (idle cluster, sampled each second; growth of BlueStore's caches is included).
- **Retired collections:** about 14 µs per object, nearly all of it `stat`. With 0.75 to 1.05 million retired objects per OSD (3.6 million in all), listing them added 9.6 to 14.8 s to every pass (12.9 s in the median, few probes), and 13.9 s offline for 963,000. With 100,000 it was 1.0 s. Reading the markers takes under 0.3 s. Today every pass pays this from the pool's deletion until its last object is released.
  - This stage was run twice. In the first run only 79 of the 96 collections were marked retired: before the marker, the OSD walks the objects at 30 per second (`src/osd/PG.cc:2676`), and it starts over at every restart. No object was lost. The first result is kept in `passcost/`; the numbers here are from the second, `results/dyn/phase5/passcost-t1m/`.
- **On a running OSD an entry costs more than offline:** 34 µs against 27 µs at 2.18 million entries (few probes; 20 µs against 20 µs at 1.06 and 1.22 million). I don't know why.

**What the new scan would cost** (offline reader; listing, parsing every name, estimating its expiry, then reading all entries of a chosen share of the objects):

| Entries on the OSD | nothing read | 1 % read | 10 % read | today |
|---|---|---|---|---|
| 1,219,000 (cold; 10 %: warm) | 3.3 s | 3.4 s | 4.8 s | 24.1 s |
| 2,182,000 (cold; 10 %: warm) | 5.7 s | 6.6 s | 11.2 s | 62.4 s |

In every run, all entries of an object were adjacent in the listing (`split` 0, up to 2.18 million entries).

## 3. What is built

**One startup option, `rv_reclaim_names_first`:** boolean, default false, `flags: startup`, on the locked-options list. Off, `pass()` calls today's `scan()` and nothing else differs.

On, `pass()` calls a new scan in the place of `scan()` (`src/os/RVReclaim.cc:550`). The new scan returns **the complete entries of the objects that may be due, and nothing else.** All that follows is today's code, unchanged: expiry, the chain rule, freeze, unreadable triggers, the epoch hold, release (`:554-703`).

**So what the new scan can get wrong is only which objects it leaves out.** An object left out is late, never early. An object it returns must be complete; that is the one property that safety rests on, and §4 is about it.

### 3.1 The new scan

1. **List the names** of the meta collection, as today, 1,024 at a time, without reading attributes.
2. **Estimate** each entry's earliest expiry from its name:
   - a deleted object: the wall-clock time in the name + the smaller of T1 and T2 of its pool;
   - an overwrite record: the end of its epoch (number × length) + the smaller of T1 and T2, and at least two epoch lengths after the epoch's start.
   - An estimate from a name that lies in the future, or can't be parsed, counts as "may be due". A name of a kind this build doesn't know is never released, as today (`:204`).
3. **Gather by object.** All vault entries of one object carry its hash (`src/osd/ReplicaVault.cc:419`, `src/os/bluestore/BlueStore.cc:18784`) and the listing is ordered by hash (`src/common/hobject.cc:345`), so they are adjacent (**verified**, and measured: §2). Memory holds one hash value's names at a time.
4. **Keep the objects with an entry that may be due,** the oldest estimates first, at most `rv_reclaim_max_per_pass` entries. If more were found, the pass counts as cut, as today.
5. **Read the attributes of all entries of each kept object,** and compare each entry's attributes with its name (pool, namespace, key, object; for records also the epoch).
6. **Retired collections:** read every marker, as today, since a deleted dynamic pool's trigger depends on it (`:377`). List a collection's objects only when its marker is due, and only as many as the pass may release.

### 3.2 The "not before" time

Some entries may be due by name but aren't: the primary's, when T1 is longer than T2; those a trigger extended; all of them after the OSD was down, because vault time stood still. Without a memory they would be read on every pass.

After reading such an entry, the scan remembers its computed effective expiry under a 64-bit hash of its name, in memory only, about 16 to 50 bytes each. Later passes skip the entry until then.

- Due entries of a frozen pool are not read either, until the policy changes.
- **It only nominates.** An entry whose time has come is read and decided like any other.
- Everything is forgotten at a policy change, which includes a trigger reset and an unfreeze. A new trigger only lengthens, so what is remembered then is too early, not too late.
- If two names share a hash, the earlier time is kept.

### 3.3 When an estimate can be too late

Vault time runs at 0.999 of the raw clock and stands still while the OSD is down (`src/os/bluestore/rv_clock.h:8-16`, **verified**). So an entry's age by the wall clock is at least its age in vault time, and the estimate is early or right, **except** if the wall clock was set back, or the epoch length was changed. Then it would be late. Three measures:

- **A full pass, today's code,** as the first pass after a start, every 6 h, and whenever the wall clock and the raw clock have moved apart by more than 30 s since the last one.
- **A correction.** A full pass knows both the estimate and the true expiry of every entry. The largest lateness it finds is subtracted from every estimate until the next one. If the current epoch's number is ahead of the wall clock, that lead is subtracted too.
- What still remains is bounded by the 6 h.

A full pass costs what a pass costs today, time and memory included, but four times a day instead of up to once a minute.

### 3.4 When passes run

Vlad left out step 1, so passes still run on schedule every `rv_reclaim_interval`. One thing has to change: today a pass also starts **the moment the next entry falls due** (`src/osd/OSD.cc:5765`). Under steady deletes that is always, so passes would follow each other without a pause and scan all the time, however cheap one scan is.

With the option on, a pass starts no sooner than the largest of these after the last one ended:
- `rv_reclaim_interval`, but at most 60 s;
- ten times the last scan, but at most 120 s. That keeps scanning below a tenth of the time by construction, for scans up to 12 s: about 4 million entries idle, fewer under load.

A policy change starts one at once, and so does a pass that was cut, both as today. The delay stays within the release bound (10 min for up to 10,000 due).

### 3.5 The cap of dynamic pools

A complete pass tells the triggers from which vault time on the vault still holds something not covered (`note_released`, `:704-714`). The cap's count starts there. For entries that weren't read, the new scan uses a time that can't be later than the true one: now minus the age by the wall clock, minus the correction of §3.3. An entry counts as covered only if an interval still open began before that time. **The count can then only be too high,** as after a restart today: the cap may stop extensions a little sooner, and no existing extension is touched. Each full pass makes it exact.

## 4. Why nothing is released early

| Case | Why |
|---|---|
| Wrong estimate, any cause | It only decides whether an object is read. The decision uses the stored vault times, as today. |
| An older entry of the object is not returned | It would have the same hash, so it is in the same group; the group is read whole. |
| An older entry in a retired collection, or a retired object with older entries in meta | For an object of a pool with retired collections, the scan lists that hash in the other place too, whether the marker is due or not. |
| An attribute can't be read, a name can't be parsed, name and attributes differ | Nothing of that object is released; the pass counts as incomplete, and the error is logged. |
| The listing itself fails | Nothing is released in the pass. |
| A new record of the object appears after the listing | The same as today: the pass works on a list as old as its scan. An entry due under a window of at least one epoch is older than any epoch still open. |

**To confirm: "release nothing" on a mismatch or a read error.** I read this as *nothing of that object*. If it meant the whole pass, one damaged entry would stop all release on its OSD until someone repairs it, and the vault would fill.

**A small fault in today's code, found on the way:** if an entry's attributes can't be read, today's scan skips it and goes on (`:155-159`, **verified**). A younger entry of the same object can then be released although the older one is still held, which breaks the chain rule for that object. It takes a read error to happen. The new scan fixes it. With the option off it stays, because off must be exactly `3b5dd4b`; full passes with the option on get the fix.

## 5. The throttle, and what goes with it

- 30 objects, then a sleep: at most 30/s per OSD at 1 s, 300/s at 0.1 s and 1,000/s at 0.03 s, less the commit time.
- **A pass cut at 10,000 scans again at once.** At 1 s that is every 5½ min; at 0.03 s, every 10 to 15 s, and scans would matter again. So `rv_reclaim_max_per_pass` has to grow with the rate. The sweep sets it so that a full pass still releases for about 5½ min: 10,000, 30,000, 80,000 and 200,000. It exists already; no code.
- Why not longer: the policy file is read only between passes (`src/osd/OSD.cc:5648`), so a freeze can take one pass to act. This keeps today's delay.
- **This may make step 2 unnecessary.** To be decided after the sweep, as Vlad said.

## 6. What does not change

No on-disk format, no Ceph command, no policy key; the release transactions and their batches; `scan()` and `compute_expiry()` as they are. Expected files: `src/os/RVReclaim.{h,cc}`, the loop in `src/osd/OSD.cc`, the option files, tests. Anything else: stop and ask.

## 7. Rejected

- **An index of expiries on disk, or one in memory fed by commits:** as before (`reclaimer-pass-design.md` §4).
- **Reading only the entries that look due:** the chain rule needs the older ones.
- **Remembering every entry's expiry from the first pass:** it would save the parsing too, but at about 50 MB per million entries for all vaults, and listing is needed anyway to find new entries.

## 8. Vlad's changes, and how they are built (2026-12-30, before the code)

- **The unit of reading is the hash group,** not the object: every vault entry with the same 32-bit hash, in meta and in the pool's retired collections. The listing remembers only the hash and an age of each group that may have something due; the group is listed again, whole, when it is read. This makes "hold the whole hash group" and a group that crosses a listing page simple, and keeps memory small (16 bytes per group). Two objects seldom share a hash.
- **Errors.** Unreadable attributes hold the object. A name that can't be parsed (an unknown kind of name included), or that differs from its attributes, holds the hash group in every collection. Both are tried again every 10 min and at every full pass. A failed listing ends the pass before any release. Full passes with the option on follow the same rules.
- **The pass limit counts only what can be released.** Groups are read in order of age until the limit is filled with releasable entries. What turns out to be held gets a "not before" time and isn't read again until then; frozen pools and pools with unreadable triggers are skipped by name. A pass counts as cut only if releasable entries were left over, so held or damaged entries never cause passes back to back.
- **A policy change starts a full pass,** instead of a names pass with an empty memory: after a change most entries may have to be read anyway, and reading them in order is cheaper.
- **Policy file during a pass:** the tick re-validates the file every `rv_policy_check_interval` and ends the pass if it changed or is invalid.
- **"Not before" also for entries about to fall due:** when a group is read, entries that will look due within the next hour are remembered with their exact time. Otherwise an object with 100 records would be read twice for each record, once when the name looks due and once when it is.
- **Unit tests with the option on:** the existing helper `make_entry` uses names no build writes ("rv1_<label>"), which the error rule holds. With the option on it writes real ones; no check changes.
