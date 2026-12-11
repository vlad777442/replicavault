# E1 c1: B3's designated 24 h run (d24/r1, tag c1r1d24)

Protocol: notes/eval/e1-protocol.md, "B3's designated 24 h run". T_d = 1 h, every system, the incident phase drawn
over 24 h: seed 1040983927, u = 22943 s. The attack (planned 1797021823, 20:43:43Z on 2026-12-11) came 23258 s (6 h 28 min) after B3's
setup checkpoint, before the 00:00 UTC RBD daily snapshot. So every B3 24 h target's newest checkpoint was the setup sync.

**B3 at 24 h, the counted 24 h point:**
- 11/11 targets restored at M0, the setup checkpoint;
- the legitimate write was lost on every target;
- measured recovery point 23443-23971 s (median 23568 s, about 6.5 h).

**The other rows: one extra run at a 24 h-wide phase, not added to the counted runs:**
- **RV:** 11/11 pass (criterion applies, T_d = 1 h).
  - The 8 delete and PG targets came back at M1, keeping the legitimate write, with a recovery point of 0.
  - The 3 overwrite targets came back at M0, with recovery points of up to 227 s (phase in the epoch: 223 s).
- **B3 at 15 min:** all at M0, recovery points of 380-906 s.
- **B3 at 1 h:** all at M0, recovery points of 1836-2723 s.
- **B1, 12 snapshots:**
  - 5 restored at M0, with recovery points of 224-544 s;
  - 4 lost: a2, d, fa2 and s, the attacks that remove its snapshots;
  - a1 refused by Ceph.
- **B0 and B2:** lost everything.

**Freeze latency:** 19.5-26.1 s. Every final fsck was clean.
