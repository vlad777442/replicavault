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
