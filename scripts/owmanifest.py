#!/usr/bin/env python3
"""Client-side checksums for the overwrite-retention scenarios (OW_CRITERIA.md:
"epoch-start state ... as recorded by the client").

  owmanifest.py take <owsparse> <conf> <pool> <out.jsonl> [--snap ID] [--ns NS]
                     [--names FILE]          (default: every object in the pool)
  owmanifest.py diff <a.jsonl> <b.jsonl>     JSON: objects that differ, created, removed

One JSON line per object:
  {"name", "exists", "size", "sha256", "extents": [[off, len], ...], "blocks": "<hex>"}
"sha256" is over the object's bytes (holes read as zeros), "extents" are the ranges
holding data (a sparse read, see owsparse.cc), and "blocks" is the concatenation of an
8-byte blake2b per 4 KiB block (the last block may be short): the per-4 KiB checksums
CLAUDE.md asks for on RBD images, used to report which blocks fail to restore.
"""
import hashlib
import json
import subprocess
import sys

BLOCK = 4096


def block_digests(data):
    return "".join(hashlib.blake2b(data[i:i + BLOCK], digest_size=8).hexdigest()
                   for i in range(0, len(data), BLOCK))


def entry(name, exists, size, extents, data):
    return {"name": name, "exists": exists, "size": size,
            "sha256": hashlib.sha256(data).hexdigest() if exists else None,
            "extents": extents, "blocks": block_digests(data) if exists else ""}


def take(argv):
    owsparse, conf, pool, out = argv[:4]
    rest = argv[4:]
    args = [owsparse, conf, pool]
    names = None
    i = 0
    while i < len(rest):
        if rest[i] in ("--snap", "--ns"):
            args += [rest[i], rest[i + 1]]
            i += 2
        elif rest[i] == "--names":
            names = open(rest[i + 1]).read()
            i += 2
        else:
            sys.exit("unknown argument %s" % rest[i])
    if names is None:
        args.append("--all")
    p = subprocess.Popen(args, stdin=subprocess.PIPE if names is not None else subprocess.DEVNULL,
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if names is not None:
        p.stdin.write(names.encode())
        p.stdin.close()
    n = 0
    with open(out, "w") as f:
        while True:
            hdr = p.stdout.readline()
            if not hdr:
                break
            h = json.loads(hdr)
            data = p.stdout.read(h["size"]) if h["exists"] else b""
            if len(data) != h["size"]:
                sys.exit("short read for %s" % h["name"])
            f.write(json.dumps(entry(h["name"], h["exists"], h["size"], h["extents"], data)) + "\n")
            n += 1
    err = p.stderr.read().decode(errors="replace")
    if p.wait() != 0:
        sys.exit("owsparse failed: %s" % err[-2000:])
    print(json.dumps({"objects": n, "out": out}))


def load(path):
    return {e["name"]: e for e in map(json.loads, open(path))}


def diff(argv):
    a, b = load(argv[0]), load(argv[1])
    changed, created, removed = [], [], []
    for n in sorted(set(a) | set(b)):
        ea, eb = a.get(n), b.get(n)
        xa = bool(ea and ea["exists"])
        xb = bool(eb and eb["exists"])
        if xa and not xb:
            removed.append(n)
        elif xb and not xa:
            created.append(n)
        elif xa and (ea["sha256"] != eb["sha256"] or ea["size"] != eb["size"]
                     or ea["extents"] != eb["extents"]):
            changed.append(n)
    print(json.dumps({"changed": changed, "created": created, "removed": removed}))


if __name__ == "__main__":
    {"take": take, "diff": diff}[sys.argv[1]](sys.argv[2:])
