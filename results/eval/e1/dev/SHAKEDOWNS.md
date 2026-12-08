## e1.py shakedowns (small scale, T_d = 5 min; not counted)

| Dir | Tag | Result |
|---|---|---|
| shake-1-failed-redeploy | c1r0d | redeploy EBUSY: CephFS still held its pools. Fix: fail and remove every filesystem first |
| shake-1-failed-b3-first-sync | c1r0d2 | B3 24 h copy had no first RBD checkpoint after 1 h: the enable-time mirror snapshot predates node5's peer registration and is never synced. Fix: wait for the peer, one manual mirror snapshot per image (initial sync); node5 cleanup of earlier runs |
| shake-2-failed-b0-flags | c1r0d3 | redeploy EPERM: B0's `nodelete` on the previous run's pools (`b0-safeguards.sh remove` called with no pools). Fix: pass every pool |
| shake-3-failed-freeze-stamp | c1r0d4 | everything up to the freeze ran; the freeze-latency parser failed on a local-offset log stamp. Fix: timezone-aware parsing; that measurement no longer aborts a run |
| shake-4 | c1r0d5 | **first end to end.** RV attempt 1 (`rv-attempt1/`): `vault-scan --export-vault` aborted on an entry name over NAME_MAX (RGW tail), hiding the rest of that OSD's entries (scan_rc=1). Attempt 2 (`rv-attempt2/`, `restore-rv`, same cluster state, inside the window): 10/11 targets; a6f empty because `export --ow-jobs` kept only the last image job per pool. Attempt 3: **11/11 RV targets pass**, every scan ok, every fsck clean, RBD images open and pass e2fsck; freeze latency 4-25 s. Baselines as expected (B0 loses all; B1 loses A2 targets and librados; B2 loses to the bypass; B3 15m/1h/1d restore M0, losing M1). Also fixed: the judge counted unchanged items (M0+M1) as failures; B1 restored A1-on-RBD from a snapshot though `rbd rm` was refused (now reads the live image) |
