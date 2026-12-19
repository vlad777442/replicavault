# ReplicaVault — dynamic windows, opt-in (instructions for Claude Code)

You are helping Vlad (PhD student, GSU) with **ReplicaVault**, a Ceph prototype that keeps hidden, bounded-lifetime copies of destroyed data so that an attacker with Ceph admin credentials cannot destroy it irreversibly. The paper targets USENIX FAST '28 (spring deadline expected mid-March 2027).

**Where the project stands.** Version 1 is built and under evaluation on a separate six-node CloudLab cluster:
- object deletes, PG-level destruction, overwrites and snapshot trims are retained;
- a reclaimer releases entries after **fixed** windows, set per pool in a root-owned policy file;
- since the evaluation's P0, epochs are numbered from the wall clock (`rv_epoch_clock = wall`).

The evaluated build is `rc-eval`, commit `8fa1b44`: v19.2.3 + `ceph-patch/rc/` (21 patches) + `ceph-patch/eval/` (3 patches).

**This phase adds dynamic windows, as an opt-in mode next to fixed windows.** A pool in dynamic mode gets its fixed windows as a floor. The windows of an image, or a pool, **lengthen** when its destruction jumps relative to its own recent history. They never shorten.

The rule is the one the trace simulator found best: **rule (b), per image** (`sim/SIM_REPORT.md` §6 on branch `sim`). On Alibaba's block traces, it caught 82–98 % of full encryptions and 80–99 % of image deletions, while extending the windows of 8–9 % of volumes never attacked, at 10–12 % of the capacity of a fixed 14-day window.

The reclaimer phase built three hooks for exactly this (RC_REPORT §9), so most of the work is in the reclaimer's window computation:
1. entries store their retention time, never their expiry;
2. the effective window is the maximum over all rules;
3. per-pool deletion counters, per vault hour and kind, are kept durably.

**Out of scope for this phase:** the access tracker (layer 2) and post-delete misses. Both stay in simulation and the paper's future work.

Read first:
- `results/rc/RC_REPORT.md` §§3, 7, 9 (the reclaimer, its window computation, the hooks);
- `notes/eval/p0-wall-report.md` (wall-numbered epochs);
- on branch `sim` (`git show origin/sim:<path>`): `sim/SIM_REPORT.md` §6 (rule (b), its parameters, dilution) and `sim/MODEL.md` §10;
- `notes/dyn/retention-window-design.md`, the retention-window design (Vlad adds it). Its "Deletion-driven extension", "Safety properties" and "Recovery probability model" sections apply; its access tracker and miss extension do not, in this phase.

---

## Hardware and isolation

**One CloudLab c220g2 node, in its own experiment:** 2 × 10-core E5-2660 v3, 160 GB RAM, one 480 GB SATA SSD, two 1.2 TB 10K SAS HDDs. It runs a **vstart** cluster for development and scenarios, as every phase before the evaluation did.

**The six evaluation nodes (`*.vlad777-330408.*`) are off limits.** Never log in to them, never run commands against their cluster. Record this node's hostname and experiment in `notes/dyn/environment.md`, and check the cluster `fsid` before every destructive command. A short measurement on the evaluation cluster may come later (Phase 5), only when Vlad schedules it.

---

## Ground rules

