#!/usr/bin/env python3
"""Sample every OSD's ReplicaVault clock and place its epoch boundaries in wall time.

Run on node0 as root (the primary's admin keyring). Uses `ceph tell osd.N rv clock dump`.
    rv-epochs.py sample [--osds 0,1,..] [--out FILE.jsonl]   one JSON line per call (appended)
    rv-epochs.py next   [--osds ...]                          the next group of boundaries:
                                                              its earliest and latest, and G
    rv-epochs.py watch  --every 10 --out FILE.jsonl           sample until killed (P0)
    rv-epochs.py wait   [--osds ...] [--margin S]             sleep until S seconds after the
                                                              latest next boundary; print it
A boundary's wall time is estimated as wall_at_sample + (epoch_seconds - vt mod epoch_seconds),
i.e. assuming the vault clock runs at wall rate until then (it does while the OSD is up). The
ceph tell round trip (tens of ms) bounds the estimate's error; it is recorded per sample.
In wall-epoch mode (rv_epoch_clock = wall) the dump says so and boundaries are wall multiples.
"""
import argparse
import json
import subprocess
import sys
import time

CEPH = "/usr/local/bin/ceph"


def osds(arg):
    if arg:
        return [int(x) for x in arg.split(",")]
    return [int(x) for x in json.loads(subprocess.run([CEPH, "osd", "ls", "--format", "json"],
                                                      capture_output=True, text=True, check=True).stdout)]


def dump(o):
    t0 = time.time()
    p = subprocess.run([CEPH, "tell", "osd.%d" % o, "rv", "clock", "dump"], capture_output=True, text=True)
    t1 = time.time()
    if p.returncode:
        return {"osd": o, "error": p.stderr.strip()[-200:], "wall": (t0 + t1) / 2}
    d = json.loads(p.stdout)
    wall = (t0 + t1) / 2
    es = d["epoch_seconds"]
    vt = d["vt_ns"] / 1e9
    ew = d.get("epoch_wall", False)
    # wall-numbered epochs (rv_epoch_clock = wall): boundaries are wall multiples of the epoch
    # length, on the OSD host's clock (chrony; its offset is recorded separately)
    into = (wall % es) if ew else (vt % es)
    to_next = es - into
    return {"osd": o, "wall": wall, "rtt": t1 - t0, "vt": vt, "epoch": d["epoch"], "epoch_seconds": es,
            "epoch_wall": ew, "started": d.get("started"),
            "into_epoch": into, "next_boundary_wall": wall + to_next,
            "last_boundary_wall": wall + to_next - es}


def sample(ids):
    return {"t": time.time(), "osds": [dump(o) for o in ids]}


def summary(s):
    """Boundaries repeat every epoch, so the OSDs' boundaries are phases on a circle of one
    epoch. The group of boundaries that belong together is the shortest arc covering every
    phase; G is its length, and its start is the earliest boundary of the group."""
    ok = [d for d in s["osds"] if "error" not in d]
    es = ok[0]["epoch_seconds"]
    ph = sorted((d["next_boundary_wall"] % es, d["osd"]) for d in ok)
    gaps = [((ph[(i + 1) % len(ph)][0] - ph[i][0]) % es, i) for i in range(len(ph))]
    big, j = max(gaps) if len(ph) > 1 else (es, 0)
    start = ph[(j + 1) % len(ph)][0]
    G = (es - big) % es
    now = s["t"]
    nxt = now - (now % es) + start
    if nxt <= now:
        nxt += es
    # inside a group now: its earliest boundary has passed and its latest has not
    inside = nxt - es + G > now
    return {"t": now, "osds": len(ok), "errors": [d["osd"] for d in s["osds"] if "error" in d],
            "epoch_seconds": es, "G": G, "inside_gap_now": inside,
            "next_earliest": nxt, "next_latest": nxt + G,
            "last_earliest": nxt - es, "last_latest": nxt - es + G,
            "per_osd_phase": {o: round((p - start) % es, 3) for p, o in ph},
            "per_osd_next": {d["osd"]: round(d["next_boundary_wall"], 3) for d in ok},
            "max_rtt": max(d["rtt"] for d in ok)}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["sample", "next", "watch", "wait"])
    ap.add_argument("--osds")
    ap.add_argument("--out")
    ap.add_argument("--every", type=float, default=10)
    ap.add_argument("--margin", type=float, default=5)
    a = ap.parse_args()
    ids = osds(a.osds)
    if a.cmd in ("sample", "watch"):
        while True:
            s = sample(ids)
            line = json.dumps(s)
            if a.out:
                with open(a.out, "a") as f:
                    f.write(line + "\n")
            else:
                print(line, flush=True)
            if a.cmd == "sample":
                return
            time.sleep(max(0, a.every - (time.time() - s["t"])))
    s = summary(sample(ids))
    if a.cmd == "next":
        print(json.dumps(s))
        return
    target = s["next_latest"] + a.margin
    time.sleep(max(0, target - time.time()))
    print(json.dumps({"waited_until": target, **s}))


if __name__ == "__main__":
    sys.exit(main())
