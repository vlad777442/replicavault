#!/usr/bin/env python3
"""Release figures for rc-large-release.sh, from the OSDs' release lines. RVReclaim.cc logs
"released path=release_<kind> ... bytes=B objects=N" from the transaction's commit
callback, so a line means the release is durable.

  rlrstats.py sample OUT.jsonl LOGDIR OFFSETS.json STOPFILE CEPH CONF
      every 60 s until STOPFILE exists: one line with, per OSD, the release lines,
      objects and bytes since OFFSETS (cumulative) and BlueStore `allocated`
  rlrstats.py stats LOGDIR OFFSETS.json BOOT.json T1_S
      per OSD and in total: objects, bytes, legacy items, kinds, first and last release,
      rate; early = a line before the OSD's first rc boot + T1. Vault time runs at
      0.999x running time from legacy_vt, so no legacy item is due before wall
      boot + T1; items made after boot are due later still.
"""
import datetime
import json
import re
import subprocess
import sys
import time

RX = re.compile(r"^(\S+) .*released path=release_(\w+) (.*?)bytes=(\d+) objects=(\d+)(?: r=(-?\d+))?")
KV = re.compile(r"(\w+)=(\S+)")


def ts(s):
    return datetime.datetime.strptime(s, "%Y-%m-%dT%H:%M:%S.%f%z").timestamp()


def read_new(path, off):
    """complete lines of PATH from OFF -> (matches, new offset)"""
    with open(path, "rb") as f:
        f.seek(off)
        data = f.read()
    end = data.rfind(b"\n") + 1
    out = []
    for raw in data[:end].split(b"\n"):
        m = RX.search(raw.decode(errors="replace"))
        if m:
            out.append(m)
    return out, off + end


def sample(out, logdir, offsets, stop, ceph, conf):
    offs = {n: int(o) for n, o in json.load(open(offsets)).items()}
    cum = {n: {"lines": 0, "objects": 0, "bytes": 0} for n in offs}
    while True:
        rec = {"t": round(time.time(), 1), "osd": {}}
        for n in offs:
            ms, offs[n] = read_new("%s/osd.%s.log" % (logdir, n), offs[n])
            for m in ms:
                cum[n]["lines"] += 1
                cum[n]["objects"] += int(m.group(5))
                cum[n]["bytes"] += int(m.group(4))
            alloc = None
            try:
                p = subprocess.run([ceph, "-c", conf, "tell", "osd." + n, "perf", "dump", "bluestore", "-f", "json"],
                                   capture_output=True, timeout=30)
                alloc = json.loads(p.stdout)["bluestore"]["allocated"]
            except (subprocess.TimeoutExpired, ValueError, KeyError):
                pass
            rec["osd"][n] = dict(cum[n], allocated=alloc)
        with open(out, "a") as f:
            f.write(json.dumps(rec) + "\n")
        try:
            open(stop).close()
            return
        except OSError:
            pass
        time.sleep(60)


def stats(logdir, offsets, boot, t1):
    offs = json.load(open(offsets))
    boot = json.load(open(boot))
    tot = {"objects": 0, "bytes": 0, "lines": 0, "legacy_objects": 0, "early": 0, "r_nonzero": 0,
           "expiry_after_now": 0, "first": None, "last": None, "per_kind": {}, "per_osd": {}}
    for n, off in offs.items():
        b = boot[n]
        c = b["clock"]
        # first rc boot on the wall clock, from the clock dump taken at wall b["wall"]
        boot_wall = b["wall"] - (c["vt_ns"] - c["legacy_vt_ns"]) / 0.999 / 1e9
        due = boot_wall + t1
        o = {"objects": 0, "bytes": 0, "lines": 0, "legacy_objects": 0, "early": 0, "first": None, "last": None,
             "boot_wall": round(boot_wall, 1), "legacy_due_wall": round(due, 1), "early_examples": []}
        ms, _ = read_new("%s/osd.%s.log" % (logdir, n), int(off))
        for m in ms:
            t = ts(m.group(1))
            ob, by = int(m.group(5)), int(m.group(4))
            kv = dict(KV.findall(m.group(3)))
            o["lines"] += 1
            o["objects"] += ob
            o["bytes"] += by
            if kv.get("legacy") == "1":
                o["legacy_objects"] += ob
            if m.group(6) not in (None, "0"):
                tot["r_nonzero"] += 1
            try:
                if int(kv["expiry"]) > int(kv["now_vt"]):
                    tot["expiry_after_now"] += 1
            except (KeyError, ValueError):
                pass
            if t < due - 1:
                o["early"] += 1
                if len(o["early_examples"]) < 5:
                    o["early_examples"].append(m.group(0)[:300])
            k = tot["per_kind"].setdefault(m.group(2), [0, 0])
            k[0] += ob
            k[1] += by
            o["first"] = t if o["first"] is None else o["first"]
            o["last"] = t
        if o["first"] is not None:
            span = max(1.0, o["last"] - o["first"])
            o["seconds"] = round(o["last"] - o["first"], 1)
            o["objects_per_s"] = round(o["objects"] / span, 1)
            o["MiB_per_s"] = round(o["bytes"] / 2**20 / span, 2)
            o["last_after_due_s"] = round(o["last"] - due, 1)
            o["first_after_due_s"] = round(o["first"] - due, 1)
            tot["first"] = o["first"] if tot["first"] is None else min(tot["first"], o["first"])
            tot["last"] = o["last"] if tot["last"] is None else max(tot["last"], o["last"])
        for k in ("objects", "bytes", "lines", "legacy_objects", "early"):
            tot[k] += o[k]
        tot["per_osd"][n] = o
    if tot["first"] is not None:
        tot["seconds"] = round(tot["last"] - tot["first"], 1)
    print(json.dumps(tot))


if __name__ == "__main__":
    if sys.argv[1] == "sample":
        sample(*sys.argv[2:8])
    else:
        stats(sys.argv[2], sys.argv[3], sys.argv[4], float(sys.argv[5]))
