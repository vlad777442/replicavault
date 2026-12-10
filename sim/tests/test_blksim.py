#!/usr/bin/env python3
"""Check blksim against a naive implementation of the same definitions (MODEL.md §1.1, §1.3, §4.1).

Random small volumes with heavy overlap; blksim's per-volume .sim output and the fleet per-OSD totals
must equal the naive counts exactly. Usage: test_blksim.py /path/to/blksim
"""
import os, random, subprocess, sys, tempfile
import numpy as np

PER = [1, 5, 10, 15, 30, 60, 360, 1440]
NP = len(PER)
BPO = 1024


def read_sim(path, M):
    a = np.fromfile(path, dtype="<u4")
    hdr = a[:4 + NP]; assert hdr[0] == 0x31534d42 and hdr[1] == M
    o = 4 + NP
    phase = a[o:o + NP]; o += NP
    ret = a[o:o + NP * M].reshape(NP, M); o += NP * M
    uniq = a[o:o + NP * M].reshape(NP, M); o += NP * M
    newb = a[o:o + M]; o += M
    rec, chg, runs = [], [], []
    for p in range(NP):
        nb = (M + PER[p]) // PER[p] + 1
        rec.append(a[o:o + nb]); o += nb
        chg.append(a[o:o + nb]); o += nb
        runs.append(a[o:o + nb].astype(np.int64)); o += nb  # uint32 sums of ±1, reinterpret below
    assert o == len(a)
    runs = [np.where(r >= 2**31, r - 2**32, r) for r in runs]
    return phase, ret, uniq, newb, rec, chg, runs


def naive(writes, M, phase):
    fw = {}  # block -> first-write minute
    lb = [dict() for _ in range(NP)]
    olb = [dict() for _ in range(NP)]
    ofw = {}
    ret = np.zeros((NP, M), np.int64); uniq = np.zeros((NP, M), np.int64); newb = np.zeros(M, np.int64)
    rec = [np.zeros((M + P) // P + 1, np.int64) for P in PER]
    chg = [np.zeros((M + P) // P + 1, np.int64) for P in PER]
    retained = [dict() for _ in range(NP)]  # (obj, bucket) -> set of retained block indices
    for t, b0, n in writes:
        m = min(t // 60, M - 1)
        ks = [(m + phase[p]) // PER[p] for p in range(NP)]
        sts = [ks[p] * PER[p] - phase[p] for p in range(NP)]
        objs = sorted({b // BPO for b in range(b0, b0 + n)})
        for o in objs:
            for p in range(NP):
                if olb[p].get(o) != ks[p]:
                    olb[p][o] = ks[p]; rec[p][ks[p]] += 1
                    if o in ofw and ofw[o] < sts[p]:
                        chg[p][ks[p]] += 1
        before = {b: fw.get(b) for b in range(b0, b0 + n)}
        for b in range(b0, b0 + n):
            for p in range(NP):
                if lb[p].get(b) == ks[p]:
                    continue
                lb[p][b] = ks[p]
                uniq[p][m] += 1
                f = before[b]
                if f is not None and f < sts[p]:
                    ret[p][m] += 1
                    retained[p].setdefault((b // BPO, ks[p]), set()).add(b % BPO)
        for b in range(b0, b0 + n):
            if b not in fw:
                fw[b] = m; newb[m] += 1
                ofw.setdefault(b // BPO, m)
    runs = [np.zeros((M + P) // P + 1, np.int64) for P in PER]
    for p in range(NP):
        for (o, k), s in retained[p].items():
            runs[p][k] += sum(1 for i in s if i - 1 not in s)
    return ret, uniq, newb, rec, chg, runs


def main():
    blksim = sys.argv[1]
    rng = random.Random(7)
    M = 3000  # minutes
    with tempfile.TemporaryDirectory() as d:
        ind, outd = os.path.join(d, "in"), os.path.join(d, "out")
        os.makedirs(ind); os.makedirs(outd)
        vols = {}
        for v in range(5):
            w, t = [], 0
            span = rng.choice([2 * BPO, 6 * BPO, 40 * BPO])  # small spaces force overlap
            for _ in range(rng.choice([300, 2000, 6000])):
                t += rng.choice([0, 0, 1, 7, 30, 61, 400, 3000])
                b0 = rng.randrange(span); n = rng.choice([1, 1, 2, 3, 8, 64, 300, 1500])
                w.append((t, b0, n))
            if v == 4:
                w.append((M * 60 + 500, 5, 3))  # beyond the trace: clamped into the last minute
            vols[v] = w
            np.array(w, dtype="<u4").tofile(os.path.join(ind, f"v{v}.bin"))
        subprocess.run([blksim, "-i", ind, "-o", outd, "-m", str(M), "-j", "3", "-s", "11"], check=True)
        fails = 0
        tot_ret = np.zeros((NP, M), np.int64)
        for v, w in vols.items():
            phase, ret, uniq, newb, rec, chg, runs = read_sim(os.path.join(outd, f"v{v}.sim"), M)
            nret, nuniq, nnewb, nrec, nchg, nruns = naive(w, M, [int(x) for x in phase])
            tot_ret += ret
            checks = [("ret", ret, nret), ("uniq", uniq, nuniq), ("newb", newb, nnewb)]
            checks += [(f"rec[{PER[p]}]", rec[p], nrec[p]) for p in range(NP)]
            checks += [(f"chg[{PER[p]}]", chg[p], nchg[p]) for p in range(NP)]
            checks += [(f"runs[{PER[p]}]", runs[p], nruns[p]) for p in range(NP)]
            for name, a, b in checks:
                if not np.array_equal(np.asarray(a, np.int64), np.asarray(b, np.int64)):
                    fails += 1; print(f"FAIL vol {v} {name}: sim {int(np.sum(a))} naive {int(np.sum(b))}")
            print(f"vol {v}: {len(w)} writes, retained(P=60) {int(ret[5].sum())}, records(P=60) {int(rec[5].sum())}, runs(P=60) {int(runs[5].sum())}")
        # fleet: per-OSD per-rank ret summed over OSDs, for each rank, equals the volumes' total
        f = np.fromfile(os.path.join(outd, "fleet_osd.bin"), dtype="<u4")
        hdr = f[:8]; Mf, npp, nosd, nrank, npg = hdr[1], hdr[2], hdr[3], hdr[4], hdr[5]
        off = 8 + npp + npp
        acting = np.frombuffer(f[off:].tobytes()[:npg * nrank], dtype=np.uint8).reshape(npg, nrank)
        assert all(len(set(int(x) // 2 for x in row)) == 3 for row in acting), "acting set not on distinct hosts"
        start = (off * 4 + npg * nrank)
        g = np.frombuffer(f.tobytes()[start:], dtype="<u8")
        n1 = nosd * nrank * npp * Mf
        fret = g[:n1].reshape(nosd, nrank, npp, Mf)
        for r in range(nrank):
            if not np.array_equal(fret[:, r].sum(axis=0), tot_ret):
                fails += 1; print(f"FAIL fleet ret rank {r}")
        print("PASS" if fails == 0 else f"{fails} FAILURES")
        sys.exit(1 if fails else 0)


main()
