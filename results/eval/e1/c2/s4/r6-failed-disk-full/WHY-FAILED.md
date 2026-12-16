# c2/s4/r6 (T_d = 3 h): died during RV's restore (2026-12-16), not counted

Started 09:05Z. Attacks complete (incident_done), early-release check passed (no_early), expiry
frozen at T_d; the driver then died at 12:42Z during RV's restore with an empty driver.log. node0's
root volume (63 GB, which held ~/research with ~43 GB of results, mostly RV export scans) was full
at the time. The driver's cleanup unfroze expiry (freeze = false on node1-4). Vlad moved the
repository to /build (1.1 TB) on 2026-12-16. Redone as r6 with tag suffix b (it reached B3).
