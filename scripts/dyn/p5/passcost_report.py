#!/usr/bin/env python3
"""Tables from passcost.py's run.json (notes/dyn/pass-cost-protocol.md).   passcost_report.py run.json"""
import json, statistics as st, sys
r = json.load(open(sys.argv[1]))
med = st.median
# key of the tracer: name[2]*256 + the pool's digit
def kind(k):
    k = int(k)
    return {49: "deleted", 111: "record"}.get(k >> 8, "retired" if k == 2 else "?") + ("/p%c" % (k & 255) if k > 255 else "")
print("## Live passes: median of the four OSDs, seconds (per-call probes on, except `light`)\n")
print("| Stage | Pass | Entries | pass | scan_meta | list | getattrs | stat | rest of scan_meta | retired: total | list | stat | markers | compute_expiry | off CPU |\n|" + "---|" * 15)
for x in r["live"]:
    h = x["hosts"].values()
    def m(f):
        return med([f(v) for v in h])
    g = lambda v, a, k=None: sum(y[1] for i, y in v.get(a, {}).items() if k is None or i == k)
    n = m(lambda v: sum(y[0] for y in v.get("ga", {}).values()))
    s_meta = lambda v: sum(y[1] for i, y in v.get("st", {}).items() if i != "2")
    print("| " + " | ".join([x["stage"], x["what"], "%d" % n] + ["%.2f" % m(f) for f in (
        lambda v: v["s"], lambda v: v["scan_meta"], lambda v: g(v, "ls", "1"), lambda v: g(v, "ga"), s_meta,
        lambda v: v["scan_meta"] - g(v, "ls", "1") - g(v, "ga") - s_meta(v), lambda v: v["scan_retired"], lambda v: g(v, "ls", "2"),
        lambda v: g(v, "st", "2"), lambda v: g(v, "om", "2"), lambda v: g(v, "ce"), lambda v: v["off"])]) + " |")
print("\n## getattrs by kind and pool, µs per call (all OSDs together)\n\n| Stage | Pass | " + "kind: calls, µs |\n|---|---|---|")
for x in r["live"]:
    a = {}
    for v in x["hosts"].values():
        for k, y in v.get("ga", {}).items():
            z = a.setdefault(kind(k), [0, 0]); z[0] += y[0]; z[1] += y[1]
    if a:
        print("| %s | %s | %s |" % (x["stage"], x["what"], "; ".join("%s: %d, %.1f" % (k, n, 1e6 * s / n) for k, (n, s) in sorted(a.items()))))
print("\n## Offline reader, one OSD, no probes\n\n| Stage | Cache | Mode | Entries | Objects | Read | wall s | CPU s | list s | getattrs s | stat s | µs per entry | split | errors |\n|" + "---|" * 14)
for x in r["offline"]:
    ga, sa = (sum(v[0] for v in x[k].values()) for k in ("getattrs", "stat"))
    print("| %s | %s | %s | %d | %d | %d | %.2f | %.2f | %.2f | %.2f | %.2f | %.1f | %d | %d |" % (x["stage"], "cold" if x["cold"] else "warm", x["mode"], x["entries"], x["objects"], x["read"],
          x["wall"], x["cpu"], x["list"][0], ga, sa, 1e6 * x["wall"] / max(1, x["entries"]), x["split"], x["errors"]))
