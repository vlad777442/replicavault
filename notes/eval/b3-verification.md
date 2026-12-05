# B3: what the testbed shows (V1–V5 of plan.md §2)

Ceph 19.2.3 release builds, 2026-12-04. Primary (`183e4885…`, rc) and the second cluster on node5 (`7d9cef2f…`, vanilla). Pool `v1test`, small images, snapshot-based `rbd-mirror`, the daemon on node5, bootstrap `--direction rx-only`.

| # | Question | Result |
|---|---|---|
| V3 | Does the primary hold a node5 credential? | **No.** The primary lists no peer site after the bootstrap. Its config-key store holds only its own `peer_client_id` and `site_name`. With the daemon running, the primary lists node5 as a `tx-only` peer with an empty key and no MON address |
| V1 | Can node5 snapshot the mirrored image? | **No.** `rbd snap create` fails with "Read-only file system" |
| V1b | Can node5 clone the mirror snapshot (clone format 2, `--snap-id`)? | It succeeds, but the **clone's contents do not match the source**. Seen on 3 of 3 images with a source hash, with and without `object-map`. An image's first clone read as all zeros. The image head matched the source each time it was compared with it. Cause not established |
| V1c | Can node5 copy the image to another image? | **Yes.** `rbd cp` of the idle image matched the source |
| V2 | What happens when the primary image is deleted? | **`rbd-mirror` deletes node5's image too** (daemon log: "remote image no longer exists: scheduling deletion"). It was gone within 30 s. The independent copy survived |
| V2b | Demote and resync | not tested |
| V4 | Where does `cephfs-mirror` store the remote key? | not tested |
| V5 | Is a known checkpoint restorable after another sync cycle? | Only from an independent copy. The mirror keeps the newest snapshot only (observed) |

## What this means for B3

- **The mirror alone does not survive A1.** An operator needs a history on node5 that the primary cannot reach. B3 is configured with one, as CLAUDE.md asks.
- **Design:** after each completed sync, node5 copies the image's head into a separate, node5-owned image and snapshots that image. Only changed blocks are written, so the history costs deltas, not full copies. A copy is kept only if the mirror was idle before and after it and no new mirror snapshot appeared in between. Otherwise it is retried.
- Every checkpoint is verified against the source's checksum in the non-attack restore test, before any attack.
- Not used: clones of mirror snapshots (V1b).

## State left behind

Empty pool `v1test` on both clusters, the mirroring peer, `client.node5` and the running `rv-ceph@rbd-mirror.node5`. The primary is redeployed before P0.
