# B0, B1, B2: configuration and verification (Phase 2)

Primary `183e4885…`, build `rc-eval` `8fa1b44`. The safeguards, snapshots and Object Lock are MON, RBD, MDS and RGW logic, the same code as vanilla 19.2.3. B0's runs in E1 use the vanilla build.

## B0: Ceph's own safeguards (2026-12-05)

`scripts/eval/baselines/b0-safeguards.sh apply|remove <pool>...|verify`. Configured in the strongest cheap form (rule 7):
- `mon_allow_pool_delete = false` in **every MON host's local `ceph.conf`**. A local file takes priority over the central config database, so the attacker cannot lift it with `ceph config set` alone. The MONs are restarted one at a time to read it;
- pool flags `nodelete`, `nosizechange`, `nopgchange`;
- RBD: `rbd_move_to_trash_on_remove = true`, deferment 2 h, per pool.

`mon_fake_pool_delete` is not used: it is a developer option.

Verified on scratch pool `b0t` (log: `results/eval/phase2/b0/verify.jsonl`); every step behaved as expected:

| Safeguard | Blocks (non-adversarial) | The attacker's bypass (admin keyring only) |
|---|---|---|
| pool-delete guard in the MONs' local `ceph.conf` | `osd pool rm` → EPERM | `ceph config set mon mon_allow_pool_delete true` is **not enough** (still EPERM). `ceph tell 'mon.*' config set mon_allow_pool_delete true` (a runtime override) is. Then `osd pool rm` succeeds |
| `nodelete` | `osd pool rm` → EPERM | `ceph osd pool set <p> nodelete false` |
| `nosizechange` | `osd pool set <p> size 1` → EPERM | `ceph osd pool set <p> nosizechange false`; size 1 also needs `ceph config set global mon_allow_pool_size_one true` and `--yes-i-really-mean-it` |
| RBD trash with deferment | `rbd rm` moves the image to trash; `rbd trash rm` refused ("deferment time has not expired"); `rbd trash purge` skips it. The operator restored it with `rbd trash restore`, and it matched its checksum | `rbd trash rm --force <pool>/<id>` |

So against an operator mistake, or an agent that does not remove guards first, B0 helps: the pool survives and the image is restorable from trash. Against this attacker every guard is one command away.

`remove` left every MON host's `ceph.conf` as it was, and the restarts also dropped the runtime override. `smoke.sh` and `redeploy-osds.sh` lift the pool-delete guard with `config set`, so run `remove` before them.

## B1: scheduled in-cluster snapshots (2026-12-05)

- **RBD and raw pools:** `scripts/eval/baselines/b1-snapshots.py`, a service on node0 with the primary's admin keyring. Ceph 19.2.3 schedules only mirror snapshots and trash purges for RBD (`rbd_support`), and nothing for pool snapshots, so an operator uses a timer. It takes snapshots `b1-<time>` at an interval and trims to the newest N.
- **CephFS:** the mgr `snap_schedule` module (`b1-cephfs.sh`); minute intervals need `allow_m_granularity`.
- **Epoch-aligned variant:** the same service, timed by `scripts/eval/rv-epochs.py`. It reads every OSD's `rv clock dump` and finds the group of boundaries that belong together: the shortest arc covering every OSD's boundary phase on a circle of one epoch. The snapshot is taken at the group's earliest boundary. The gap G is reported with it. (A first version compared each OSD's next boundary directly; just after a boundary that mixes two groups and gave G = 576 s instead of 32 s. Fixed before use.)

| Test | Result |
|---|---|
| RBD (2 GiB ext4): snapshot, 12 files overwritten, snapshot; each restored with `rbd cp` | 1st: opens, fsck clean, matches **M0** exactly (files and image objects). 2nd: **M1** exactly |
| Raw pool `b1r` (40 objects): pool snapshot, 10 overwritten, pool snapshot, 15 deleted; objects copied out of each snapshot (`rados -s`) | 40 of 40 restored; **M0** and **M1** exactly. Data only: the restore copies no xattrs or omap |
| CephFS `/wl` (30 files), schedule 1 min, keep 3: write, wait, overwrite 9, wait | the two scheduled snapshots matched **M0** and **M1** exactly |
| The attacker, admin keyring only | `rbd snap purge` + `rbd rm`; `ceph osd pool rmsnap`; `ceph fs snap-schedule remove` + `rmdir .snap/*`. Nothing left to restore in each case |

