# B3: what the testbed shows (V1–V5 of plan.md §2)

Ceph 19.2.3 release builds, 2026-12-04. Primary (`183e4885…`, rc) and the second cluster on node5 (`7d9cef2f…`, vanilla). Pool `v1test`, small images, snapshot-based `rbd-mirror`, the daemon on node5, bootstrap `--direction rx-only`.

| # | Question | Result |
|---|---|---|
| V3 | Does the primary hold a node5 credential? | **No.** The primary lists no peer site after the bootstrap. Its config-key store holds only its own `peer_client_id` and `site_name`. With the daemon running, the primary lists node5 as a `tx-only` peer with an empty key and no MON address |
| V1 | Can node5 snapshot the mirrored image? | **No.** `rbd snap create` fails with "Read-only file system" |
| V1b | Can node5 clone the mirror snapshot (clone format 2, `--snap-id`)? | It succeeds, but the **clone's contents do not match the source**. Seen on 3 of 3 images with a source hash, with and without `object-map`. An image's first clone read as all zeros. The image head matched the source each time it was compared with it. Cause not established |
| V1c | Can node5 copy the image to another image? | **Yes.** `rbd cp` of the idle image matched the source |
| V2 | What happens when the primary image is deleted? | **`rbd-mirror` deletes node5's image too** (daemon log: "remote image no longer exists: scheduling deletion"). It was gone within 30 s. The independent copy survived |
| V2b | The attacker demotes the primary image, then promotes and overwrites it | Demoting **stops** the sync ("remote image is not primary") and leaves node5's data as it was, so an attacker can silently stop the copies and the recovery point ages. After promoting again, the overwrite reaches the mirror. The saved checkpoint was unaffected. A resync is requested on node5, by node5's admin (not tested) |
| V4 | Where does `cephfs-mirror` store the remote key? | **In the primary's config-key store, in plain text** (`cephfs/mirror/peer/cephfs/<uuid>`: node5's fsid, MON address and the key of `client.mirror_remote`), readable with the primary's admin keyring. That user has `rwps` on node5's filesystem, as the documentation sets it up. **Using only the primary's admin keyring, without root anywhere, the attacker deleted a file in node5's mirrored directory and removed node5's mirrored snapshot** (below). `cephfs-mirror` is push-based, so the source must hold the remote's credential |
| V5 | Is a known checkpoint restorable after another sync cycle? | RBD: **yes**, with the history below: 3 of 3 checkpoints matched the source's checksums after two more syncs and after deletion of the primary image. The mirror itself keeps only the newest snapshot. RGW, raw RADOS and CephFS (pull): **yes** (below) |

## What this means for B3

- **The mirror alone does not survive A1.** An operator needs a history on node5 that the primary cannot reach. B3 is configured with one, as CLAUDE.md asks.
- **Design:** after each completed sync, node5 copies the image's head into a separate, node5-owned image and snapshots that image. Only changed blocks are written, so the history costs deltas, not full copies. A copy is kept only if the mirror was idle before and after it and no new mirror snapshot appeared in between. Otherwise it is retried.
- Every checkpoint is verified against the source's checksum in the non-attack restore test, before any attack.
- Not used: clones of mirror snapshots (V1b).

## The RBD history tool

`scripts/eval/baselines/b3-rbd-checkpoint.py`, run on node5 after a sync. It writes only changed 4 MiB blocks into `b3hist/<pool>.<image>` and snapshots it. Cost in the test: 52–64 MiB per checkpoint of a 256 MiB image. `source_time` is the primary's snapshot time, from mirror status; `completed` is when the copy finished. Each checkpoint reads the whole image once, on node5 only.

## CephFS: `cephfs-mirror` is not a separate admin domain (V4, 2026-12-05)

Set up as the Ceph documentation describes (`scripts/eval/deploy/add-cephfs.sh` on both clusters; MDS node2 + standby node3, and node5):
- on the primary: the `mirroring` module and a `cephfs-mirror` daemon on node1 (`client.cephfs-mirror.node1`);
- on node5: `ceph fs authorize cephfs client.mirror_remote / rwps`, then `peer_bootstrap create`;
- on the primary: `peer_bootstrap import`, then `snapshot mirror add cephfs /data`.

