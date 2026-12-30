# The cost of reclaimer passes: design note

> **Superseded, 2026-12-29.** Vlad did not approve step 1 alone. The scan's cost was then measured, and the revised design is `names-first-design.md` (step 3 here). This note is kept for its account of the three faults.

2026-12-29. **Proposal only; no code written.** Vlad asked for this note after Phase 5 (`results/dyn/DYN_REPORT.md` §11.2). Citations are `path:line` at `3b5dd4b`, marked **verified** (read in the code or a result) or **inferred**.

This changes fixed mode, so it is outside the dynamic-windows phase (CLAUDE.md, rule 4 and "Out of scope"). It would be its own patch series on `8fa1b44`, not part of `ceph-patch/dyn/`.

## 1. In short

- A pass reads every vault entry, whatever is due. Three separate faults make that expensive (§2). Phase 5 measured only the first.
- **Proposed: steps 1 and 2** (§4). Skip a pass when nothing can be due, and finish a long release list without rescanning. Both only decide *when* a pass runs or how long its list is used. Step 1 can't release early by construction; step 2 needs one guard.
- **They do not fix everything.** A vault that receives single-object deletes all the time still has something falling due all the time. Step 3 is for that, and only if a measurement shows it is needed.
- **Before any code: read the evaluation's existing E2 logs** (§3). That is free, and says which fault matters there.

## 2. What a pass costs, and when it runs

A pass lists the meta collection and reads the attributes and size of every entry (`src/os/RVReclaim.cc:135`, `scan_meta`), then computes every expiry (`:304`), then releases what is due, at most 10,000 objects (`:657`), 30 per transaction with 1 s between them (**verified**).

It runs when any of these holds (`src/osd/OSD.cc:5765`, **verified**; the same condition without the trigger check is in `8fa1b44`, `OSD.cc:5631`):

| Condition | Fault |
|---|---|
| **A.** 60 s since the last pass ended | It runs even if nothing is due. The previous pass already computed when the next entry falls due (`RVReclaim.cc:606`), but that only adds passes, never saves one. |
| **B.** the last pass was cut at 10,000 objects (`OSD.cc:5773`) | The next one starts at once **and scans everything again** to find the next 10,000. |
| **C.** the vault clock reached the next expiry | It ignores the 60 s interval. Entries of single deletes expire one by one, so a pass can follow a pass without a pause. |

**What Phase 5 measured is A alone.** In its six legs with passes, no entry fell due (windows 2 h, legs about 48 min; no release in the logs). The reclaimer thread was busy 33 to 48 % of each leg and used 690 to 850 s of CPU per OSD, all of it for nothing (`results/dyn/phase5/overhead/`, **verified**).

**B, seen once:** in `census-attempt2` osd.0 had 538,173 entries due and released 10,000 per scan (**verified**, OSD log). At that rate one drain needs 54 scans.

**C, records only:** all overwrite records of an epoch share one vault time, the epoch's end (`BlueStore.cc`, `_rv_record`, **verified**), so they fall due together, once per epoch. In d01, with windows of 1 h, releases came 6 or 7 times an hour (**verified**). Deletes have their own vault times and don't group.

**The release rate is a separate limit,** already in RC_REPORT §1.2: about 29 objects/s per OSD. A pool that destroys more than that for a long time never drains. No step below changes it; it is a throttle setting.

## 3. What it means for E2

E2's `rv-full` leg has windows of 2 h and lasts longer, so entries are released in the later rounds (`notes/eval/e2-protocol.md`). So it probably meets all three: A for the first 2 h, then B and C (**inferred**). Each leg deletes 1.5 million objects, far more than 29/s per OSD can drain at the pace they arrive.

**This corrects my advice of 2026-12-29.** A run with passes off (`rv_reclaim_interval` = 86400) shows only A. C ignores that option, so passes return as soon as entries fall due.

**Better, and free:** the OSD logs of E2's `rv-full` leg. "reclaim pass released N objects … M due" (`OSD.cc`, level 1) gives when passes released, and whether M was above 10,000 (fault B). Passes that release nothing are logged only at level 5, so A can't be counted there; it can be estimated from the rounds before the first release. This is for the evaluation session; I don't touch that cluster.

## 4. The proposal

**The rule that keeps it safe:** nothing is released except by the present decision code, on a complete scan. The steps below only choose when to scan and how long one scan's list may be used. A mistake in choosing *when* makes a release late, never early.

### Step 1: no pass when nothing can be due (fault A)

After a complete pass at vault time V, the next one is needed at

    min( next_due of that pass,  V − 60 s + Wmin )

