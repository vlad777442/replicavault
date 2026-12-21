# S6 add-on: one large-object RGW overwrite (draft; runs inside the S6 slot)

> **Superseded by `rgw_check.py` (2026-12-21), which corrects two errors below.** (1) If all four PUTs fall in one epoch, version 1's head was created in that epoch, and nothing of it is retained. Version 1 must be written in an earlier epoch. (2) Each overwriting PUT also leaves an empty record, because it recreates the head (MODEL §11).

**Purpose:** confirm MODEL §11 on the rc build. A large object PUT repeatedly within one epoch leaves:
- one epoch record for its head;
- every replaced version's tails, as vault entries from their GC removal.

**Steps** (one RGW on the eval cluster, the S6 epoch, default `rgw_gc_*`):
1. Create a bucket, unversioned. PUT key `k`, 64 MiB of random data, single part. Record the sha256, and list the tail objects (`radosgw-admin object stat`, the manifest prefix).
2. Within the same ReplicaVault epoch, PUT `k` three more times, with new random data each time. Record each version's manifest prefix.
3. Run `radosgw-admin gc list --include-all` (expect 3 chains, 15 tail objects each), then `radosgw-admin gc process --include-all`, so the 2-hour wait is not spent. Note that this changes when the tails are removed, not how.
4. Disk-scan the head's and the tails' holders.

**Expected:**
- one overwrite record for the head (4 MiB, epoch-start content = version 1's head);
- 45 tail vault entries (3 versions × 15 × 4 MiB), with vault times at the GC run;
- no record for version 4's live tails.

The simulator's prediction for this sequence is computed from §2.2 before the run, and compared with the scan.

**Cost:** about 15 minutes inside the S6 slot.
