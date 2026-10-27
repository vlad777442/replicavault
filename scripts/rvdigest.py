"""Canonical digests of an object's content, shared by the client side (scenarios that
record checksums at write time) and the disk side (vault-scan.py on a stopped OSD).

  data:   sha256 of the bytes
  xattrs: sha256 over the user xattrs sorted by name, each as
          len(name) | name | len(value) | value  (lengths 8-byte big-endian);
          names as librados sees them (without BlueStore's "_" prefix)
  omap:   sha256 over len(header) | header, then every key sorted as
          len(key) | key | len(value) | value

Empty xattrs or omap still have a digest (of the empty sequence, or of the empty
header), so "no xattrs" and "no omap" compare equal on both sides.
"""
import hashlib
import struct


def _lv(h, b):
    h.update(struct.pack(">Q", len(b)))
    h.update(b)


def _b(x):
    return x if isinstance(x, bytes) else x.encode("utf-8", "surrogateescape")


def data_sha256(b):
    return hashlib.sha256(b).hexdigest()


def xattrs_sha256(xattrs):
    """xattrs: {name: value} (str or bytes), user xattrs only."""
    h = hashlib.sha256()
    for k in sorted(xattrs, key=_b):
        _lv(h, _b(k))
        _lv(h, _b(xattrs[k]))
    return h.hexdigest()


def omap_sha256(header, kv):
    """header: bytes (b"" if none); kv: {key: value}."""
    h = hashlib.sha256()
    _lv(h, _b(header or b""))
    for k in sorted(kv, key=_b):
        _lv(h, _b(k))
        _lv(h, _b(kv[k]))
    return h.hexdigest()
