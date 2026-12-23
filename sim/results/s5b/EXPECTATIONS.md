# S5b: expectations, committed before any run

Written 2026-12-22. Model: `sim/MODEL.md` §13. When this was committed, no S5b code existed and nothing had been run on a trace. The only numbers known were S5's (60-min epochs, whole volumes, L = 3 d ≈ L = 7 d): full encryption 0.82 / 0.98 (`warm` / `upper`), image deletion 0.80 / 0.99, intermittent 0.24 / 0.92, drips 0.09 / 0.04, extended without an attack 8.9 % / 7.5 %, vault 12 % / 10 % of a fixed 14-day window.

**This file is not edited after the first run.** Misses are reported as misses.

## Checks that must hold, or the code is wrong

1. The new tool's whole-volume, 60-min retained bytes equal blksim's for every volume.
2. S5's own script reproduces the published 60-min numbers for L = 3 d. The new code at whole volume and 60 min is within 0.03 of them for sudden attacks, and within 2 points for false extensions. (Census, eligibility per volume and the draws differ.)
3. The shares sum to twice the whole volume, at 8 and at 100 OSDs.
4. Without a cap, the attack on all images at once catches each image exactly as an attack on it alone does.

## Expected numbers (`warm` / `upper`)

| | whole, 60 min | whole, 10 min | 8 OSDs, 10 min | 100 OSDs, 10 min |
|---|---|---|---|---|
| caught, full encryption | 0.82 / 0.98 | 0.72 / 0.96 | 0.68 / 0.95 | 0.60 / 0.92 |
| partial, full encryption | 0 / 0 | 0 / 0 | 0.10 / 0.03 | 0.25 / 0.06 |
| caught, intermittent | 0.24 / 0.92 | 0.18 / 0.87 | 0.15 / 0.84 | 0.10 / 0.75 |
| caught, drip 10 %/day | 0.1 / 0.05 | 0.1 / 0.05 | 0.1 / 0.05 | 0.25 / 0.05 |
| images extended on any OSD, no attack | 9 % / 7.5 % | 10 % / 8 % | 25 % / 12 % | 60 % / 30 % |
| (image, OSD) shares extended | — | — | 12 % / 8 % | 15 % / 8 % |
| vault, share of fixed 14 d | 12 % / 10 % | 12 % / 10 % | 14 % / 11 % | 17 % / 13 % |

## Expected directions, and why

- **E1. 10-min epochs lower the catch rate,** more in `warm`. A block rewritten all hour counts up to six times, which raises a busy image's median, while an attack still destroys each block once.
- **E2. Image deletion equals full encryption** (within 0.01). The signal is the same.
- **E3. Judging per share lowers "caught" and adds partial catches,** more with 100 OSDs. An OSD holding an image's hot spot has a high threshold. An object is lost only if both its holders fail, but one such object is enough to miss "caught".
- **E4. False extensions per image rise with the number of OSDs.** Each image gets many chances, and on a small share a few MB in an hour pass the 3 % floor.
- **E5. The vault grows less than the false extensions do,** because a false trigger on one share extends only that share.
- **E6. Drips stay mostly uncaught.** The exception is small images on 100 OSDs, where a single 4 MiB object passes 3 % of the share.
- **E7. All images at once, no cap:** the same catch as one image. Slower attacks are caught less: at D = 24 h an image loses 4.2 % per hour, just above the floor, so only quiet images trigger. Full encryption, 100 OSDs: 6 h about 0.45 / 0.85, 24 h about 0.30 / 0.70.
- **E8. All images at once, with a cap:**
  - **one evaluation:** as without a cap wherever the OSD was below its cap, since the whole backlog is granted together. The vault then overshoots the cap by up to the pool's size;
  - **6 h and 24 h:** the cap closes every grant early. Caught is under 0.05 at the 10 % cap, and most bytes are lost.
- **E9. False triggers use up the cap before any attack.** At 200 GB with 8 OSDs, every OSD is at its cap within about 2 days, and then nothing new is protected, not even against an attack on one image. With 100 OSDs it takes about a week. Counting the released backlog makes this faster.

## What would change the recommendation

- If false extensions per image at 100 OSDs exceed 25 %, or strict catch of full encryption falls below 0.7 in `upper`, the paper cannot quote S5's 60-min numbers next to the build.
- If E9 holds, a cap sized like the design's example defeats the mode, and the cap needs either a different size or different accounting.
