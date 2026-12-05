Harness smoke tests (2026-12-05, rc-eval config A, fsid 93d06126…): 5 s warm-up, 15 s measured, small targets.
These check the plumbing; they are NOT measurements and must not be plotted.
- bench-smoke:  all 17 workloads ran and wrote their files. Found: RGW client-bound (16 boto3 threads
  in one process, about 200 ops/s), and device writes during read runs.
- bench-smoke2: RGW with 16 processes (PUT 604/s, GET 2,222/s) and the settle step. Read runs still
  saw writes: a PG autoscaler merge (128 -> 32 PGs) was backfilling.
- bench-smoke3: autoscaler off. Read runs wrote 0.2-8 MB.