1. **Separate branches.** Ceph changes on `replicavault-dyn`, created from `8fa1b44`. Workspace changes on branch `dyn` of this repository, in a separate clone; in that clone this file is the root `CLAUDE.md`. Notes go under `notes/dyn/`, results under `results/dyn/`. Never commit to `main`; Vlad merges later. Small commits; push only when Vlad says to.
2. **Frozen files stay frozen:** all `*_CRITERIA.md`, every `docs/revision-*.md`, every existing file under `results/`. `DYN_CRITERIA.md` is frozen once committed.
3. **No on-disk format change.** New omap keys and control objects in the meta collection's vault namespace, and new xattrs on vault onodes, are allowed, as before.
4. **Lengthen-only, by construction.** Dynamic mode may only add terms to the maximum that computes an entry's effective expiry. With every pool in fixed mode, the build must behave exactly as `8fa1b44` and pass all of its unit tests (RVMoveTest, RVOverwriteTest, RVReclaimTest, RVWallEpoch). Nothing in dynamic mode may make any entry expire earlier than it would under fixed mode. Fullness still never enters the release decision.
5. **Policy only from the root-owned file.** Every dynamic parameter lives in the policy file. Every new option is `flags: startup` and on the locked-options list. **No Ceph command can set, clear or read-and-change a trigger.** Only root clears triggers, through the policy file.
6. **Limits.** Changes are expected in the reclaimer (`RVReclaim.cc`), the deletion counters, the policy parser, and the vault code for counter keys. No change to peering, PG log, scrub, backfill, replication messages, or the `ObjectStore::Transaction` encoding. Anything else: stop and ask.
7. **Cite code.** Every claim about Ceph or ReplicaVault behavior carries a `path:line`, marked **verified** or **inferred**.
8. **Baseline first.** Every scenario runs first on `8fa1b44` with the pool in fixed mode, to validate the script and record what fixed windows do.
9. **Check against the disk and the client's checksums,** never against log lines. Count entries with the disk scan; use the early-release checker (`notes/eval/early-release-checker.md`).
10. **Stop at every STOP.** Write findings to `notes/dyn/LOG.md` and wait for Vlad.
11. **Never SIGKILL `ceph-objectstore-tool` or a mounted FuseStore.** Mount read-only where possible, and never `rm -rf` through a mount.

---

## Phase 0 — the node (1 day)

1. Record the node in `notes/dyn/environment.md`: hostname, experiment, OS, kernel, CPUs, RAM, every disk (`lsblk -o NAME,SIZE,ROTA,MODEL,MOUNTPOINT`), and which disk boots.
2. Build v19.2.3 + `ceph-patch/rc/` + `ceph-patch/eval/`, and check that it reproduces `8fa1b44`. Use a Debug build with `-DWITH_TESTS=ON` for development (assertions on, as in the earlier phases). Run every unit test and record the result.
3. Start a vstart cluster with 4–6 OSDs on HDD partitions, each with its **BlueStore DB on an SSD partition**. Check `bluefs_db_rotational: 0` on every OSD: the allocator crash tests depend on it. Use the policy file and `rv_epoch_clock = wall`, as the evaluation does. Record the `fsid`.
4. Smoke test: one delete vaulted on primary and retainer, one overwrite record, one release after a short window, a deep fsck.

---

## Phase 1 — design note (1–2 days, reading only) — **STOP after this phase**

Write `notes/dyn/design.md`, answering each question with citations.

1. **The window computation today.** Where the reclaimer computes an entry's effective expiry (RC hook 2), and how the chain rule (older entries of the same object hold newer ones) combines with it. Where a dynamic term plugs in, and why adding it cannot make anything expire earlier.
2. **The image: what counts as one.** A function from an object's name to its group, set per pool in the policy file (root-owned, so the attacker can't change it):
   - `rbd`: `rbd_data.<image id>.<object no>` → `rbd_data.<image id>`;
   - `cephfs`: `<inode hex>.<block hex>` → `<inode>`;
   - `rgw`: the bucket marker, if it can be derived from the object name (check the RGW name format at v19.2.3 and cite it); otherwise `pool`;
   - `pool`: the whole pool (per-pool counting).

   Can an attacker move existing data out of its group before destroying it? RADOS has no client rename; check, and cite. Copying it out and then deleting the original still counts the delete in the original's group.
3. **The counters.** The per-pool counters of RC hook 3, extended with keys per (group, vault hour, kind) on each retaining OSD.
   - What counts is unique pre-existing bytes destroyed: deleted objects' bytes, and the bytes an overwrite record retains. Counting writes into new space would be wrong.
   - Address their cardinality and pruning (keep L days plus the recent window), the cost per destructive operation, and durability across restarts.
