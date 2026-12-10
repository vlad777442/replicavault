# s2 run 6 (tag c1r6s2, T_d = 3 h): driver crash in the harness, not an RV result

The run completed setup, the drawn incident phase, the legitimate writes and every attack
(driver.log, incident_done at 1796870392). It then crashed building the early-release
manifest (rv-early.py expect for c1r6s2-rv-r): FileNotFoundError on destroyed-rv-r.json.

Cause: a harness bug since 5e80b36. The destroyed-name list is written lazily by the restore
checks (check()), but the early-release manifest is built before any restore. Only T_d > 2 h runs
build the manifest, so runs 1-5 (T_d = 1 h) never reached it; this was its first use in a full run.
No restore, freeze or judging ran, so there is no RV, B1, B2 or B3 outcome for this run.

Fix: e1.py destroyed_file() writes the list (the target's M0 items, the same as check() used)
on first use, from both places. Tested on a copy of this run's state: the manifest builds for
r (40 entries), s (20), o (30), d (8).

Run 6 redone as tag c1r6s2b (node5's compliance buckets for c1r6s2 cannot be deleted for 7 days),
in results/eval/e1/c1/s2/r6, with a fresh phase draw. Files of this attempt kept as found.
