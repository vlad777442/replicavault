#!/usr/bin/env python3
"""objsim on a hand-made trace; every expected value was derived by hand (sim/LOG.md, 2026-12-10).
Seed 1 gives phases P60 = 51 (buckets start at minutes 9, 69, 129) and P1440 = 573 (one bucket from -573).
Usage: test_objsim.py OBJSIM"""
import json, os, subprocess, sys, tempfile
import numpy as np
TRACE = """0 REST.PUT.OBJECT a 10000
60000 REST.PUT.OBJECT b 5000000
120000 REST.GET.OBJECT a 10000 0 9999
180000 REST.GET.OBJECT a 10000 0 9999
3600000 REST.PUT.OBJECT a 20000
3660000 REST.PUT.OBJECT a 30000
3720000 REST.DELETE.OBJECT b
3780000 REST.DELETE.OBJECT b
3840000 REST.DELETE.OBJECT z
3900000 REST.HEAD.OBJECT c 7000
7200000 REST.COPY.OBJECT c 8000
7260000 REST.DELETE.OBJECT a
"""
EXPECT = {
    "del_known": {62: 5000000, 121: 30000}, "del_imp": {62: 5000000, 64: 20000, 121: 30000},
    "del_n": {62: 1, 63: 1, 64: 1, 121: 1}, "del_unknown_n": {64: 1},
    "putover_perput": {60: 12288, 61: 20480, 120: 8192}, "tail": {62: 805696}, "head_del": {62: 4194304, 121: 30000},
    "live": {0: 10000, 1: 5000000, 60: 10000, 61: 10000, 62: -5000000, 65: 7000, 120: 1000, 121: -30000},
    "ow_rados.P60": {60: 12288, 120: 8192}, "ow_head.P60": {60: 12288, 120: 8192},
    "b1.P60": {60: 10000, 62: 5000000, 120: 7000, 121: 30000},
    "b1_imp.P60": {60: 10000, 62: 5000000, 64: 20000, 120: 7000, 121: 30000},
    "xfer.P60": {0: 10000, 1: 5000000, 60: 20000, 61: 10000, 120: 8000}, "rec.P60": {1: 1, 2: 1},
    "ow_rados.P1440": {120: 8192}, "b1.P1440": {120: 7000}, "b1_imp.P1440": {64: 20000, 120: 7000},
}
DELETES = [[62, 5000000, 61, 61, 0, -1, -1], [64, -1, -1, -1, 0, -1, -1], [121, 30000, 60, 60, 2, 1, 1]]
with tempfile.TemporaryDirectory() as d:
    open(f"{d}/sizes", "w").write("1000\n")
    subprocess.run([sys.argv[1], "-o", f"{d}/o", "-m", "130", "-s", "1", "-f", f"{d}/sizes"], input=TRACE.encode(), check=True)
    meta = json.load(open(f"{d}/o.meta")); assert meta["phase"][5] == 51 and meta["phase"][7] == 573
    fails = 0
    for n, want in EXPECT.items():
        got = {i: v for i, v in enumerate(np.fromfile(f"{d}/o.{n}.f64")) if v}
        if got != {k: float(v) for k, v in want.items()}:
            fails += 1; print("FAIL", n, got, want)
    if np.fromfile(f"{d}/o.deletes.f64").reshape(-1, 7).tolist() != DELETES:
        fails += 1; print("FAIL deletes")
print("PASS" if not fails else f"{fails} FAILURES"); sys.exit(1 if fails else 0)
