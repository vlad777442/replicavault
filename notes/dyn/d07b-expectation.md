# d07b: the cap counts what the vault holds, not what the fixed windows already released

Written on 2026-12-24, before the script had run anywhere. Report only: `DYN_CRITERIA.md` has no d07b. Not edited after its commit; what happened goes to `LOG.md` and the report. Script: `scripts/dyn/d07b.py`. Build: `1c85a27` (patch `dyn/0006`).

## Why

d07 does not test patch 0006. Its images have no destruction before the attack, so the counters hold nothing older than what the vault holds, and both ways of counting give the same bytes. Code: `granted_bytes` differs from the count of `3992907` only by the condition `to >= t.held` in `Triggers::group_window` (`src/os/RVTriggers.cc`, **verified**), which only leaves out buckets that end before `held`.

## Setup

- One dynamic pool of six 256 MiB images, 16 PGs, size 3. Scaled parameters as in `DYN_CRITERIA.md` (epoch 60 s, w 6 min, L 144 min, T1 = T2 = 10 min, W_inc 60 min).
- All images are overwritten slowly for about 170 min, more than L: 60 blocks of 64 KiB per image and w (1.46 % of the image), each object in turn, no block twice. This is under the 3 % floor, so nothing triggers. The median then puts the threshold at about 44 % (at most 47 %) of an image, so an attack that is split over two buckets still crosses it.
- Then x0 to x3 are overwritten in full, one after the other; a minute later x4. x5 is never attacked.
- No OSD restarts between the fill and the attack, so every OSD has completed many scans.
- The cap is one value for the pool. The script picks it after the fill, from the real placement: some OSDs must reach it with x0 to x3 alone (1.05 × cap), and as many OSDs as possible must stay under it by the new count (0.95 × cap) while the old count (all slow writes since trigger − L, + 35 %) is over it (1.05 × cap). If the placement allows no such cap, it fills a new pool.

## Expected

a. **`held=`**: every trigger that grants anything carries it, later than the start of its interval: about 11 to 17 min before the trigger (T1, one epoch, and the passes in between), not 144.
b. **An OSD stops granting if, and only if, its count reaches the cap** (before x4 and after it).
c. **On at least one OSD the old count, from the same stored counters and triggers, is at the cap before x4, and the OSD still grants x4 the incident window.** After the fixed windows, all of x4's objects there restore from that OSD alone to the client's checksums. On OSDs that stopped, x4 has only its fixed windows.
d. **Never too little:** on every OSD, at both probes, the count is at least the retained bytes in the extended records on disk (the records' own range lists).
e. Nothing is released before its fixed-mode expiry; covered entries stay for W_inc and then go within the bound; every fsck is clean. x5 does not trigger.

If (c) fails because no OSD differs, the setup did not test the patch, and the run says nothing. If (d) fails, the patch counts too little, the cap can be overrun without limit, and `1c85a27` should not be the build.

## Baseline

`8fa1b44`, fixed windows, slow writes for only two w (it validates the script): before T1 every attacked object restores from each holder probed by then; after the fixed windows and the bound, none does. Nothing is released early.