`/data` (20 files, snapshot `s1`) reached node5 with `s1`. Then, from node0, with nothing but the primary's admin keyring:
1. `ceph config-key get cephfs/mirror/peer/cephfs/<uuid>` returned node5's fsid, MON address and `client.mirror_remote`'s key;
2. a libcephfs client with that key connected to node5's cluster. Its first unlink was refused, by a POSIX permission check: it ran as an unprivileged local user. With `client_mount_uid = 0` in its config (no local root needed; the cap has no `root_squash`), it **unlinked `/data/f00` and removed the snapshot `/data/.snap/s1` on node5**. node5's admin confirmed both were gone.

So B3 built on `cephfs-mirror` answers to the primary's admin, as the same-authority baselines do. Restricting the peer's caps does not help: the daemon needs `s` to create the mirrored snapshots and `w` to write. **A separate admin domain for CephFS needs a pull**, as for RGW and raw RADOS: node5 reads the primary with a read-only CephFS key and keeps its own snapshots. CLAUDE.md rule 7 asks for the stronger configuration when it is cheap. This changes the B3 row the plan describes, so it is reported to Vlad (notes/log.md).

**The pull, built and verified (2026-12-05).** `scripts/eval/baselines/b3-cephfs-checkpoint.py` on node5, with `b3-cephfs-setup.sh`. node5 mounts the primary's filesystem read-only with ceph-fuse, as `client.b3fsread` (`fs authorize ... / r`: no write or snapshot rights). It runs `rsync -a --delete` into node5's own filesystem under `/b3/<dir>`, then takes a node5 snapshot, `.snap/cp-<source time>`.
- Test on `/wl` (40 files of 150 KB): checkpoint; 10 files partly overwritten; checkpoint. Then the attack on the primary: every snapshot of `/wl` removed, then `rm -rf`. Then a third checkpoint.
- Result: the attack propagated to node5's head and its third snapshot (40 of 40 files missing). The first two snapshots restored exactly M0 and M1.
- Under the scheduler at a 1-minute interval: 6 checkpoints in 3 minutes, no alert.
- Credentials: the primary holds only `client.b3fsread` and `client.b3export`, its own read-only users, and nothing for node5.
- After the V4 test, the `cephfs-mirror` peer was removed from the primary, the daemon stopped and node5's `client.mirror_remote` revoked, since its key had leaked.

Checker output: `results/eval/phase2/b3-cephfs/`.

## Schedules and stopped-sync detection (2026-12-05)

Scripted: `b3-install.sh` (tools, node5's `rbd-mirror` daemon, history pool, `b3-scheduler.service`), `b3-rbd-setup.sh` (one-way peer bootstrap per pool; per image, snapshot mirroring and the primary's `rbd mirror snapshot schedule`), `b3-rgw-setup.sh`, `b3-rados-setup.sh`. The scheduler on node5 checkpoints RBD after every newly completed mirror snapshot, and runs the RGW and RADOS syncs at their interval. `b3-scheduler.py status` raises an alert for any target whose newest checkpoint is older than two intervals.

Test at a 1-minute interval (scaled), 2026-12-05: RBD image `b3s/img` (1 GiB, ext4), bucket `b3u`, pool `b3r`. Over 4 minutes: 3 RBD checkpoints (the mirror snapshots fall on minute boundaries; each checkpoint took about 28 s, most of it waiting for a fresh mirror status), 6 RGW and 7 RADOS syncs, no alert. The RBD checkpoint's sha256 equalled the primary image's. Then the attacker's way to stop RBD syncing without demoting: `rbd mirror snapshot schedule rm` on the primary. **Within 3 minutes the scheduler raised the alert** (newest source 221 s old, limit 120 s). An idle image still gets a mirror snapshot every interval, so the alert does not fire on idle images. Log: `results/eval/phase2/b3-sched/`.

**RBD restore path** (`b3-rbd-restore.sh`): node5 exports the history snapshot, node0 streams it into a new primary image. The latest checkpoint of `b3s/img` (1 GiB) restored in 4.0 s. It opened, `e2fsck -fn` was clean, and it matched M0 exactly, by file and by image object.

node5 needed `mon_max_pg_per_osd = 500`: the RGW pools alone took most of the default 250 PGs per OSD on 4 OSDs. Now in `secondary/create.sh`.

## RGW (2026-12-05)

