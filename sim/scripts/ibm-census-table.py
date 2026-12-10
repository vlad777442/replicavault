#!/usr/bin/env python3
"""Tabulate ibmstat outputs (one <trace>.txt per trace) into one TSV, one row per trace."""
import os, sys
d = sys.argv[1]
cols = ["trace", "lines", "bad", "keys", "span_h", "GET", "PUT", "HEAD", "DELETE", "other_methods",
        "put_bytes", "COPY", "copy_bytes", "delete_of_known", "delete_of_unknown", "delete_bytes_known",
        "put_over_existing", "put_over_bytes", "ranged_non_get",
        "destroyed_bytes", "destroyed_share_of_put_copy_bytes", "destroyed_bytes_per_day"]
print("\t".join(cols))
for f in sorted(os.listdir(d)):
    if not f.endswith(".txt"):
        continue
    kv, meth, in_m = {}, {}, False
    for line in open(os.path.join(d, f)):
        p = line.rstrip("\n").split("\t")
        if p[0] == "method":
            in_m = True; continue
        if in_m and len(p) == 5:
            meth[p[0]] = (int(p[1]), int(p[4])); continue
        in_m = False
        if len(p) == 2:
            kv[p[0]] = p[1]
    g = lambda k: int(kv.get(k, 0))
    destroyed = g("delete_bytes_known") + g("put_over_bytes")
    put_b = meth.get("PUT", (0, 0))[1]
    cp_n, cp_b = meth.get("COPY", (0, 0))
    wr_b = put_b + cp_b
    span_d = float(kv.get("span_h", 0)) / 24 or 1
    other = sum(n for m, (n, _) in meth.items() if m not in ("GET", "PUT", "HEAD", "DELETE"))
    row = [f[:-4], g("lines"), g("bad"), g("keys"), kv.get("span_h"),
           meth.get("GET", (0,))[0], meth.get("PUT", (0,))[0], meth.get("HEAD", (0,))[0],
           meth.get("DELETE", (0,))[0], other, put_b, cp_n, cp_b,
           g("delete_of_known"), g("delete_of_unknown"), g("delete_bytes_known"),
           g("put_over_existing"), g("put_over_bytes"), g("ranged_non_get"),
           destroyed, f"{destroyed / wr_b:.4f}" if wr_b else "NA", int(destroyed / span_d)]
    print("\t".join(map(str, row)))
