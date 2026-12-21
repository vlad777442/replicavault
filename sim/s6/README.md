# S6: the simulator against the cluster

A 3 h slice of one Alibaba volume is replayed onto an RBD image at real speed, and the overwrite records on the OSDs' disks are compared with the simulator's. **The evaluation session runs it** and returns the result directory.

**It validates retained bytes and records, not release:** the windows are 48 h, so nothing expires before the scan.

## Run it

On node0, as the usual user, in tmux, from the evaluation's own checkout (`main`; its `scripts/vault-scan.py` is newer than branch `sim`'s):

```
git fetch origin && git checkout origin/sim -- sim/s6
python3 sim/s6/test_s6.py    # 30 s
sim/s6/run-s6.sh            # results in results/eval/s6/<UTC time>/, about 4.5 h
sudo python3 sim/s6/run_s6.py cleanup <DIR>     # policy files and balancer as before
```

- **Needs:** config A, build `rc-eval` (`8fa1b44`), profile `rv-full-wallep`, epoch 600 s, nothing else running. `preflight` checks these, and stops without changing anything if one is off.
- **Changes:** on every OSD host, the policy's `windows` become `48h 48h 0`; the balancer goes off; one new pool (`s6-…`, 64 PGs). With RGW there is also one new bucket (`s6-…`), and `radosgw-admin gc process --include-all` runs on the whole zone. `cleanup` puts the policy and the balancer back. It leaves the pool and the bucket for the redeploy.
- **The scan stops one OSD at a time** (noout, then wait for clean).
- **If a step fails,** the same command with the same DIR goes on from that step. The exceptions are `setup` and `replay`: after those, run `cleanup` and start with a new DIR.
- **Return the whole directory.** `compare.json` has the verdict, `state.json` the clocks, versions, counters and policy log.

## Files

| File | What |
|---|---|
| `slice-v132.csv.xz` | the replay file: every write of volume 132 in the window, with its original microsecond, byte offset and length |
| `prediction.json`, `.tsv` | the prediction from the trace, per epoch and per copy, **committed before the run** |
| `replay.py` | the replayer (librbd): `prefill`, `run`, `verify` |
| `run-s6.sh`, `run_s6.py` | the one-command runner and its steps |
| `compare.py` | predicted, simulated and measured, per epoch, per copy, and object by object |
| `rgw_check.py` | the RGW check (MODEL §11); runs after the replay if `/etc/ceph/rv-s3.json` exists |
| `s6model.py` | slice format, image layout, record model |
| `slicescan.cc`, `pick_slice.py`, `rawslice.cc` | how the slice was chosen and cut out |
| `test_s6.py` | local tests, 30 s, no cluster: `python3 sim/s6/test_s6.py` |

Trace: Alibaba block traces 2020, CC BY 4.0, https://github.com/alibaba/block-traces; J. Li et al., IISWC 2020. The slice is an excerpt of `io_traces.csv`.

## The slice

Volume 132, day 27 of the trace (2020-01-27), 21:00–24:00 GMT+8:

| | |
|---|---|
| Writes | 54,596 (5.1/s; at most 105 in one second and 26/s over 10 s), all 4 KiB aligned |
| Written | 8.20 GiB, at most 37 MiB in one second |
| Pre-fill | 2.79 GiB in 756 objects (a 2.95 GiB image) |
| Overwrite share | 99.99 % of the written blocks were first written before the window |
| Rewritten within the epoch | 24 % of the written blocks |
| **Predicted, per copy** | **2,154 records, 6,704,910,336 bytes (6.24 GiB)**; twice that on both copies |

The replay starts 5 s after a boundary, so it covers 18 epochs and the first 5 s of a 19th (15 writes). The writes are not random 4 KiB ones: they average 158 KiB.

**The rule** (`pick_slice.py`) was fixed before any candidate was seen: windows of 3 h from day 8 on, with
- an overwrite share of at least 95 %;
- at most 500 writes in any second, 300/s over any 10 s, and 64 MiB in any second (the cluster does about 1,500 IOPS of 4 KiB random writes);
- at most 8 GiB of distinct blocks, and at least 2 GiB retained per copy and 100 records per epoch;
- 20–70 % of the written blocks rewritten within their epoch, and each block retained at least twice on average, so that both sides of the epoch rule are exercised.

192 windows in 5 volumes pass, of 136,623 (17 very busy volumes were not scanned). A seeded draw took this one.

## How it works

- **Layout:** the 4 MiB chunks the slice touches are packed into consecutive objects of a small image. Offsets inside an object are unchanged, so records and bytes are those of the original layout.
- **Pre-fill:** every 4 KiB block the slice touches is written first. The replay starts 5 s after the next epoch boundary, so every write of the replay overwrites data that existed at its epoch's start.
- **Replay:** one librbd write per trace write, at its own microsecond, without waiting for earlier ones. d03's 10 × speed-up and its merging within a second are gone. librbd's write-around cache and its merging scheduler are off (`rbd_cache = false`, `rbd_io_scheduler = none`). With them on, a completion would not mean that the OSDs had the write.
- **Epochs** are Unix time ÷ 600 s, as `rv_epoch_clock = wall` numbers them. The simulation uses the logged issue times, not the trace's.
- **Writes at a boundary:** if an epoch began between a write's issue and its completion (± 5 ms), its epoch is not known, and the two copies may differ. These writes are counted, and the simulation is repeated with them in the later epoch (`simulated_late`).
- **Verdict:** simulated against measured, records and bytes, each copy: within 10 %. Bytes are 4 KiB-rounded footprints, the simulator's unit. The run is valid only if:
  - every write succeeded;
  - every record is on its object's primary or retainer, and reads back;
  - the placement did not change during the replay.
- **Object by object:** every (object, epoch) pair is compared too. A difference away from a boundary is a finding even if the totals agree.