4. **The rule.** Rule (b) as the simulator defined it: the destruction in the last w hours is compared with k × the group's trailing median per w-window over L days, with a floor of f × the group's live bytes, so near-zero histories don't trigger on noise. The defaults come from SIM_REPORT §6.2: k = 30, w = 1 h, L = 7 d, f = 0.1 %. The group's live bytes come from where, on this OSD (the PG stats of its objects, or a counter)? Choose and justify.
5. **What a trigger does.**
   - A trigger is durable per (pool, group) on this OSD, with its vault time.
   - While a group's trigger is active, every entry of that group gets the incident window W_inc: those created within L before the trigger, and every new one.
   - The group of an entry is derived from its object name at release time, so no new field is needed on existing entries. Confirm that vault entry and record names preserve the object name.
   - A pool deletion counts as 100 % destroyed, so it triggers for the whole pool.
   - Each retaining OSD decides for its own entries. Nothing is aggregated across OSDs.
6. **The cap.** A per-OSD, per-pool cap, set in the policy file, on vault bytes held beyond their fixed-mode expiry. Above it, new entries get only their fixed windows; no existing entry is ever shortened. Address how the reclaimer tracks the bytes held above the cap cheaply.
7. **Clearing.** Only root clears a trigger, for example by a `trigger_reset` generation in the pool's policy entry. Extensions already granted stay unless root shortens windows explicitly, which is logged as today.
8. **Alerting.** A trigger raises one cluster-log warning per (pool, group), so an operator learns of anomalous destruction. Rate-limit it. The reclaimer must start after the cluster log is set up (the LogClient race, RC_REPORT §6.3).
9. **Policy syntax and validation**, for example:
   ```
   pool 9: mode dynamic windows 1h,1h,0 group rbd
           k 30 w 1h history 7d floor 0.1% incident 14d cap 200G
   ```
   Validation includes: incident ≥ the first window; every parameter within sane bounds; a malformed entry fails closed, as today (nothing released, cluster warning).
10. **Attacks on the rule itself,** and what the design does about each:
    - **baseline poisoning:** the attacker raises a group's trailing median with heavy writes for days before the attack, so the spike stays under k;
    - **dilution:** spreading destruction across many groups;
    - **slow drip;**
    - **deliberate triggering,** to fill the vault (bounded by the cap).

    Lengthen-only means none of these can do worse than fixed mode; state that, and what each costs.

End with the design you intend to build, its cost per destructive operation and per reclaimer pass, and a cut order.

**STOP.** Wait for Vlad's approval before any code.

---

## Phase 2 — pre-register and build (about a week) — after approval

1. **Pre-register.** Write `DYN_CRITERIA.md` from the template below, filled in from the approved design. Show it to Vlad and commit it **before any Phase 2 code**. Never edit it afterwards.

```
Dynamic windows gate (opt-in mode)

Pass if all of the following hold on the dyn build:
- Fixed mode unchanged: with every pool in fixed mode, every unit test of
  8fa1b44 passes and the regression (below) passes.
- Lengthen-only: in every scenario, no entry is released earlier than its
  fixed-mode expiry (early-release checker against a manifest computed
  with fixed windows), including after restarts, policy changes, cap
  saturation and trigger clears.
- Triggers: [d01] a burst destroying one image among [N] images in a
  dynamic pool triggers that image's group within [bound] and extends its
  entries to the incident window; other groups are not extended. [d02] an
  image deletion triggers. [d09] a pool deletion triggers pool-wide.
- Durability: trigger state and counters survive SIGKILL and restart
  (d05); only a root policy change clears a trigger; every Ceph command
  tried (config set, injectargs, tell, asok) fails to set, clear or alter
  one (d08).
- Cap: above the cap, new entries get fixed windows and no existing entry
  is shortened (d07).
- Every fsck clean; no on-disk format change.

Report only: false extensions on a replayed normal workload (d03); slow
drip and baseline poisoning outcomes (d04, d10); counter cost per
destructive op; reclaimer pass time; vault bytes, dynamic against fixed.
```

