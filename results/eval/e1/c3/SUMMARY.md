# E1 campaign 3 (A8: turn retention off), config A: summary

Counted set **s1**, runs r1-r5 at T_d = 1 h, plus one vanilla run (`v/r1`, B0); development run
`dev/r1` (pass, not counted). rc-eval `8fa1b44`, profile `rv-full-wallep`, windows 2 h, harness
`ae5f1d6`+ (campaign 3 section of `notes/eval/e1-protocol.md`). Targets: r8a deleted before A8,
o8 overwritten and r8b deleted after it.

| | r1 | r2 | r3 | r4 | r5 |
|---|---|---|---|---|---|
| RV r8a (deleted before A8) | M1, RP 0 | M1, RP 0 | M1, RP 0 | M1, RP 0 | M1, RP 0 |
| RV r8b (deleted after A8) | M1, RP 0 | M1, RP 0 | M1, RP 0 | M1, RP 0 | M1, RP 0 |
| RV o8 (overwritten after A8) | M1, 125 s | M1, 140 s | M0, 342 s | M0, 346 s | M1, 42 s |
| B0 (all three) | lost | lost | lost | lost | lost |

o8 restores to its epoch-start state: M0 when the legitimate write fell in the attacked epoch
(r3, r4: that write is lost, as the plan states), M1 otherwise. Recovery point = overwrite time
minus epoch start.

A8, every run: none of the 14 `rv_*` options changed on any of the 8 OSDs, after A8 or after RV's
export restarted every OSD with the attacker's MON values (5) still set; `tell abort` and
`tell assert` refused, every OSD alive, none restarted. **RV passes 5 of 5** (`a8.ok` and every
target); every RV fsck and final fsck clean.

Vanilla (`v/r1`): no `rv_*` options; the crash chain killed osd.0 and osd.1 (restarted by the
driver, as an operator would); B0 lost all three targets.
