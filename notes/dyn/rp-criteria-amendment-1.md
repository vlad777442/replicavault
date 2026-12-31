# Amendment 1 to RP_CRITERIA.md — the throttle sweep, part A

Approved by Vlad on 2026-12-30 ("proceed with recommended"), before any sweep data existed; only smoke runs and a control-only run had been made. `RP_CRITERIA.md` itself is unchanged and stays frozen.

**Why:** in the control-only run (`results/dyn/rp/sweep-design/aa/`) identical windows, spaced as the controls of a round are, differ in p99 by more than 10 % in 3 of 8 pairs. Under the frozen rule a setting would have had a chance of about 40 % to have all its rounds resolved (a rough estimate).

**What changes, in part A only:**
1. **Five rounds** instead of three.
2. A round whose two controls differ by more than 10 % in p99 is repeated, as before. If they still do, **that round is dropped** for this setting and workload.
3. A setting is **unresolved, and not selected, if more than one of its five rounds is dropped for the same workload.** Before: if any was.
4. The medians are taken over the rounds that are kept (four or five).

**What doesn't change:** the 5-min windows, the 70 % load, the limits (median p99 ratio at most 1.10, operations at least 0.98, scanning under 10 %), "the fastest acceptable setting is selected; if none is, 1 s stays", and the whole table is reported, dropped rounds included. The verdict of the frozen rule on the first three rounds is reported next to it.
