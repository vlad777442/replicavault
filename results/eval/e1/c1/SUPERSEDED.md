# Superseded: r1-r5 (tags c1r1b, c1r2-c1r5), T_d = 1 h

Superseded on 2026-12-09 by the protocol amendments in notes/eval/e1-protocol.md ("Amendments
before counted runs 1-10"): B1 now keeps 12 snapshots (matched horizon) and the incident phase is
drawn per run. The counted runs 1-10 are in s2/. These files are kept unchanged.

Still reported from these runs:
- **Sensitivity result for B1:** "B1 with 1 h of history loses to detection at 1 h through its
  own schedule" (6 snapshots at 10 min; every pre-attack snapshot trimmed before T_d).
- **B1's a1** is "attack refused by Ceph (`rbd rm` of an image with snapshots)", not a B1
  restore; SUMMARY-td1h.md's table lists it as M1 (live).
- **RV measurements** (fixed phase: overwrite attack 24 s after an epoch start), as in
  SUMMARY-td1h.md: freeze latency, from the root's policy change to every OSD's frozen line,
  at most 11.1, 12.6, 24.4, 25.6 and 17.1 s (r1-r5; 11-26 s); RV restore 584-597 s
  (~590 s), each OSD down at most 45.6-51.3 s (<= 51 s).