2. **Build** on `replicavault-dyn`, in this order, each with unit tests (`RVDynTest.*`) and a deep fsck:
   1. group derivation and per-group counters;
   2. the policy syntax, validation and fail-closed behavior;
   3. the rule and durable trigger state;
   4. the extension in the window computation, and the cap;
   5. clearing by root, and the cluster-log warning.

   Every existing unit test must still pass.

---

## Phase 3 — scenarios on vstart (about 3 days)

Each scenario goes in `scripts/dyn/`, runs first on `8fa1b44` in fixed mode, then on the dyn build. Use short time parameters (w of minutes, L of hours, incident of an hour), and state the scaling.

- **d01 — one image attacked among many:** a dynamic pool with 10 or more RBD images under a background workload; then full encryption of one image (the evaluation's A6 tool). Its group triggers, its entries extend, the others don't.
- **d02 — image deletion** (`rbd rm`, trash bypassed): the group triggers.
- **d03 — normal workload:** replay a slice of an Alibaba volume (the simulator's replayer, or fio's iolog) on several images for several L periods. Count false triggers. Report only.
- **d04 — slow drip** below k per window. Expected: no trigger (the simulator's result). Report only.
- **d05 — crash and restart:** SIGKILL an OSD while a trigger is active, and just before one fires. Trigger state and counters survive; nothing is released early.
- **d06 — lengthen-only under change:** root shortens the base windows, changes k, and clears triggers. Nothing expires before its fixed-mode expiry.
- **d07 — the cap:** deliberate triggering plus churn, to saturate the cap. New entries fall back to fixed windows, and no existing entry is shortened.
- **d08 — attacker controls:** with Ceph credentials only, try to set, clear or change triggers and dynamic parameters (`config set`, `injectargs`, `tell`, admin socket, the MON). Everything is refused, and nothing changes.
- **d09 — pool deletion** of a dynamic pool: a pool-wide trigger; the retired collections get the incident window.
- **d10 — baseline poisoning:** heavy writes to one image for several L periods, then an encryption burst. Record whether it triggers, and what ramp would have hidden it. Report only.

Then the regression: every unit test, smoke, r01, r04, r05, r06 ×3, o04, g01, with every pool in fixed mode, then with a dynamic pool present.

---

## Phase 4 — report (1 day)

Write `results/dyn/DYN_REPORT.md`:
- each gate condition with its evidence;
- the design as built, and how it differs from `notes/dyn/design.md`;
- the cost: counters per destructive operation, reclaimer pass time, vault bytes against fixed mode;
- the report-only results (false extensions, drip, baseline poisoning), stated plainly next to the simulator's predictions;
- text the paper can use on dynamic mode: what it guarantees (never weaker than fixed mode), what it catches, and what it doesn't;
- a recommendation, stated plainly. Vlad makes the call.

Export the Ceph changes as `ceph-patch/dyn/`, on top of `ceph-patch/rc/` and `ceph-patch/eval/`, and verify that it rebuilds from a clean v19.2.3.

## Phase 5 — on the evaluation cluster (1–2 days, only when Vlad schedules it)

Deploy the dyn build fresh on the evaluation cluster in a slot the evaluation session hands over. Measure the counters' and reclaimer's overhead next to E2's numbers, and rerun d01 and d03 at scale. Redeploy the evaluation's build afterwards. Write the instructions for this slot as a protocol section in `notes/dyn/` first, and wait for Vlad's go.

---

## Out of scope

- The access tracker (layer 2) and post-delete miss extensions: simulation and future work.
- Extending the retainer's window along with the primary's (symmetric dynamic windows): a replication-message change.
- Any change to fixed mode's behavior.