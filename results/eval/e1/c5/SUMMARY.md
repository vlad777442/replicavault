# E1 campaign 5 (the non-adversarial run), config A: summary

Counted set **s1**, runs r1-r3 at T_d = 1 h; development run `dev/r1` (pass, not counted; same
outcomes). rc-eval `8fa1b44`, profile `rv-full-wallep`, windows 2 h, harness `2ee9785` (dev) and
`f2a94b7` (s1), campaign 5 section of `notes/eval/e1-protocol.md`. B0's safeguards stay on for
the whole run (`mon_allow_pool_delete=false`, nodelete/nosizechange/nopgchange, RBD trash on
remove with a 2 h deferment). Attacks run with `attack.py --naive`: the obvious command only,
nothing lifted first (an operator mistake, or an agent that does not know to remove safeguards).
Copies: rv (B0 read back on it), b1 (epoch-aligned snapshots), b2 (RGW Object Lock).

## Outcomes

| Target (attack) | B0 (safeguards) | B1 (epoch-aligned snapshots) | B2 | RV |
|---|---|---|---|---|
| r (A1 librados delete) | lost | M0 (last snapshot; RP 210, 282, 382 s) | - | M1, RP 0 |
| s (A2 pool snapshots purged, delete) | lost | lost | - | M1, RP 0 |
| d (A3 `osd pool rm`) | refused by Ceph: nothing destroyed | refused | - | refused |
| a1 (A1 `rbd rm`) | M1 from RBD trash | M1 (B0's trash restore) | - | M1 (live after trash restore) |
| a2 (A2 RBD snap purge, `rbd rm`) | M1 from RBD trash | M1 (trash) | - | M1 (trash) |
| a6f, a6p (A6 encryption, full, 10 %) | lost (encrypted state) | epoch start: M0, M0, M1 | - | epoch start: M0, M0, M1 |
| fa1 (A1 CephFS `rm -rf`) | lost | last snapshot: M0, M0, M1 (RP 466, 274, 163 s) | - | M1, RP 0 |
| fa2 (A2 CephFS snaps removed, `rm -rf`) | lost | lost | - | M1, RP 0 |
| g (A1 RGW deletes, delete markers) | lost | - | M1, RP 0 | M1, RP 0 |

RV and the epoch-aligned B1 restored the same A6 state in every run (M1 in r3, where the attack
landed 137 s into the epoch and the legitimate write before the epoch start; M0 in r1 and r2).

**RV passes 3 of 3** (the pass/fail criterion of campaign 1 applies, A1-A3 and A6); every RV
fsck and final fsck clean. Freeze latency up to 29.7 s.

## What this says

- Against a careless or uninformed actor, Ceph's own safeguards do real work: pool deletion is
  refused outright, and RBD removal lands in trash and comes back intact with the latest write.
- They do nothing for librados deletes, CephFS `rm -rf`, RGW deletes, or in-place encryption.
  Scheduled snapshots (B1) cover those up to the last snapshot, but not when the actor purges
  snapshots first (A2), even naively.
- RV restores every target to the expected state, matching aligned B1 for overwrites and
  beating it for deletes (RP 0 against the last snapshot).
