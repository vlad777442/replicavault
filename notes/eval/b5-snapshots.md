# B5: root-taken LVM thin snapshots under the OSDs — how to make them consistent

Plan §2: OSDs on LVM thin volumes (data and DB), snapshots taken by root on a schedule. In config A an OSD's state spans two devices (data on an HDD partition, DB/WAL on the SSD), so the two snapshots must be taken at one instant.

## Why neither device can go first

BlueStore writes data, then commits the metadata that refers to it in RocksDB (on the DB device).
- **Data first, then DB:** the DB snapshot can refer to data written after the data snapshot: those objects fail their checksums.
- **DB first, then data:** after the DB snapshot, deferred writes (small HDD writes, committed to the WAL first) are applied in place, and freed extents are reused. The later data snapshot then holds bytes that the snapshotted metadata maps to other contents.

So both devices must be frozen together.

## What does not work: suspending the thin volumes themselves (tested 2026-12-05, node0, loop devices)

`dmsetup suspend` on both thin LVs, then `lvcreate -s` on each: LVM's snapshot path suspends the origin itself and its counter went below zero ("Attempted to decrement suspended device counter below zero"). The pool's transaction id then disagreed with LVM's metadata ("Thin pool has unexpected transaction id 1, expecting 2"), and every later snapshot failed. Unsafe.

## What works (tested 2026-12-05, same setup)

- Each OSD device is a dm-linear device stacked on its thin LV (`dmsetup create … linear /dev/<vg>/<lv> 0`); the OSD's `block` and `block.db` point at these.
- Snapshot = `dmsetup suspend` both top devices (the OSD's I/O stops on both), `lvcreate -s` on each thin LV, `dmsetup resume` both. LVM never sees a suspension it did not make.
- LVM must scan only the PVs (`--config 'devices { global_filter = [ "a|<pv pattern>|", "r|.*|" ] }'`). Without it, its device scan opens the suspended top devices and blocks until they resume. Seen: a 200 s hang, ended by resuming them by hand.
- Check: a writer that writes counter i to A, then i to B (O_DIRECT, O_SYNC), modelling data-then-commit. Five snapshot pairs under that load: B was never ahead of A (A = B or A = B + 1). Freeze time 0.56–0.65 s per pair.

The OSD's I/O stalls for that freeze, once per OSD per interval. B5's E2 overhead includes it.

## Still to verify on an OSD before B5 is used

- A restored snapshot pair passes `ceph-bluestore-tool fsck --deep` (plan §2: confirmed by a fsck of a restored OSD before use).
- `ceph-objectstore-tool` extracts objects from it, matching the client manifest (object-level restore only).
- Deploy: thin pools on the OSD partitions (prep for B5 only; the other systems keep raw partitions, so B5 runs on its own deployment).