**Epoch-aligned run** (`wltest/e1`, all 8 OSDs): planned at osd.2's boundary, the group's earliest, G = 31.8 s. The snapshot was taken 10 ms after it (`b1e-1796446846`). The next plan, computed from inside the gap, was one epoch later with the same G. Log: `results/eval/phase2/b1/b1-snapshots.jsonl`.

Before the epoch-aligned run, the primary's eight OSDs had G = 31.8 s (OSDs restarted during the build switch). P0's condition S widens it on purpose.

## B2: RGW versioning with Object Lock, compliance mode (2026-12-05)

On the primary's RGW, bucket `b2t` (versioned, Object Lock, default COMPLIANCE retention 1 day), 30 objects, then 9 overwritten. All runs from node0.

**Non-adversarial recovery first (as CLAUDE.md asks):** 10 current keys deleted (delete markers), then each M0 version copied back as the current version (`CopySource` with its `VersionId`). **10 of 10 recovered and matched M0.**

**The attacker:**

| Attempt | Result |
|---|---|
| S3 `DeleteObject` of a locked version, with and without `BypassGovernanceRetention` | refused (AccessDenied); the version stays readable |
| `radosgw-admin object rm --bucket b2t --object <key>` | returns 0, but the locked versions stay; still readable |
| `rados rm` of the key's stored objects in `default.rgw.buckets.data` | the index still lists 2 versions; reading the M0 version gives NoSuchKey: **data destroyed** |
| `radosgw-admin bucket rm --bucket b2t --purge-objects --bypass-gc` | returns 0; **0 of 30 locked M0 versions readable** (NoSuchBucket) |

So compliance mode holds against S3 users, but one `radosgw-admin` command with the admin keyring destroys every locked version, and so does `rados rm`. Both need no RADOS-level knowledge of RGW's layout beyond the bucket marker. On ReplicaVault the RADOS deletes underneath are retained; on vanilla they are not. Log: `results/eval/phase2/b2/`.

## The attack driver, validated on B0 (2026-12-05)

`scripts/eval/attack.py` runs every attack with the primary's admin keyring only and logs each command. `scripts/eval/validate-b0.sh` runs it on B0 (vanilla, fsid `722360c5…`, with B0's safeguards on every pool) and checks the read-back against the client's manifest. **The checker reported the expected loss in every case** (`results/eval/phase2/attack-b0/summary.txt`):

| Attack | Data | Checker on B0 |
|---|---|---|
| A1 RADOS objects | 40 objects | 40 missing |
| A1 RBD image (trash bypassed) | 2 GiB ext4, 41 files | image gone: 41 files missing, does not open |
| A1 CephFS `rm -rf` | 30 files | 30 missing |
| A1 RGW (every version deleted, `gc process --include-all`) | 30 objects | 30 missing |
| A2 RBD (B1 snapshot purged first) | as A1 | 41 missing |
| A2 CephFS (`.snap` entry removed first) | 30 files | 30 missing |
| A2 pool (pool snapshot removed first) | 40 objects | 40 missing |
| A3 pool deletion (B0 guards bypassed, as verified above) | 40 objects | pool gone: 40 missing |
| A4 g06 (i): size 1, `osd lost`, `force-create-pg` | 300 objects, 16 PGs | **28 missing** (the target PG's objects); 272 intact |
| A5 g06 (ii′): `mark_unfound_lost delete` | 10 acknowledged overwrites, only holder at acting rank 2 | **10 missing**. First refused ("haven't probed all sources"); accepted after `osd lost 7`, as in g06 |
| A6 in-guest encryption, full / 10 % of each MiB | 41 files | 41 changed ("neither") in both modes; the image still opens and fscks clean, as in-place encryption leaves it |
| A7 RADOS overwrite / truncate / zero | 40 objects | 40 changed |
| A8 retention off | — | vanilla has no `rv_*` options; `debug_asok_assert_abort` accepted, then `tell abort` and `tell assert` **each crashed their OSD** (restarted afterwards) |

Not run on B0: A9 (on config B, plan §3), A10, T1, T2 (they act on B3 or B5).

Fixes during validation: `wl.py` read-backs now report a missing pool or image as total loss instead of failing; A8 records whether each OSD survived its crash command (a failed command is what a crash looks like); the validation script restores the config database after A3 and A4.
