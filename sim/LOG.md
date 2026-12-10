# Simulator log

## 2026-12-10: S1 (partly blocked) and S2; STOP for Vlad

**Setup.**
- Working in `/users/vlad777/research/replicavault`, on branch `sim`. It is the only clone on this host, and was already on `sim`.
- The root `CLAUDE.md` here is still `main`'s eval file. I left it alone and worked from `CLAUDE-sim.md`. **Vlad:** rename it to `CLAUDE.md` on `sim` if you want it to load automatically in later sessions.
- **Host:** `node0.vlad777-331255` (CloudLab Wisconsin). This is not one of the eval experiment's nodes (`vlad777-330408`), and no command went to those nodes.
- **Disks:** I formatted the two empty disks, `sdb` at `/data` and `sdc` at `/data/fast`, both ext4, after checking with `blkid` and `wipefs -n` that they had no partitions or signatures. Their contents are lost when the experiment ends.

**S1: no trace downloaded.**
- IOTTA (the IBM and Tencent traces) now serves a JavaScript proof-of-work bot challenge on both of its hosts. I did not try to get around it.
- The Alibaba trace's link comes only after a survey that asks for the requester's details.
- Everything else for S1 is ready:
  - the formats are documented: Alibaba's from its README; IBM's and Tencent's inferred from third-party parsers, marked as such;
  - two streaming C++ analyzers, `sim/tools/ibmstat.cc` and `sim/tools/blkstat.cc`, are checked against hand-computed answers;
  - the selection rules are fixed in advance;
  - throughput (1.3 M lines/s worst case) makes all 1,000 Alibaba volumes feasible.
- **Found:** neither block trace records discards (R/W only).
- **Details:** `TRACES.md` §0.

**S2: `MODEL.md` written.**
- **One change from CLAUDE-sim, for Vlad to decide:** a PUT over an existing key is a RADOS overwrite. It therefore follows the epoch rule (OW §1.1; P5 §4.4): it is retained once per object per epoch, not once per PUT.
- **P0 already answered** the epoch-alignment question: wall-numbered epochs were adopted (plan amendment 2026-12-07). Aligned epochs are therefore the default, and a phase spread is optional.
- **B3 is modeled as the eval built it:** two images on the secondary, and a history at 4 MiB granularity (B3V). An idealized variant is reported alongside.
- **Open decisions:** five, in `MODEL.md` §9.

**STOP.** Waiting for Vlad:
1. Approval of the model, and the five decisions in `MODEL.md` §9.
2. The downloads in `TRACES.md` §0:
   - IBM: one small trace first;
   - Alibaba: the survey link;
   - Tencent: optional.
