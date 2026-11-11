#!/usr/bin/env python3
"""o07: the clones of an RBD image's data objects, and their content, from the client.

  o07clones.py <rados-bin> <conf> <owsparse> <pool> <prefix> <out.jsonl> <clones.json>

For every object <prefix>.* in the pool: `rados listsnaps` (its clones, each with the
snaps it covers and its size). For each clone, the object read as of the newest snap
it covers is the clone's content (a snap read goes to the clone that covers the snap).
Writes manifest lines (owmanifest.py's format) named "<object>@<clone id hex>", the
identity owrun.py and owrestore.py use for a clone, to out.jsonl, and the clone list
to clones.json. Prints {"objects", "clones"}.
"""
import json
import os
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import owmanifest  # noqa: E402


def main():
    rados, conf, owsparse, pool, prefix, out, clones_out = sys.argv[1:8]
    ls = subprocess.run([rados, "-c", conf, "-p", pool, "ls"], capture_output=True, text=True, check=True)
    objs = sorted(n for n in ls.stdout.split() if n.startswith(prefix + "."))
    clones = []
    for n in objs:
        r = subprocess.run([rados, "-c", conf, "-p", pool, "listsnaps", n, "--format", "json"],
                           capture_output=True, text=True, check=True)
        j = json.loads(r.stdout)
        for c in j.get("clones", []):
            if c.get("id") == "head":
                continue
            snaps = [s["id"] if isinstance(s, dict) else s for s in c.get("snapshots", [])]
            clones.append({"name": n, "clone": int(c["id"]), "snaps": snaps, "size": c.get("size")})
    by_snap = {}
    for c in clones:
        by_snap.setdefault(max(c["snaps"]), []).append(c)
    with open(out, "w") as f, tempfile.TemporaryDirectory() as tmp:
        for snap, cs in sorted(by_snap.items()):
            names = os.path.join(tmp, "names")
            open(names, "w").write("\n".join(c["name"] for c in cs) + "\n")
            m = os.path.join(tmp, "m.jsonl")
            owmanifest.take([owsparse, conf, pool, m, "--snap", str(snap), "--names", names])
            want = {c["name"]: c for c in cs}
            for e in map(json.loads, open(m)):
                c = want[e["name"]]
                e["name"] = "%s@%x" % (e["name"], c["clone"])
                e["clone_size_listsnaps"] = c["size"]
                f.write(json.dumps(e) + "\n")
    json.dump(clones, open(clones_out, "w"))
    print(json.dumps({"objects": len(objs), "clones": len(clones)}), file=sys.stderr)


if __name__ == "__main__":
    main()
