# ReplicaVault PG-level destruction — pre-registered criteria

- Date: 2026-10-27
- Base commit: `33b89ae8660c5816e494890c1be5d1f987232599` (Ceph branch `replicavault-zc`). PG-destruction work is on branch `replicavault-pgd`, created from it.
- Source: `CLAUDE.md` (PG-level destruction phase), Phase 3 template, filled in from the design in `notes/pgd/design.md` as decided by Vlad on 2026-10-27 (`notes/log.md`):
  - pool deletion is retained by **retiring the PG collection** (design §4 option (c)) on **every OSD that holds the PG** (§3), in both removal loops (`PG::do_delete_work` and `OSD::recursive_remove_collection`);
  - stray and size-reduction retention depends on the g06 vanilla attack test (decision 1);
  - the sole-owner unshare (proposal §4.8) is pulled into this phase (decision 3).
- This file is frozen after its first commit.

Definitions used below:
- **holder:** an OSD that has the PG's collection on disk when the pool is deleted, including an OSD that is down at that moment and starts afterwards.
- **retired collection:** a PG collection that the pgd build has marked retired (with ordinary state: a pgmeta omap key or a meta object, no new prefix or encoding), recording pool id, pool name, epoch and reason, and has not removed. For pool deletion, a "vault entry" of an object is the object as it is stored in the retired collection.
- **landed mid-deletion (g03):** the killed OSD's log shows that, at the kill, it had retired at least one but not all of its PGs of the deleted pool.

```
PG-level destruction gate

Pass if all of the following hold on the pgd build:
- Pool deletion (g01-g04): every object present in the pool when it was
  deleted has an intact vault entry, matching the client-side checksum
  (data, xattrs, omap), on every holder of its PG (a retired collection on
  each holder), in every run, including an OSD down during the deletion that
  starts afterwards (g02) and OSD kills that land mid-deletion (g03: at least
  10 runs, at least 5 of them landed mid-deletion; every run records where its
  kill landed).
- Retired collections stay put: after every OSD of the cluster has restarted
  at least once, every retired collection is still present with all its
  objects intact, no OSD instantiates a PG for the deleted pool, and the
  cluster reaches HEALTH_OK (g01, g02).
- Restore: every retired object of a deleted pool can be restored into a new
  pool with matching data, xattrs and omap (g01, a sample of at least 200
  objects, read from a retired collection with the OSD stopped).
- Size reduction / stray removal: g06 runs on vanilla first, testing
  (i) size 1 + osd lost + force-create-pg and (ii) mark_unfound_lost delete.
  If no sequence destroys the only copy of an object, v1 has no stray or
  size-reduction retention, the report says so, and this condition is met by
  that g06 result. If a sequence does destroy the only copy, then on the pgd
  build every object that sequence destroys on vanilla has an intact vault
  entry (per-object move with copy fallback) on the OSD that held the only
  copy, in every g06 run (at least 5 runs per sequence).
- Sole-owner unshare: the new RVMoveTest cases pass (snapshot, overwrite,
  purge, trim, then move: the move succeeds without copying and deep fsck is
  clean; with a live snapshot: the move still refuses), together with every
  existing RVMoveTest case; and k02's purged-snapshot variants (25 % and 2 %
  overwrite) have a copy share of at most 5 % of vault entries, with every
  entry intact and deep fsck clean.
- Allocator: after pool deletion, a crash and a disk fill, no vault extent is on
  the persisted free list, and deep fsck is clean (g07, at least 10 runs).
- Full regression (smoke, s01-s12, a01-a05, c01s, c03s, c04 A/B s, z01 x10,
  z02-z06, k01, k02) passes on the pgd build.
- No on-disk format change.

Fail if any object present at deletion lacks an intact entry, if any fsck error
cannot be explained and fixed, if any clone of a live snapshot is lost or
corrupted by the sole-owner unshare, or if the change requires an on-disk
format change.

Report only (no threshold): pool-deletion wall time and RocksDB growth against
vanilla at scale (g05: at least 100,000 small objects plus some large ones on
this node, with DB files sized to fit; 1M objects waits for the multi-host
cluster); and the downgrade caveat (a vanilla OSD booting on retired
collections deletes them), shown by test.
```
