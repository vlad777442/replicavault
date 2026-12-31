# Amendment 2 to RP_CRITERIA.md — paced listing, and what the sweep reports

Approved by Vlad on 2026-12-31, with nine conditions. `RP_CRITERIA.md` and amendment 1 are unchanged; this adds to them.

**What prompted it.** Sweep part A was stopped on 2026-12-31 after three triples: p99 while releasing was 0.50 to 0.58 of the frozen controls'. Measurements then showed that listing the vault's names raises the clients' p99 three to six times, and that the controls contained this cost (`results/dyn/rp/listcost/`, `lockwait/`). A prototype that pauses between pages removed most of it (`listpause/`). So this amendment was written *after* seeing those data, and before any data of the new sweep. **The three stopped triples (`sweep-a-stopped/`) are evidence only:** they enter no selection, median or table of results.

## 1. The change to the build

With `rv_reclaim_names_first` on, and only then:

- **Names are listed 128 at a time, with a pause of 5 ms between pages** (`rv_reclaim_list_page`, `rv_reclaim_list_pause`; startup options, locked like the others).
- **Full passes are paced the same way**, in the meta collection and in retired collections. They run at every start, every 6 h, and after a policy change or a clock step.
- **Reading the groups that may be due is paced too:** a pause after every 128 entries read. This goes one step beyond the approved wording. The reads take the same lock, and a pass at 0.03 s reads up to 200,000 entries in a row; it adds at most 5 ms per 128 entries.
- With the option off, listing stays as in `3b5dd4b`: 1,024 names a page, no pause.

**Condition for going on:** in the repeat of the prototype run (`listpause2/`, 128 names, 5 ms), p99 is at most 1.5 times the no-pass runs' on both workloads. No-pass is the mean of the two runs in `listcost/`: 9.3 ms write, 9.8 ms mix, so the limits are 14.0 and 14.7 ms. If either is missed: stop and show Vlad.

**A policy change during a listing.** A changed or invalid policy file, or a shutdown, ends the whole pass, not just a pause. The policy file is always checked again right before the first release of a pass, removal of a retired collection included, however recent the last check was.

**Unit tests added:**
- *pacing:* names and full passes never list more than 128 names without a pause, meta and retired collections alike; with the option off there is no pause and the page is 1,024;
- *page boundary*, now at 128 names: objects with 100 and more records that cross one page and several pages are read whole and released in order;
- *policy during a listing:* a freeze, and an invalid file, that arrive between two pages: nothing of the frozen pool (with the invalid file: nothing at all) is released after that; the same when the last check was too recent for the periodic one to look, and when only a retired collection is left to remove; a pass that ends during a full listing is followed by a full pass;
- *shutdown* during a paced listing ends it within a page.

**Planted bugs added:** the pause skipped; no check before the first release; an ended full listing taken for a complete one. The earlier planted bugs are repeated on the new build.

## 2. Release bound

**Longest time from falling due to release = two listings + the longest gap between passes + the time to release 10,000 entries.** An entry can fall due just after a pass has listed past it: the rest of that listing, the gap, the next listing, then its turn in the release.

- **The gap** is max(min(interval, 60 s), min(10 x the last scan, 120 s)). The last scan is taken as elapsed time, **so the pauses count**. Above roughly 0.25 M entries per OSD the gap is therefore always the 120 s cap.
- **Releasing 10,000** in batches of 30: 333 s at 1 s, 100 s at 0.3 s, 33 s at 0.1 s, 10 s at 0.03 s, plus the transactions themselves.

Entries per OSD up to which this stays within 10 min, for two listing speeds: 45 s per million names (pauses and pages alone) and 58 s (what the prototype's scans come to, estimated from the backlog left):

| `rv_reclaim_sleep` | 1 s | 0.3 s | 0.1 s | 0.03 s |
|---|---|---|---|---|
| at 45 s per million | 1.6 M | 4.2 M | 5.0 M | 5.2 M |
| at 58 s per million | 1.3 M | 3.3 M | 3.9 M | 4.1 M |

These replace "roughly 10 M" in `rp-listing-proposal.md`, which left out the second listing and the release. The report gives the table for the listing speed measured on the new build.

**Check at the largest vault built** (sweep A's backlog, up to about 1.7 M entries per OSD, frozen): 10,000 entries per OSD of another pool fall due together; at 1 s, and at the setting selected if it is another. **Pass:** the last of them is released no later than the formula gives for that vault, and none early. The 10-min bound of the vstart scenarios is unchanged.

## 3. Sweep part A

- The selection rule is unchanged: p99 at most **1.10** of the two frozen controls', operations at least 0.98 of theirs, scanning under 10 %, five rounds with at most one dropped per workload (amendment 1).
- **Every round also has one run per workload without any pass** (option off, `rv_reclaim_interval` one day), at a random place in the round. **Reported, not judged.**
- **For every setting the total is reported too:** p99 while releasing / p99 without passes in the same round, median over the rounds, for both workloads. The frozen controls against no-pass likewise. **The paper quotes the total, not only the 1.10 ratio.**
- **If no fast setting passes, 1 s stays.** The rule isn't changed. The highest destruction rate that 1 s sustains is reported in any case.

## 4. Scanning share

- The 10 % is judged on **listing and reading time without the pauses**. Elapsed time is reported next to it.
- The report states that **this share does not bound the effect on clients**: at 6 to 7 % of the time, unpaced listing raised p99 three to six times. That is why the total p99 is reported.

## 5. Repeats, on the new build

- All unit tests with the option off and on; all planted bugs.
- rp01 to rp06, `rp06n` (rp06 without creation records) and the dynamic scenarios with the option on. Once the new build is ready, the dynamic scenarios running on `ed3af82` are stopped; the results of `ed3af82` are kept as history.
- rp01 to rp06 with the option off stand: they validated the scripts, and that path doesn't change.
- The regression, option off and on.

## 6. Order on the Phase 5 cluster

1. sweep A, and the bound check on its backlog;
2. of sweep B, the highest bounded rate of the selected setting, which the scanning share needs;
3. the scanning share, option on, then off;
4. the releasing overhead legs;
5. the rest of sweep B;
6. the idle overhead legs. **Last, and first to be cut.**