RGW on both clusters (`scripts/eval/deploy/add-rgw.sh`: node4 for the primary, node5), default zone. **Design:** node5 pulls each primary bucket with `rclone sync` (`scripts/eval/baselines/b3-rgw-checkpoint.py`), as the primary user `b3reader`. That user owns nothing; the bucket owner grants it read through a bucket policy. The copy goes into node5's bucket `b3-<bucket>`, with Object Lock in COMPLIANCE mode, 7-day default retention, owned by node5's user `b3vault`. A primary overwrite or delete becomes a new version or a delete marker on node5. Locked versions stay, so a checkpoint is restored with `rclone copy --s3-version-at <completion time>`. Credentials: node5 holds only `b3reader`'s keys for the primary; the primary holds nothing for node5.

| Test | Result |
|---|---|
| Two checkpoints (50 objects; then 10 overwritten), then the primary bucket deleted (`bucket rm --purge-objects`, `gc process --include-all`) | Each checkpoint restored exactly its manifest (M0, M1). The sync after the deletion **failed** (no source bucket), so nothing propagated |
| A10-style: 40 objects, checkpoint, then the attacker keeps the bucket, overwrites all 40 and deletes 20 | The next sync **propagated** it (20 copied, 20 deleted). The latest checkpoint holds the attacker's state (20 overwritten, 20 missing). The earlier checkpoint still restored all 40 matching M0 |
| node5's own S3 user deletes a locked version, with and without `BypassGovernanceRetention`, or shortens its retention | All refused (AccessDenied). Only node5's admin, through `radosgw-admin` or RADOS, could remove them; that is the separate admin domain B3 trusts |
| The primary's admin suspends `b3reader` | The sync fails and is logged; `status --interval` raises the alert (exit 2) |

So for RGW, B3 behaves as CLAUDE.md expects: the latest state can carry the attack, but every completed checkpoint inside the lock period is restorable. Restoring a 40-object checkpoint to node5's disk took 0.2 s; restore into the primary is timed in E5. Checker output: `results/eval/phase2/b3-rgw/`.

## Raw librados pools (2026-12-05)

**Design:** node5 holds a read-only cephx key for the one primary pool (`client.b3export`: mon `allow r`, osd `allow r pool=<pool>`; `/etc/ceph/primary/` on node5). Its tool, `scripts/eval/baselines/b3-rados-checkpoint.py`, runs `rados export` of the pool and uploads the dump into node5's bucket `b3-rados`, which has Object Lock in COMPLIANCE mode for 7 days. **Each checkpoint is a full export**, because Ceph has no incremental export for librados pools, so B3's history cost for raw pools is one pool size per checkpoint. The export is not a point-in-time snapshot: an object changed during the export may be in either state. Restore: fetch the dump (checked against its sha256), `rados import` into a new pool, read back.

| Test (pool `b3r`, 60 objects of 300 KB, one xattr, one omap key) | Result |
|---|---|
| The read-only key tries `rados rm` | Refused (EPERM) |
| Checkpoint, 15 objects overwritten, checkpoint, then the attack (every object zeroed, 30 deleted), then a third checkpoint | The third checkpoint holds the attacker's state (half the size). Restoring the first two into new pools gave exactly M0 and M1 (60 of 60 objects each). The xattr and the omap value came back too |
| Cost and time for 18 MB | Export and upload 1.3–2.9 s; fetch 0.6 s; import 1.0–1.1 s |

The raw-RADOS cells of E1 and E5 can therefore include B3, not RV only.

## State left behind

Empty pools `v1test` (both clusters) and `b3hist` (node5); RGW on node4 and node5 with users `wl`, `b3reader` (primary) and `b3vault` (node5); buckets `b3t` (deleted) and `b3u` on the primary; locked buckets `b3-b3t`, `b3-b3u` on node5 (locked for 7 days, removed only with node5's pools); pools `wltest`, `b3r` and its two restore pools, `b3s` (mirrored; schedule removed) on the primary; `b3-scheduler.service` running on node5 with an empty schedule; CephFS `cephfs` on both clusters (`/data` and an empty `/wl` on the primary; `/data` and `/b3/wl` with 3+6 snapshots on node5); `cephfs-mirror` disabled, its peer removed and `client.mirror_remote` revoked; `client.b3fsread` on the primary; `client.b3export` (read-only, pool `b3r`) and its key on node5 in `/etc/ceph/primary/`; locked bucket `b3-rados` on node5; the mirroring peer, `client.node5` and the running `rv-ceph@rbd-mirror.node5`. The primary is redeployed before P0.
