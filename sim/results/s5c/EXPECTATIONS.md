# S5c: a minimum trigger size, and the changed cap. Expectations, committed before any run

Written 2026-12-23. Model: `sim/MODEL.md` §13.9–13.10. Known when this was written: all of S5b (`sim/results/s5b/`), including the share sizes and burst sizes in `why.json`. No run with a minimum size had been made.

**This file is not edited after the first run.**

## Checks that must hold

1. With no minimum, the changed script gives S5b's committed numbers exactly (images, seed 1).
2. The brute-force tests pass, including the new one for the minimum.
3. False triggers never increase with F, and the half variant never has fewer than the plain one at the same F.

## Expected (`warm` / `upper`, F = 64 MiB)

| | none (S5b) | plain | half |
|---|---|---|---|
| 100 OSDs: full encryption caught | 0.45 / 0.98 | 0.10 / 0.97 | 0.44 / 0.98 |
| 100 OSDs: intermittent 10 % caught | 0.16 / 0.75 | 0.03 / 0.45 | 0.03 / 0.45 |
| 100 OSDs: images extended on any OSD | 72 % / 21 % | 12 % / 18 % | 45 % / 18 % |
| 100 OSDs: shares extended | 50 % / 8 % | 2 % / 6 % | 20 % / 6 % |
| 8 OSDs: full encryption caught | 0.66 / 0.99 | 0.50 / 0.99 | 0.66 / 0.99 |
| 8 OSDs: images extended on any OSD | 28 % / 9 % | 14 % / 8.5 % | 20 % / 8.5 % |

- **F1. The plain minimum removes most false triggers in `warm` and most of the protection with them,** because the median share there is 25 MiB.
- **F2. The half variant keeps full encryption and deletion** (within 0.02 of no minimum), and removes about half of the false triggers in `warm`.
- **F3. Both lose intermittent encryption on small shares.** 10 % of a share reaches 64 MiB only above 640 MiB.
- **F4. In `upper` F = 16 changes nothing.** The median false burst there is 50 MiB.
- **F5. All images at once, half variant, 64 MiB:** no cap and at once as without a minimum. Over 6 h, lower in `warm` (a small share never loses half within one hour) and nearly the same in `upper`.
- **F6. Counting 3 hours of backlog instead of 2 changes catches under a cap by at most 0.02.**

## What decides

Recommend the half variant at some F only if, on 100 OSDs, it at least halves the shares extended in `warm`, and lowers the catch of full encryption by at most 0.02 in both modes, single image, with no cap. The loss on intermittent encryption is reported next to it in any case. Otherwise the rule stays as it is.
