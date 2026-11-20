#!/usr/bin/env python3
"""Merge a scenario's policy file with the dev cluster's site base (rcommon.sh RC_BASE).

  rcpolicymerge.py BASE SCENARIO                  # merged policy on stdout
  rcpolicymerge.py --add-pools IDS "T1 T2 T3" BASE   # BASE with [pool N] windows set for IDS

Merge: [global] is the scenario's (the base's if the scenario has none); [default] is the
base's (the scenario's if the base has none); every [pool N] of the scenario, then every
[pool N] of the base the scenario does not name. The OSD rejects duplicate sections
(os/RVPolicy.cc:176, :192), which is why the files are merged, not concatenated.
Comments and blank lines are dropped. A line before the first section, or a section
other than [global], [default], [pool N], is an error (exit 1): the scenario's broken
files (r04) are installed directly, never merged.
"""
import re
import sys

POOL = re.compile(r"^pool\s+(\d+)$")


def parse(path):
    secs, cur = {}, None
    for n, raw in enumerate(open(path), 1):
        line = raw.split("#", 1)[0].split(";", 1)[0].strip()
        if not line:
            continue
        if line.startswith("[") and line.endswith("]"):
            h = line[1:-1].strip()
            m = POOL.match(h)
            cur = ("pool", int(m.group(1))) if m else h
            if cur not in ("global", "default") and not m:
                sys.exit("%s:%d: unknown section [%s]" % (path, n, h))
            if cur in secs:
                sys.exit("%s:%d: duplicate section [%s]" % (path, n, h))
            secs[cur] = []
            continue
        if cur is None or "=" not in line:
            sys.exit("%s:%d: not a key = value line in a section" % (path, n))
        secs[cur].append(line)
    return secs


def head(k):
    return "[pool %d]" % k[1] if isinstance(k, tuple) else "[%s]" % k


def emit(secs, order):
    out = []
    for k in order:
        out.append(head(k))
        out.extend(secs[k])
    return "\n".join(out) + "\n"


def main():
    a = sys.argv[1:]
    if a and a[0] == "--add-pools":
        ids, win, base = a[1], a[2], a[3]
        b = parse(base)
        for i in (int(x) for x in ids.split(",") if x):
            b[("pool", i)] = ["windows = %s" % win]
        named = [k for k in ("global", "default") if k in b]
        pools = sorted(k for k in b if isinstance(k, tuple))
        sys.stdout.write(emit(b, named + pools))
        return
    base, scen = parse(a[0]), parse(a[1])
    m, order = {}, []
    for k, src in (("global", scen if "global" in scen else base), ("default", base if "default" in base else scen)):
        if k in src:
            m[k] = src[k]
            order.append(k)
    for k in sorted(x for x in scen if isinstance(x, tuple)):
        m[k] = scen[k]
    for k in sorted(x for x in base if isinstance(x, tuple)):
        m.setdefault(k, base[k])
    order += sorted(k for k in m if isinstance(k, tuple))
    sys.stdout.write(emit(m, order))


if __name__ == "__main__":
    main()