- `next_due` covers every entry the scan saw.
- The second term covers what arrived since. An entry's vault time is taken when it is staged, so one the scan missed is at most a commit's delay older than V; 60 s is the margin the code already uses (`RVReclaim.cc:35`). Records carry their epoch's end, which is later. Wmin is the smallest T1 or T2 in the policy, the default section included.
- Triggers and new roles only lengthen a window, so they can't bring an expiry forward. Shortened windows, a cleared trigger and an unfreeze are policy changes, which start a pass at once, as today.

**What passes do on the side has to move or stay:**

| Today, once per pass | With step 1 |
|---|---|
| Retired collections of dynamic pools raise the pool-wide trigger (`RVReclaim.cc:377`) | a check of the collections' markers every 60 s, without reading objects |
| Vault-fullness warning (`OSD.cc:5776`) | on the 60 s timer; it reads statistics only |
| `note_released` for the cap's count (`RVReclaim.cc:712`) | unchanged; it advances less often, so the count can only be too high, never too low |
| Retry after an unreadable entry, a failed release or a collection left over | the old 60 s interval applies after any incomplete pass |
| Anything not thought of here | a full pass at least every 6 h |

**Effect:** none of the passes in Phase 5's legs would have run. The legs without passes show what that is worth: 62 % → 100 % of the random-write rate, 69 % → 100 % for deletes (DYN_REPORT §11.2).

### Step 2: finish the list without rescanning (fault B)

Keep the sorted list of releasable entries after 10,000 objects and go on with it in the next round, instead of scanning again. The loop still returns between rounds to check the policy, the counters and the triggers, as now.

- **The list is dropped** when the policy or the triggers change (`Triggers::generation`, as the pass already checks between transactions), after an error, and after 1 h.
- **The one risk** is the chain rule: an entry may go only if no *older* item of the same object is held. A longer-lived list matters only if an older item can appear after the scan. New items are stamped with the current time, except that a new record's age is the *start* of its epoch. So it can count as older than a delete from the same epoch.
- **Guard:** carry over only entries whose age is before the start of the epoch in which the scan ran. A record made later belongs to that epoch or a newer one, so it can't be older than such an entry. With windows of two epochs or more this excludes nothing. The others wait for a scan, as today.

**Effect (inferred):** a backlog of 500,000 needs one scan per hour of draining instead of one every 6 to 8 min.

### Step 3, only if measured to matter: cheaper scans (fault C)

With steady deletes, something is always due. Waiting longer between passes is not enough: at up to 2 min per scan, a 60 s pause still leaves the OSD scanning two thirds of the time, and a long pause breaks the release bound (within 10 min for up to 10,000 due entries, RC_REPORT §1.2).

**Read names first, attributes only where needed.** An entry's name holds its pool, namespace, key and object name, and either its epoch or its wall-clock time (`ReplicaVault.cc:50`; `BlueStore.cc`, `_rv_record_oid`, **verified**).
1. List all names, without attributes.
2. Estimate each entry's expiry from its name.
3. For every object with at least one entry that may be due, read the attributes of **all** its entries, and decide with today's code.

- **Safe,** because a chain is always read whole and the decision uses the stored vault times, not the estimate. A wrong estimate (after a wall-clock step or downtime, say) only makes a release late, until the next full pass.
- **Open:** how much listing alone costs. If BlueStore's key listing is most of the 2 min, this gains little. To be measured before building. Pools with T1 much longer than T2, and entries held by a trigger, need care, or they are read on every pass.

**Rejected:**
- **An expiry index on disk:** a write in every retaining transaction, and an index that can disagree with the entries. RC design §4.1 rejected it for the same reasons.
- **An index in memory fed by commits:** if it missed one item, the chain rule could be broken, and that would be an *early* release.
- **Only raising `rv_reclaim_interval`:** no code, and it helps with A, but nothing with B or C, and retries and the pool-deletion trigger would wait as long.

## 5. Tests, fixed before any code

A short criteria file of its own, frozen before the first line. Proposed content:

