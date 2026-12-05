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

## Verified on the cluster (2026-12-05, `results/eval/phase2/b5/`)

Deployment: `create-cluster.sh A5 vanilla`, fsid `14410fc3…`.
- Each OSD partition holds a VG `rvb5-<label>` with a thin pool of 95 % of it. The OSD's thin LV is 60 % of the pool (570 GiB on an HDD partition); the rest holds what snapshots keep.
- OSDs use `/dev/mapper/rvb5top-<label>`. BlueStore sees the same device classes as config A: data rotational, DB not (`ceph osd metadata`). `rv-b5 up` copies the disk's rotational flag to the stacked devices, because BlueStore fixes part of its tuning at mkfs.

`baselines/b5-verify.sh`:
1. Pool `b5v`, 200 objects of 64 KiB, manifest M0.
2. Under a `rados bench` write load, one frozen snapshot per host, all four at once.
3. Every b5v object deleted.
4. `b5-restore.py` from that snapshot. **200 of 200 objects recovered, all matching M0**, in 366 s. With a deep fsck of every OSD's snapshot pair (`--all-osds`; the first run's fsck flag was wrong and did not run): **8 of 8 `fsck success`** (7–11 s each), 200/200 again, 398 s.

Freeze per host (all four devices):
- 1.70–1.86 s with the four `lvcreate` run one after another;
- **0.41–0.48 s with them in parallel** (one VG per device, so no shared lock). This is the version kept: rule 7, the stronger cheap configuration.

Under the write load, the maximum latency was 2.43 s with serial snapshots and 1.86 s with parallel ones.

Schedule (`baselines/b5-schedule.sh install 2min 2`, about 6 min): a root systemd timer per host ran `rv-b5-auto` every 2 min and kept the newest 2 `auto_` tags (log `/var/log/rv-b5.jsonl`). Freezes were 0.41–0.42 s. Hosts are not synchronized with each other, as with an operator's per-host cron.

Scope of the restore: object bytes only (`ceph-objectstore-tool get-bytes`), not xattrs or omap, and not an application-level restore of an RBD image or a file system.
