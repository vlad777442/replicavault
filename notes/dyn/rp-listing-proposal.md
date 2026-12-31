# Proposal: pace the listing, and what the sweep compares with

**Status:** approved on 2026-12-31 with conditions; what holds is `rp-criteria-amendment-2.md`.

## What was found (Phase 5 cluster, 1.2 to 1.5 M held entries per OSD, 5-min runs)

p99 in ms; every run is listed.

| | write | mix |
|---|---|---|
| no pass at all | 9.6, 9.0 | 10.0, 9.5 |
| listing as built (1,024 names, no pause) | 52.7, 46.9, 54.3, 64.2 | 32.4, 33.2, 30.0, 32.4 |
| prototype: 1,024 names, 8 ms pause | 29.2 | 14.1 |
| prototype: 128 names, 1 ms pause | 32.1 | 16.3 |
| **prototype: 128 names, 5 ms pause** | **12.5** | **12.4** |
| releasing at 0.1 s, listing as built | 27.7, 25.0 | 14.2, 13.7 |

Evidence: `results/dyn/rp/listcost/`, `lockwait/`, `listpause/`. Mechanism: each page holds the meta collection's lock shared (`BlueStore.cc:13484`, verified); every write that touches an overwrite record needs it exclusively (`BlueStore.cc:18929`, `19046`, `19290`, `19359`, verified). Pauses remove most of the cost, which supports that (inferred: the traced lock isn't named).

## Proposed change

1. **Code** (`src/os/RVReclaim.cc`, only with the option on): the names listing takes 128 names a page and pauses 5 ms between pages. Both as startup, locked options. The pause ends early on shutdown and on a policy change. A unit test, and a planted bug that skips the pause.
2. **Sweep A, reference:** keep the approved rule (p99 at most 1.10 of the two frozen controls), and add to every round one run without any pass, *reported, not judged*. The ratio is then the cost of releasing, and the extra run shows the total.
3. **Scanning share, meaning:** count the time spent listing without the pauses, still under 10 %, and report the elapsed time next to it. Counted with its pauses, a listing of this vault takes 49 to 73 s and would fail the 10 % by definition, although clients hardly notice it.
4. **Repeat on the new build:** all unit tests and planted bugs with the option off and on; rp01 to rp06 and the dynamic scenarios with the option on. The regression runs only once, on the new build. The rp runs with the option off stand: that path doesn't change.

## What it costs

- A listing takes about 45 to 58 s per million names instead of 3 s. **Corrected:** the bound is two listings + the longest gap (120 s) + the time to release 10,000 entries. At 45 s per million, 10 min hold up to about 1.6 M entries per OSD at 1 s, 4.2 M at 0.3 s, 5.0 M at 0.1 s and 5.2 M at 0.03 s (computed). The first version said "roughly 10 M"; it left out the second listing and the release.
- At 0.1 s, releasing itself probably still costs more than 10 % in p99 on writes. The rule then leaves 1 s.
