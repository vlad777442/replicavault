#!/usr/bin/env python3
"""S6's slice, image layout and record model (standard library only; also imported on the cluster).

  s6model.py make SLICE.csv OUT.csv.xz --vol V --start S --seconds N    pack the replay file
  s6model.py predict SLICE.csv.xz OUT                                   OUT.json and OUT.tsv
  s6model.py to-split REPLAY.csv OUT.bin                                a replay log as a blksplit file

The model is sim/MODEL.md §1.1 with every touched block pre-filled: one record per (object, epoch)
written, holding the distinct bytes written in that epoch, as they were at the epoch start. The primary
and the retainer each keep one copy. BlueStore records the exact byte ranges ("d_bytes") and allocates
whole 4 KiB units ("footprint", the simulator's unit and the one judged)."""
import argparse, collections, json, lzma, struct, sys

E, OBJ, AU, MARGIN = 600, 4 << 20, 4096, 5       # the replay starts MARGIN s after an epoch boundary
NS = 10**9


def load(path):
    """(header, [(t_us, offset, length)]) of a replay file"""
    with lzma.open(path, "rt") as f:
        h = json.loads(f.readline()[1:])
        f.readline()
        return h, [tuple(map(int, l.split(","))) for l in f]


class Layout:
    """The 4 MiB chunks the slice touches, packed in order: chunk c of the volume is object map[c] of the
    image. Writes keep their offset inside the object, and neighbouring chunks stay neighbours."""

    def __init__(self, ops):
        chunks = sorted({c for _, o, n in ops for c in range(o // OBJ, (o + n - 1) // OBJ + 1)})
        self.map = {c: i for i, c in enumerate(chunks)}
        self.size = len(chunks) * OBJ
        self.ops = [(t, self.map[o // OBJ] * OBJ + o % OBJ, n) for t, o, n in ops]

    def fill(self):
        """extents of every 4 KiB block the slice touches, split at object boundaries"""
        used = collections.defaultdict(set)
        for _, o, n in self.ops:
            for b in range(o // AU, (o + n - 1) // AU + 1):
                used[b * AU // OBJ].add(b)
        for x in sorted(used):
            s = sorted(used[x])
            a = p = s[0]
            for b in s[1:] + [-1]:
                if b != p + 1:
                    yield a * AU, (p - a + 1) * AU
                    a = b
                p = b


def union(iv):
    """(bytes, runs) of the union of [a, b) intervals"""
    tot = runs = 0
    end = -1
    for a, b in sorted(iv):
        if a > end:
            runs += 1
            tot += b - a
            end = b
        elif b > end:
            tot += b - end
            end = b
    return tot, runs


def simulate(ops, epoch_of=lambda t: t):
    """ops: (time, image offset, length) -> {(epoch, object): {"d_bytes", "footprint", "d_runs"}}"""
    iv = collections.defaultdict(list)
    for t, o, n in ops:
        e = epoch_of(t)
        while n:
            k = min(n, OBJ - o % OBJ)
            iv[e, o // OBJ].append((o % OBJ, o % OBJ + k))
            o, n = o + k, n - k
    out = {}
    for key, v in iv.items():
        d, r = union(v)
        out[key] = {"d_bytes": d, "d_runs": r,
                    "footprint": union([(a // AU * AU, -(-b // AU) * AU) for a, b in v])[0]}
    return out


def per_epoch(recs):
    t = collections.defaultdict(lambda: dict(records=0, d_bytes=0, footprint=0, d_runs=0))
    for (e, _), r in recs.items():
        t[e]["records"] += 1
        for k in r:
            t[e][k] += r[k]
    return dict(sorted(t.items()))


def total(ep):
    return {k: sum(x[k] for x in ep.values()) for k in ("records", "d_bytes", "footprint", "d_runs")}


def predict(path):
    """From the trace alone, before any run. Epoch 0 is the one the replay starts in."""
    h, raw = load(path)
    lay = Layout(raw)
    ep = per_epoch(simulate(lay.ops, lambda t: (t + MARGIN * 10**6) // (E * 10**6)))
    n = collections.Counter((t + MARGIN * 10**6) // (E * 10**6) for t, _, _ in lay.ops)
    for e in ep:
        ep[e]["writes"] = n[e]
    fill = list(lay.fill())
    t1 = total(ep)
    return {"slice": h, "epoch_seconds": E, "start_after_boundary_s": MARGIN, "image_bytes": lay.size,
            "objects": lay.size // OBJ, "prefill_bytes": sum(n for _, n in fill), "prefill_writes": len(fill),
            "writes": len(lay.ops), "written_bytes": sum(n for _, _, n in lay.ops), "epochs": ep,
            "per_copy": t1, "both_copies": {k: 2 * v for k, v in t1.items()}}


def read_log(path):
    """a replay log: (header, [(i, target, issue, complete, offset, length, rc)]), times in ns"""
    with open(path) as f:
        h = json.loads(f.readline()[1:])
        f.readline()
        return h, sorted(tuple(map(int, l.split(","))) for l in f)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    s = ap.add_subparsers(dest="cmd", required=True)
    p = s.add_parser("make")
    p.add_argument("csv"), p.add_argument("out")
    for x in ("--vol", "--start", "--seconds"):
        p.add_argument(x, type=int, required=True)
    p = s.add_parser("predict")
    p.add_argument("slice"), p.add_argument("out")
    p = s.add_parser("to-split")
    p.add_argument("log"), p.add_argument("out")
    a = ap.parse_args()
    if a.cmd == "make":
        ops = [tuple(map(int, l.split(","))) for l in open(a.csv)]
        assert ops == sorted(ops, key=lambda x: x[0]) and all(n > 0 for _, _, n in ops)
        h = {"trace": "Alibaba block traces 2020 (CC BY 4.0), github.com/alibaba/block-traces", "volume": a.vol,
             "window_start_s": a.start, "seconds": a.seconds, "writes": len(ops),
             "times": "microseconds from the window start; window_start_s counts from 2020-01-01 00:00 GMT+8"}
        with lzma.open(a.out, "wt", preset=9) as f:
            f.write("#%s\nt_us,offset,length\n" % json.dumps(h))
            f.writelines("%d,%d,%d\n" % x for x in ops)
    elif a.cmd == "predict":
        r = predict(a.slice)
        json.dump(r, open(a.out + ".json", "w"), indent=1)
        with open(a.out + ".tsv", "w") as f:
            f.write("# per copy; the primary and the retainer each hold this much\n")
            f.write("epoch\twrites\trecords\tfootprint_bytes\td_bytes\td_runs\n")
            for e, x in list(r["epochs"].items()) + [("total", dict(r["per_copy"], writes=r["writes"]))]:
                f.write("%s\t%d\t%d\t%d\t%d\t%d\n" % (e, x["writes"], x["records"], x["footprint"], x["d_bytes"], x["d_runs"]))
        print(json.dumps({k: r[k] for k in r if k not in ("epochs", "slice")}, indent=1))
    else:
        h, log = read_log(a.log)
        # minute 0 is an epoch boundary: buckets of blksim's P = 10 are the epochs when its phase is 0
        b0 = log[0][2] // (h["epoch_seconds"] * NS) * h["epoch_seconds"] * NS
        with open(a.out, "wb") as f:
            for _, _, t, _, o, n, _ in sorted(log, key=lambda x: x[2]):
                f.write(struct.pack("<III", (t - b0) // NS, o // AU, (o + n - 1) // AU - o // AU + 1))


if __name__ == "__main__":
    sys.exit(main())
