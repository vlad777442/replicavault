# E1 c1: vanilla B0 confirmation run (v/r1, tag c1r1v)

Protocol: notes/eval/e1-protocol.md, "The vanilla B0 confirmation run". The cluster was redeployed on vanilla v19.2.3
(c92aebb), profile `vanilla`: all 8 OSDs reported that version (driver.log `build_checked`). T_d = 1 h; the phase was drawn
over 1 h as in the counted runs (phase in the 600 s epoch: 376 s).

**B0, with Ceph's safeguards on every pool, removed by the attacker:**
- lost all 11 targets:
  - deletes and pool/PG destruction: missing;
  - overwrites (a6f, a6p, o): destroyed state, matching neither M0 nor M1.
- This is the same as B0 in every rc-eval run (s2 runs 1-10, d24). B0's row does not depend on the build.

**B2 on vanilla:** RGW's compliance Object Lock bucket, bypassed through RADOS. Lost its bucket (12/12 missing), the same
as on rc-eval.

**Final deep fsck:** clean on every OSD.

The batch printed "STOP RV export incomplete (tool); fsck not clean". That was a false alarm from the batch checker: it
read the RV restore fields, which this run does not have. The checker now skips them when mode is vanilla-b0.
Re-checked against this run and earlier runs: OK.
