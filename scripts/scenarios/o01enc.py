#!/usr/bin/env python3
"""o01: files on a guest ext4, an encryptor, and the files' block maps.

  o01enc.py fill <dir> <nfiles> <seed>
      nfiles files in 30 directories, sizes log-uniform 1 KiB .. 4 MiB, random bytes.
  o01enc.py encrypt <dir> <mode> <seed>
      full     read, encrypt, write back in place (each file, then fsync)
      chunks50 every other 1 MiB chunk (0, 2, 4, ...) in place  (PLAY-style)
      pct10    the first 10 % of every 1 MiB chunk in place      (Akira-style)
      newfile  write "<name>.enc" with the encrypted content, fsync, delete the original
      The "encryption" is an XOR with a random keystream: ciphertext-like bytes,
      same length, same offsets.
  o01enc.py fiemap <dir>
      {path: [[physical byte offset, length], ...]} for every file (FS_IOC_FIEMAP),
      to map files to image offsets (o01 reports files whose blocks failed to restore).
All modes print a JSON summary.
"""
import array
import fcntl
import json
import os
import random
import struct
import sys

KiB, MiB = 1024, 1 << 20
FS_IOC_FIEMAP = 0xC020660B
FIEMAP_FLAG_SYNC = 1
FIEMAP_EXTENT_LAST = 1


def files(d):
    for root, _, fs in os.walk(d):
        if "lost+found" in root:
            continue
        for f in sorted(fs):
            yield os.path.join(root, f)


def fill(d, n, seed):
    rng = random.Random(seed)
    tot = 0
    for i in range(n):
        sub = os.path.join(d, "d%02d" % (i % 30))
        os.makedirs(sub, exist_ok=True)
        size = int(2 ** rng.uniform(10, 22))
        with open(os.path.join(sub, "f%05d.dat" % i), "wb") as f:
            f.write(os.urandom(size))
        tot += size
    os.sync()
    print(json.dumps({"files": n, "bytes": tot}))


def xor(b):
    k = os.urandom(len(b))
    return bytes(x ^ y for x, y in zip(b, k)) if len(b) < 4096 else \
        (int.from_bytes(b, "little") ^ int.from_bytes(k, "little")).to_bytes(len(b), "little")


def encrypt(d, mode, seed):
    nf = nb = 0
    for p in list(files(d)):
        size = os.path.getsize(p)
        if mode == "newfile":
            data = open(p, "rb").read()
            with open(p + ".enc", "wb") as f:
                f.write(xor(data))
                f.flush()
                os.fsync(f.fileno())
            os.unlink(p)
            nb += size
        else:
            with open(p, "r+b") as f:
                if mode == "full":
                    pieces = [(0, size)]
                elif mode == "chunks50":
                    pieces = [(o, min(MiB, size - o)) for o in range(0, size, 2 * MiB)]
                elif mode == "pct10":
                    pieces = [(o, min(MiB // 10, size - o)) for o in range(0, size, MiB)]
                else:
                    sys.exit("unknown mode " + mode)
                for o, l in pieces:
                    f.seek(o)
                    b = f.read(l)
                    f.seek(o)
                    f.write(xor(b))
                    nb += l
                f.flush()
                os.fsync(f.fileno())
        nf += 1
    os.sync()
    print(json.dumps({"mode": mode, "files": nf, "bytes_encrypted": nb}))


def fiemap_one(path):
    out = []
    start = 0
    with open(path, "rb") as f:
        while True:
            n = 64
            hdr = struct.pack("=QQIIII", start, 0xFFFFFFFFFFFFFFFF, FIEMAP_FLAG_SYNC, 0, n, 0)
            buf = array.array("B", hdr + b"\0" * (56 * n))
            fcntl.ioctl(f.fileno(), FS_IOC_FIEMAP, buf, True)
            mapped = struct.unpack_from("=I", buf, 20)[0]
            last = False
            for i in range(mapped):
                lo, ph, ln, _, _, fl = struct.unpack_from("=QQQQQI", buf, 32 + 56 * i)
                out.append([ph, ln])
                start = lo + ln
                last = bool(fl & FIEMAP_EXTENT_LAST)
            if mapped == 0 or last:
                return out


def fiemap(d):
    print(json.dumps({p[len(d):].lstrip("/"): fiemap_one(p) for p in files(d)}))


if __name__ == "__main__":
    cmd = sys.argv[1]
    if cmd == "fill":
        fill(sys.argv[2], int(sys.argv[3]), int(sys.argv[4]))
    elif cmd == "encrypt":
        encrypt(sys.argv[2], sys.argv[3], int(sys.argv[4]))
    else:
        fiemap(sys.argv[2])
