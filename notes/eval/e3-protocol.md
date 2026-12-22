# E3 protocol, config A (written 2026-12-21, before any E3 measurement)

Question: how much slower are sequential reads of an RBD image after random overwrites, on RV (redirect: overwritten extents go to new places) and on vanilla (in place)? Report only; the expected direction is in `EVAL_CRITERIA.md`. Driver: `scripts/eval/bench/e3.py`; results in `results/eval/e3/A/<system>/r<k>/`.

- **Systems:** `vanilla` and `rv-full` (rc-eval, rv-full-wallep), 5 replicates each, alternating.
- **A replicate is independent:** a new cluster, a new 100 GiB image. Every replicate of both systems has the same PG placement (`results/eval/e3/A/layout.json`, saved by the first one; the driver stops if any PG differs). Changed 2026-12-22, before any E3 run, from redeployed OSDs with the balancer: that could give each replicate another placement, as E2's smoke test showed. Repeating reads of one aged image would measure the reader, not the fragmentation.
- **Points:** `p0` after the sequential fill; `p1` and `p3` after 1 and 3 epochs (10 min each) of 4 KiB random overwrites; `prel` (RV only) after every record is released.
- **Equal damage:** overwrites run at a fixed rate, the same for both systems, so each image takes the same number. Unthrottled, the faster system would fragment its image more. The rate is about 75 % of the slower system's unthrottled 4 KiB random-write IOPS in E2, and is **filled in here before the first replicate**: rate = **400 IOPS** (vanilla, the slower system, has a median of 538; set 2026-12-22, before any E3 run). A phase that misses 98 % of its rate is flagged.
- **Each point:** OSD caches dropped (`ceph tell osd.N cache drop`), then sequential read at 1 MiB and at 64 KiB (30 s + 120 s, from the start of the image). BlueStore's allocator score is recorded.
- **Windows 1 h / 1 h** (`policy-e3.conf`) instead of 2 h: longer than the overwrite phase and its reads, so nothing is released before `p3` is read (checked per run). `prel` is read 75 min after the last overwrite.
- **Release is checked on disk:** after `prel`, every OSD is stopped, deep-fscked and scanned; no entry of the image's pool may be left. A replicate with entries left has no valid `prel`.
- **Cost:** about 2 h 20 min per RV replicate, 1 h 10 min per vanilla replicate: about 17 h, more than the plan's 10 h, because the replicates are independent.
