# d12: all images encrypted at once, with the cap above and below the destruction

Written on 2026-12-22, before the script had run anywhere. Report only: `DYN_CRITERIA.md` has no d12. Not edited after its commit; what happened goes to `LOG.md` and the report.

## Setup

- One dynamic pool per run: 12 RBD images of 1 GiB, all data random, 32 PGs, size 3, 6 OSDs. Aged past the scaled L (2.4 h) under a background of 0.5 % of each image per w.
- The attack: all 12 images overwritten in place in parallel, each block read first, each image from its first object to its last. It is paced to take 10 min, because the scaled epoch is 60 s: at full speed the whole attack would fit in two or three epochs, and the epoch rounding would hide the cap.
- Destroyed: 12 GiB per pool. Each object has two holders, so an OSD's share is 4 GiB on average.
- **(a)** cap 8 GiB, twice the mean share. **(b)** cap 1,365 MiB, a third of it. Three runs each.
- Scaled parameters as in `DYN_CRITERIA.md` (epoch 60 s, w 6 min, L 2.4 h, T1 = T2 = 10 min), except `incident = 120m`: the restores of 12 images take the OSDs down too long for 60 min.
- After the fixed windows and the release bound, every object of every image is restored offline from each holder alone, and compared with the client's checksums from before the attack. Per image: **fully** (all 256 objects match from at least one holder), **partly**, or **not** restorable.

## Expected

1. **Trigger.** Every image on every OSD, at about 15 % of the image destroyed within one bucket (30 × the 0.5 % median): 90 to 200 s after the start. The spread comes from the OSDs' bucket boundaries, which do not coincide.
2. **(a): all 12 images fully restorable,** in all three runs. No cap warning.
3. **(b): all 12 images partly restorable, none fully, none lost completely.**
   - The images are destroyed at the same rate, so they fill the cap together. It is reached when a third of an OSD's share is gone, about 190 s after the start.
   - Granting then stops at the next evaluation (about 10 s), and the records of the running epoch stay covered (up to 60 s). So each OSD keeps the first 32 to 45 % of what it lost.
   - An object needs only one holder, and the holders close at different times. Per image: **32 to 50 % of the objects,** a prefix of the image, because the attack runs front to back.
   - Every OSD warns once that the cap was reached.
4. **What the cap does not do:** choose. It stops all groups at the same moment, so it spreads a shortage over every image that is under attack, and none is saved whole. Had the attack taken the images one after the other, the first ones should be whole and the last ones lost (inferred; d07's fifth image was such a last one).
5. **Fixed mode** (the baseline on 8fa1b44): nothing restorable.
6. No entry leaves before its fixed-mode expiry, and no covered entry before its extension ends.

If (b) shows an image fully restorable, or one with nothing, the model above is wrong and the sizing rule must not be built on it.

## The sizing rule this should test

For an attack on everything in the pool to stay fully restorable, no OSD may reach its cap before the last block is destroyed. So, per OSD:

    cap ≥ (2 × live bytes of the pool ÷ number of OSDs) × imbalance
          + the triggered images' normal destruction that is still held when they trigger, and what follows until W_inc has passed

- "imbalance" is the largest OSD share over the mean.
- (a) and (b) lie on either side of it. The restorable share in (b) should then be about cap ÷ share, plus one epoch and one evaluation of destruction.
- The rule cannot cover an attacker who first fills the cap with decoys: each epoch of repeated overwriting adds the full size of the overwritten data again.
