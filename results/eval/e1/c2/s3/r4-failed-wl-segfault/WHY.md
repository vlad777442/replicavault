# s3/r4 first attempt — wl.py segfault at exit, before any attack (2026-12-14)

Setup and redeploy (rc-eval 8fa1b44, checked) completed; during the workload write,
`wl.py rados-write --pool c2r4s3-b3h-p5` printed "wrote 300 objects" (its manifest was
saved in full) and then died with SIGSEGV (rc=-11): dmesg shows the fault in librados's
`safe_timer` thread. wl.py never shut down its Rados handle, so Python finalized while
librados threads were still running. No attack ran; the B3 scheduler had no state for
the tag, so r4 was rerun under the same tag after the fix (wl.py connect() closes its
ioctxs and shuts the handle down at exit; 10/10 write rounds plus modify and read clean).