- **Pass if:** the 45 unit tests of `8fa1b44` pass unmodified; the regression (smoke, r01, r04, r05, r06 ×3, o04, g01) passes; 0 early releases in every scenario by the disk scan and the client-side checker; the release bound of RC_REPORT §1.2 still holds; every deep fsck is clean.
- **New unit tests:** no pass while nothing is due; an entry staged during a scan is released on time; policy shortened, unfreeze and trigger reset start a pass; a list carried over is dropped on a policy change; the guard of step 2, with a delete and a later record of the same epoch and object; an unreadable entry is retried.
- **New scenarios:** a drain of more than 100,000 due entries under client load, with restarts; for dynamic mode, d07 and d09 again (the cap's count, the pool-deletion trigger).
- **Report only:** the overhead legs of Phase 5 again, interleaved this time, and one leg longer than its windows, which Phase 5 never had.

## 6. Cost and what has to be rerun

| | Estimate |
|---|---|
| Size | about 150 lines for steps 1 and 2, in `RVReclaim.cc/.h` and the loop in `OSD.cc`, plus tests (**inferred**) |
| Regression and scenarios | about 1 to 2 days of machine time |
| Overhead legs | about 8 h on a four-OSD cluster; the Phase 5 cluster is up until 3 January |

**In the evaluation, if the fix is adopted** (its session has to confirm; I have not read all of its protocols):
- **To repeat:** performance of the systems with a vault: E2's `rv-full` and `rv-noow` legs, and any other figure of throughput, latency or CPU under `rc-eval`.
- **Not affected:** the baselines (`vanilla`, `vanilla-nodefer`, B1, B3).
- **Probably still valid, but on an older build:** what was retained and restored after attacks. The rules for what is kept and for how long don't change. The paper would have to name both builds, or a few of those runs are repeated on the new one.

**Cut order:** step 3 first, then step 2. Step 1 alone is worth having for vaults whose windows are much longer than an epoch, but it does not help a vault with a backlog.

## 7. Recommendation

1. Ask the evaluation session for the reclaimer lines of E2's `rv-full` logs (§3).
2. Build steps 1 and 2 as a separate series on `8fa1b44`, if the evaluation can still repeat the affected legs. If it can't, report the cost as in DYN_REPORT §11.2, with the cause, and leave the fix as future work.
3. Decide on step 3 after measuring steps 1 and 2 on a vault that is releasing.

**For Vlad to decide:** whether to build it at all, given what must be repeated; and whether it goes under the evaluated build (`8fa1b44`) or only under the dyn build. I recommend the evaluated build: otherwise the paper's overhead numbers don't benefit.

## 8. Update, 2026-12-29: what E2's logs say

Reported by the evaluation session from its existing logs (its figures, not checked by me). Config A: 8 OSDs on HDDs, 2 h windows, `8fa1b44`.

| | `rv-full` | `rv-noow` |
|---|---|---|
| Most entries due at once, per OSD | 727,437 to 1,093,415 | 177,142 to 372,493 |
| Passes that found more than 10,000 due | 26 to 28 of 30 to 32 | 26 or 27 of 27 to 29 |
| Median time per pass of 10,000 | 365 to 384 s | 351 to 362 s |

- **Fault B happens, but costs little there.** The throttle alone needs about 333 s per 10,000 (30 objects, then 1 s). Scan and commits are the other 20 to 50 s, at most about 13 %. So §3 was right that B occurs and step 2 would gain little on config A.
- **The throttle is what lets the backlog grow:** about 27 objects/s per OSD. 1.09 million entries take about 11 h to drain, so entries stay hours past a 2 h window. They are late, never early.
- **Config A shows at most a small cost:** `rv-noow` against vanilla is 1.03, 1.02 and 0.95 for random write, mix and delete. HDDs limit those runs. No step is visible when releases begin, but passes also ran before that, so the split does not isolate them. **Correction, same day:** `rv-noow` also has a vault and runs passes, so its ratio to vanilla doesn't bound their cost. The fairer comparison is `rv-nodefer` against `vanilla-nodefer`: 89 % for random write, 98 % for the mix, 91 % for deletes (the evaluation session's figures). It includes everything ReplicaVault costs, passes among it.
- **Flash is the exposed case** (**inferred**; Phase 5's cluster is config B's layout). The evaluation has not run config B yet.
- **E4 should not build a backlog:** its trace makes 4 overwrites/s and 0.05 deletes/s per pool over 8 OSDs (`notes/eval/e4-protocol.md`, `origin/main`), about 1 entry/s per OSD (**inferred**).
- **Repeating config A's vault legs** takes about 39 h and does not fit before those nodes expire (1 January, 10:09).

**Recommendation, replacing §7:**
1. **Keep config A as measured.** Decide before config B starts, when nothing there has to be repeated. The evaluation session suggests the same.
2. **Build step 1 only.** It removes the whole cost Phase 5 measured. During a backlog, passes come every 6 min instead of every minute or two, so scanning takes a smaller share (13 % on config A).
3. **Drop step 2,** unless E8 (release under load) on flash shows that rescans matter. Step 3 likewise. Step 2 is the only one that needs a new safety argument.
4. **Look at the throttle separately.** RC design §4.5 meant 0.1 s for SSDs; the option's default is 1 s everywhere, and the evaluation's profiles set 1 s. It is a setting, not code. E8 is the place to measure it.
5. If step 1 is not built, config B's figures must be reported with this cost and its cause.
