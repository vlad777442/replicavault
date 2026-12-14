#!/usr/bin/env python3
"""ReplicaVault's restore path for destroyed objects and pools (E1, A1-A5; plan.md §3): every
object of the given pools is brought back to its state just before its destruction, from
the vault (deleted objects: rv1_* entries) and from retired PG collections (deleted pools),
read offline, and written into a restore pool. Interface-level reassembly (an RBD image,
RGW objects, CephFS files) is done from the restore pool by e1.py.

Run on node0 as root (sudo -E, rv-env):
  rv-restore.py export  --pool-ids ID[,ID] --dir D [--osds all|N,N] [--no-fsck] [--ow-jobs F]
  rv-restore.py ow-write --dir D --pool P [--image I --dest-image J] --dest-pool R
  rv-restore.py select  --dir D --before WALL [--pool-ids ID[,ID]]
  rv-restore.py write   --dir D --map OLDID=POOL[,OLDID=POOL] [--names-file F]
  rv-restore.py rgw     --dir D --pool-id ID --data-pool P --bucket B
  rv-restore.py cephfs  --dir D --pool-id ID --fs-name F --data-pool P --meta-pool P
  rv-restore.py rbd     --dir D --pool-id ID [--nspace NS] --image NAME --dest-pool P --dest-image NAME

export: per OSD, one at a time (noout; the cluster stays available with size 3): stop it,
  BlueStore fsck --deep (unless --no-fsck), vault-scan.py --pools IDs --export-vault (every
  intact vault entry of those pools) --retired --export (every object of their retired
  collections), restart, wait for active+clean, copy the export to D/export/osd<N>/.
  Pool IDs are given, not names: a deleted pool's name no longer resolves.
select: for each original object (pool, namespace, locator, name, snap) the copy to restore:
  the newest intact vault entry vaulted at or before WALL (the incident's end), or a retired
  collection's object, whichever is newer by the object version (rv.version / the object's
  own version). A retired object wins (it was alive at the pool's deletion). Several holders' copies of the same version are equal by construction;
  their digests are compared and any disagreement is reported. Writes D/select.json: per
  object the chosen copy, its holders and source, and every alternative's digest.
write: write the selected objects into the restore pools (data, user xattrs, omap header and
  keys; same namespace, locator and name; a clone as <name>@<snap>). D/write.json.
"""
import argparse
import io
import json
import os
import subprocess
import sys
import tarfile
import time
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", ".."))
CEPH = "/usr/local/bin/ceph"
CONF = "/etc/ceph/ceph.conf"
FILES = [os.path.join(REPO, "scripts", f) for f in ("vault-scan.py", "rvdigest.py", "owrestore.py")]
sys.path.insert(0, os.path.join(REPO, "scripts"))
REMOTE = "/usr/local/lib/rv-scan"


def sh(cmd, check=True, timeout=7200, text=True):
    if cmd[0] in ("ssh", "scp") and os.geteuid() == 0 and os.environ.get("SUDO_USER"):
        cmd = ["sudo", "-u", os.environ["SUDO_USER"]] + cmd
    r = subprocess.run(cmd, capture_output=True, text=text, timeout=timeout)
    if check and r.returncode:
        raise RuntimeError("%s: rc=%d %s" % (" ".join(cmd)[:200], r.returncode, str(r.stderr)[-400:]))
    return r


def on(h, script, **kw):
    return sh(["ssh", "-n", "root@" + h, ". /usr/local/lib/rv-env; " + script], **kw)


def cj(*a):
    return json.loads(sh([CEPH] + list(a) + ["-f", "json"]).stdout)


def settled(state):
    """A PG state that is safe to treat as clean: active and clean (in Ceph, clean already
    means every replica present and up == acting). Extra flags such as +scrubbing,
    +snaptrim_error or +inconsistent do not block: c2/s2/r4 had one fully replicated
    active+clean+snaptrim_error PG on a B1 pool, and an exact 'active+clean' test burned
    every per-OSD wait (8 x 30 min) until the RV export timed out. Degraded, undersized,
    peering, remapped, backfilling or stale PGs still block."""
    p = state.split("+")
    return "active" in p and "clean" in p and "stale" not in p


def wait_clean(timeout=1800):
    t_end = time.time() + timeout
    while time.time() < t_end:
        s = cj("pg", "stat")
        s = s.get("pg_summary", s)   # 19.2: the counts sit under pg_summary
        n = s.get("num_pgs", 0)
        clean = sum(x["num"] for x in s.get("num_pg_by_state", []) if settled(x["name"]))
        if n and clean == n:
            return True
        time.sleep(3)
    return False


def cmd_export(a):
    ids = a.pool_ids
    osds = sorted(int(x) for x in cj("osd", "ls")) if a.osds == "all" else [int(x) for x in a.osds.split(",")]
    per = {}
    ow = ow_plan(a) if a.ow_jobs else None
    for osd in osds:
        h = cj("osd", "find", str(osd))["host"]
        rec = {"host": h}
        ow_lines = {}
        if ow:
            for j in ow["jobs"]:
                ls = [{"name": x["name"], "pg": x["pg"], "start": ow["starts"][str(osd)]["start"], "exists": True}
                      for x in j["objects"] if x["primary"] == osd]
                if ls:
                    # several jobs can share a pool (two images in one RBD pool): accumulate
                    ow_lines.setdefault(j["pool_id"], []).extend(ls)
            rec["ow_objects"] = {str(k): len(v) for k, v in ow_lines.items()}
        sh(["scp", "-q"] + FILES + ["root@%s:/tmp/" % h])
        on(h, "install -d %s && install -m 0644 %s %s/" % (
            REMOTE, " ".join("/tmp/" + os.path.basename(f) for f in FILES), REMOTE))
        ex = "/var/tmp/rvx-%d" % osd
        on(h, "rm -rf %s; mkdir -p %s/vault %s/retired" % (ex, ex, ex))
        for pid, ls in ow_lines.items():
            on(h, "mkdir -p %s/ow/%d; cat > %s/ow/exp-%d.jsonl <<'EOF'\n%s\nEOF" % (
                ex, pid, ex, pid, "\n".join(json.dumps(l) for l in ls)))
        sh([CEPH, "osd", "set", "noout"])
        try:
            rec["stop_begin"] = time.time()
            on(h, "systemctl stop rv-ceph@osd.%d" % osd, timeout=600)
            rec["stopped"] = time.time()
            path = "/var/lib/ceph/osd/ceph-%d" % osd
            if not a.no_fsck:
                r = on(h, "set -o pipefail; ceph-bluestore-tool fsck --deep true --path %s 2>&1 | tail -3" % path,
                       check=False)
                rec["fsck_rc"], rec["fsck"] = r.returncode, r.stdout[-300:]
                rec["fsck_done"] = time.time()
            r = on(h, "python3 %s/vault-scan.py $(command -v ceph-objectstore-tool) %s %d /var/tmp/rvx-mnt-%d "
                      "--pools %s --export-vault %s/vault --retired --export %s/retired"
                   % (REMOTE, path, osd, osd, ids, ex, ex), check=False)
            rec["scan_rc"], rec["scan_err"] = r.returncode, r.stderr[-500:]
            rec["scanned"] = time.time()
            with open(os.path.join(a.dir, "scan-osd%d.jsonl" % osd), "w") as f:
                f.write(r.stdout)
            rec["ow_rc"] = {}
            for pid in ow_lines:
                r = on(h, "python3 %s/owrestore.py $(command -v ceph-objectstore-tool) %s %d /var/tmp/rvx-mnt-%d "
                          "--pool %d --expect %s/ow/exp-%d.jsonl --dump %s/ow/%d"
                       % (REMOTE, path, osd, osd, pid, ex, pid, ex, pid), check=False)
                rec["ow_rc"][str(pid)] = r.returncode
                if r.returncode:
                    rec.setdefault("ow_err", {})[str(pid)] = r.stderr[-500:]
                with open(os.path.join(a.dir, "owrestore-osd%d-pool%d.jsonl" % (osd, pid)), "w") as f:
                    f.write(r.stdout)
                record_starts([json.loads(l) for l in r.stdout.splitlines() if l.startswith("{")],
                              rec.setdefault("ow_start", {}).setdefault(str(pid), dict(ow["starts"][str(osd)])))
            rec["scanned"] = time.time()
        finally:
            on(h, "systemctl start rv-ceph@osd.%d" % osd, check=False, timeout=600)
            rec["started"] = time.time()
            for _ in range(100):
                if any(o["osd"] == osd and o["up"] for o in cj("osd", "dump")["osds"]):
                    break
                time.sleep(3)
            sh([CEPH, "osd", "unset", "noout"], check=False)
        rec["clean"] = wait_clean()
        tb = on(h, "cd %s && tar cf - ." % ex, text=False).stdout
        d = os.path.join(a.dir, "export", "osd%d" % osd)
        os.makedirs(d, exist_ok=True)
        with tarfile.open(fileobj=io.BytesIO(tb)) as t:
            t.extractall(d, filter="data")
        on(h, "rm -rf %s" % ex, check=False)
        rec["fetched"] = time.time()
        rec["down_s"] = rec["started"] - rec["stop_begin"]
        per[osd] = rec
        print("osd.%d on %s: fsck rc=%s, scan rc=%s, down %.0f s, %s" % (
            osd, h, rec.get("fsck_rc"), rec["scan_rc"], rec["down_s"], "clean" if rec["clean"] else "NOT clean"),
            flush=True)
    ow_ok = all(rc == 0 for r in per.values() for rc in r.get("ow_rc", {}).values())
    json.dump({"pool_ids": ids, "osds": per, "ow_all_ok": ow_ok, "fsck_all_clean": all(
        r.get("fsck_rc", 0) == 0 for r in per.values()), "scan_all_ok": all(r["scan_rc"] == 0 for r in per.values())},
        open(os.path.join(a.dir, "export.json"), "w"), indent=1)
    if any(r["scan_rc"] for r in per.values()) or not ow_ok:
        sys.exit("scan failed on %s; ow ok %s" % ([o for o, r in per.items() if r["scan_rc"]], ow_ok))


def version_key(v):
    """'epoch'version' -> (epoch, version)."""
    try:
        e, n = v.split("'")
        return (int(e), int(n))
    except (ValueError, AttributeError):
        return (-1, -1)


def wall_of(iso):
    return datetime.fromisoformat(iso).timestamp()


def sha_file(p):
    import hashlib
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


WALL_SLACK = 2.0


def epoch_starts(path, at, osds):
    """Each OSD's epoch start at wall time `at`, in its vault time (rv-rbd-restore.py, P0)."""
    last = {}
    for line in open(path):
        s = json.loads(line)
        for d in s["osds"]:
            if "error" in d or d["wall"] > at:
                continue
            last[d["osd"]] = d
    out = {}
    for o in osds:
        d = last.get(o)
        if d is None:
            sys.exit("no clock sample of osd.%d before %s" % (o, at))
        es = d["epoch_seconds"]
        vt = d["vt"] + (at - d["wall"])
        if d.get("epoch_wall"):
            bw = (at // es) * es
            out[str(o)] = {"vt_at": vt, "start": vt - (at - bw) - WALL_SLACK, "epoch": int(bw // es),
                           "epoch_seconds": es, "epoch_wall": True, "start_wall": bw, "wall_slack": WALL_SLACK,
                           "vt_minus_wall": d["vt"] - d["wall"], "sample_age": at - d["wall"]}
        else:
            t0 = (vt // es) * es
            out[str(o)] = {"vt_at": vt, "start": t0, "epoch": int(t0 // es), "epoch_seconds": es,
                           "start_wall": at - (vt - t0), "sample_age": at - d["wall"]}
    return out


def record_starts(lines, rec):
    if not rec.get("epoch_wall"):
        return
    st = sorted({x["start"] for x in lines if x.get("kind") == "record" and x.get("epoch") == rec["epoch"]})
    rec["record_starts_vt"] = st
    if st:
        rec["record_start_minus_boundary_s"] = [x - rec["vt_minus_wall"] - rec["start_wall"] for x in st]


def ow_plan(a):
    """--ow-jobs FILE: {"at": incident start (wall), "epochs": rv-epochs.py samples,
    "jobs": [{"pool": NAME, "names": [...]} | {"pool": NAME, "image": NAME}]}. Every object's
    PG and acting primary now (the copy restored; P0 showed the retainers' agree), and each
    primary's epoch start at "at". Written to D/ow-plan.json."""
    import pgmap
    spec = json.load(open(a.ow_jobs))
    pools = {p["pool_name"]: p for p in cj("osd", "pool", "ls", "detail")}
    jobs = []
    for j in spec["jobs"]:
        p = pools[j["pool"]]
        pid, pg_num = p["pool_id"], p["pg_num"]
        acting = {x["pgid"]: x["acting"] for x in cj("pg", "ls-by-pool", j["pool"])["pg_stats"]}
        job = {"pool": j["pool"], "pool_id": pid}
        if "image" in j:
            info = json.loads(sh(["rbd", "info", "--format", "json", "%s/%s" % (j["pool"], j["image"])]).stdout)
            osz = 1 << info["order"]
            names = ["%s.%016x" % (info["block_name_prefix"], o) for o in range(-(-info["size"] // osz))]
            job.update(image=j["image"], object_size=osz, size=info["size"])
        else:
            names = j["names"]
        job["objects"] = []
        for n in names:
            pg = pgmap.pg_of(pid, pg_num, n)
            job["objects"].append({"name": n, "pg": pg, "primary": acting[pg][0]})
        jobs.append(job)
    osds = sorted({x["primary"] for j in jobs for x in j["objects"]})
    plan = {"at": spec["at"], "epochs": spec["epochs"], "jobs": jobs,
            "starts": epoch_starts(spec["epochs"], spec["at"], osds)}
    json.dump(plan, open(os.path.join(a.dir, "ow-plan.json"), "w"), indent=1)
    return plan


def cmd_ow_write(a):
    """The epoch-start states dumped by export --ow-jobs, written out: for an image, into a new
    image --dest-image in --dest-pool (objects absent at the epoch start stay unallocated); for
    a librados pool, every object that existed at the epoch start into --dest-pool under its
    name. D/ow-write-<pool>[-<image>].json."""
    import rados
    plan = json.load(open(os.path.join(a.dir, "ow-plan.json")))
    job = [j for j in plan["jobs"] if j["pool"] == a.pool and j.get("image") == a.image][0]
    c = rados.Rados(conffile=CONF)
    c.connect()
    io_ = c.open_ioctx(a.dest_pool)
    t0, res = time.time(), []
    img = None
    if a.image:
        import rbd
        rbd.RBD().create(io_, a.dest_image, job["size"], old_format=False, features=rbd.RBD_FEATURE_LAYERING)
        img = rbd.Image(io_, a.dest_image)
    for i, x in enumerate(job["objects"]):
        p = os.path.join(a.dir, "export", "osd%d" % x["primary"], "ow", str(job["pool_id"]), x["name"] + ".head")
        if not os.path.exists(p):
            res.append({"name": x["name"], "existed0": False, "primary": x["primary"]})
            continue
        b = open(p, "rb").read()
        if img is not None:
            b = b[:job["object_size"]]
            if b.count(0) != len(b):
                img.write(b, i * job["object_size"])
        else:
            io_.write_full(x["name"], b)
        res.append({"name": x["name"], "existed0": True, "size": len(b), "primary": x["primary"]})
    if img is not None:
        img.flush()
        img.close()
    io_.close()
    c.shutdown()
    tag = a.pool + ("-" + a.image if a.image else "")
    json.dump({"pool": a.pool, "image": a.image, "dest": a.dest_pool + ("/" + a.dest_image if a.image else ""),
               "seconds": time.time() - t0, "objects": res},
              open(os.path.join(a.dir, "ow-write-%s.json" % tag), "w"), indent=1)
    print("%s: %d objects, %d existed at the epoch start -> %s in %.1f s" % (
        tag, len(res), sum(r["existed0"] for r in res), a.dest_pool, time.time() - t0))


def cmd_select(a):
    ids = set(a.pool_ids.split(",")) if a.pool_ids else None
    cands = {}
    root = os.path.join(a.dir, "export")
    for od in sorted(os.listdir(root)):
        osd = int(od[3:])
        vd = os.path.join(root, od, "vault")
        for v in sorted(os.listdir(vd)) if os.path.isdir(vd) else []:
            m = json.load(open(os.path.join(vd, v, "meta.json")))
            rv = m["rv"]
            if not v.startswith("rv1_") or (ids and rv.get("rv.pool") not in ids):
                continue
            at = wall_of(rv["rv.vaulted_at"])
            if at > a.before:
                continue
            ident = (rv["rv.pool"], rv.get("rv.nspace", ""), rv.get("rv.key", ""), rv["rv.oid"], rv.get("rv.snap", "head"))
            cands.setdefault(ident, []).append({
                "src": "vault", "osd": osd, "path": os.path.join(vd, v), "version": rv.get("rv.version"),
                "vaulted_at": at, "role": rv.get("rv.role"), "reason": rv.get("rv.reason"),
                "sha256": m.get("data_sha256")})
        rd = os.path.join(root, od, "retired")
        for n in sorted(os.listdir(rd)) if os.path.isdir(rd) else []:
            mp = os.path.join(rd, n, "meta.json")
            if not os.path.exists(mp):
                continue
            m = json.load(open(mp))
            if m.get("kind") != "retired_object" or (ids and str(m["pool"]) not in ids):
                continue
            ident = (str(m["pool"]), m.get("nspace", ""), m.get("key", ""), m["name"], m.get("snap", "head"))
            cands.setdefault(ident, []).append({
                "src": "retired", "osd": osd, "path": os.path.join(rd, n), "version": m.get("version"),
                "pgid": m.get("pgid"), "sha256": m.get("data_sha256")})
    out, disagree = [], 0
    for ident, cs in sorted(cands.items()):
        # a retired collection's object was alive when its pool was deleted: newer than any
        # vault entry of it. Among vault entries: the newest object version, then the latest
        # vaulting, then the primary's copy.
        cs.sort(key=lambda c: (c["src"] == "retired", version_key(c["version"]), c.get("vaulted_at", 0),
                               c.get("role") == "primary"), reverse=True)
        best = cs[0]
        same = [c for c in cs if c["src"] == best["src"] and c["version"] == best["version"]]
        dis = len({c["sha256"] for c in same}) > 1
        disagree += dis
        out.append({"pool": ident[0], "nspace": ident[1], "key": ident[2], "name": ident[3], "snap": ident[4],
                    "chosen": best, "holders": sorted({c["osd"] for c in same}), "copies": len(cs),
                    "holders_disagree": dis,
                    "alternatives": [{k: c.get(k) for k in ("src", "osd", "version", "sha256")} for c in cs[1:]]})
    json.dump({"before": a.before, "objects": out, "holders_disagree": disagree},
              open(os.path.join(a.dir, "select.json"), "w"), indent=1)
    print("selected %d objects (%d with disagreeing holders)" % (len(out), disagree))


def relayout(b, pool_id):
    """A CephFS file_layout_t (struct_v 2: stripe_unit, stripe_count, object_size u32, pool_id
    s64, pool_ns) pointed at the restore pool: cephfs-data-scan takes a file's layout from this
    xattr, and the original pool no longer holds the data."""
    if len(b) < 26 or b[0] != 2 or int.from_bytes(b[2:6], "little") != len(b) - 6:
        raise ValueError("unexpected layout encoding %s" % b.hex())
    return b[:18] + int(pool_id).to_bytes(8, "little", signed=True) + b[26:]


def cmd_write(a):
    import rados
    dest = dict(x.split("=", 1) for x in a.map.split(","))
    sel = json.load(open(os.path.join(a.dir, "select.json")))["objects"]
    only = set(json.load(open(a.names_file))) if a.names_file else None
    c = rados.Rados(conffile=CONF)
    c.connect()
    ios, res, t0 = {}, [], time.time()
    for o in sel:
        if o["pool"] not in dest or (only is not None and o["name"] not in only):
            continue
        io_ = ios.get(o["pool"]) or ios.setdefault(o["pool"], c.open_ioctx(dest[o["pool"]]))
        io_.set_namespace(o["nspace"])
        io_.set_locator_key(o["key"])
        name = o["name"] if o["snap"] == "head" else "%s@%s" % (o["name"], o["snap"])
        p = o["chosen"]["path"]
        data = open(os.path.join(p, "data"), "rb").read()
        io_.write_full(name, data)
        for k, v in json.load(open(os.path.join(p, "xattrs.json"))).items():
            if k.startswith("rv."):   # the vault entry's own attributes, not the object's
                continue
            b = bytes.fromhex(v)
            if k == "layout" and getattr(a, "relayout_pool", None) is not None:
                b = relayout(b, a.relayout_pool)
            io_.set_xattr(name, k, b)
        om = json.load(open(os.path.join(p, "omap.json")))
        if om["kv"]:
            with rados.WriteOpCtx() as op:
                io_.set_omap(op, tuple(om["kv"].keys()), tuple(bytes.fromhex(v) for v in om["kv"].values()))
                io_.operate_write_op(op, name)
        res.append({"omap_header_bytes": len(om["header"]) // 2,"pool": o["pool"], "nspace": o["nspace"], "name": name, "size": len(data),
                    "src": o["chosen"]["src"], "osd": o["chosen"]["osd"]})
    for i in ios.values():
        i.close()
    c.shutdown()
    json.dump({"written": res, "seconds": time.time() - t0, "map": dest},
              open(os.path.join(a.dir, "write.json"), "w"), indent=1)
    print("wrote %d objects in %.1f s" % (len(res), time.time() - t0))


def _enc_str(b):
    n = int.from_bytes(b[:4], "little")
    return b[4:4 + n].decode()


def cmd_rbd(a):
    """A deleted RBD image (A1, A2): the image id from the vaulted rbd_id.<name>, its size, order
    and object prefix from the vaulted rbd_header.<id> omap; a new image of that size and object
    size in the restore pool; every selected data object written under the new image's prefix.
    Snapshots are not restored (A2 purges them first; the head is what was deleted)."""
    import rados
    sel = [o for o in json.load(open(os.path.join(a.dir, "select.json")))["objects"]
           if o["pool"] == a.pool_id and o["nspace"] == a.nspace and o["snap"] == "head"]
    by = {o["name"]: o for o in sel}
    rid = by.get("rbd_id." + a.image)
    if not rid:
        sys.exit("no retained rbd_id.%s" % a.image)
    img_id = _enc_str(open(os.path.join(rid["chosen"]["path"], "data"), "rb").read())
    hdr = by.get("rbd_header." + img_id)
    if not hdr:
        sys.exit("no retained rbd_header.%s" % img_id)
    kv = {k: bytes.fromhex(v) for k, v in json.load(open(os.path.join(hdr["chosen"]["path"], "omap.json")))["kv"].items()}
    size = int.from_bytes(kv["size"][:8], "little")
    order = kv["order"][0]
    prefix = _enc_str(kv["object_prefix"])
    t0 = time.time()
    sh(["rbd", "create", "--pool", a.dest_pool, "--namespace", a.nspace, "--size", "%dB" % size,
        "--object-size", str(1 << order), a.dest_image] if a.nspace else
       ["rbd", "create", "--pool", a.dest_pool, "--size", "%dB" % size, "--object-size", str(1 << order), a.dest_image])
    info = json.loads(sh(["rbd", "info", "--format", "json", "%s/%s%s" % (
        a.dest_pool, a.nspace + "/" if a.nspace else "", a.dest_image)]).stdout)
    newp = info["block_name_prefix"]
    data = sorted(n for n in by if n.startswith(prefix + "."))
    c = rados.Rados(conffile=CONF)
    c.connect()
    io_ = c.open_ioctx(a.dest_pool)
    io_.set_namespace(a.nspace)
    res = []
    for n in data:
        o = by[n]
        b = open(os.path.join(o["chosen"]["path"], "data"), "rb").read()
        nn = newp + n[len(prefix):]
        io_.write_full(nn, b)
        res.append({"from": n, "to": nn, "size": len(b), "src": o["chosen"]["src"], "osd": o["chosen"]["osd"],
                    "version": o["chosen"]["version"]})
    io_.close()
    c.shutdown()
    out = {"image": a.image, "image_id": img_id, "size": size, "order": order, "object_prefix": prefix,
           "dest": "%s/%s" % (a.dest_pool, a.dest_image), "dest_prefix": newp, "objects": len(res),
           "max_objects": -(-size // (1 << order)), "seconds": time.time() - t0, "written": res}
    json.dump(out, open(os.path.join(a.dir, "rbd-%s.json" % a.image), "w"), indent=1)
    print("image %s (id %s, %d B, order %d): %d of at most %d objects -> %s in %.1f s" % (
        a.image, img_id, size, order, len(res), out["max_objects"], out["dest"], out["seconds"]))


def cmd_rgw(a):
    """Deleted RGW objects (A1): every selected rados object of the bucket (head "<marker>_<key>",
    tails "<marker>__shadow_..." and "<marker>__multipart_...") written back into the data pool
    under its own name, then "radosgw-admin object reindex" for the heads' keys: the bucket
    index entries are omap, which RV does not retain, and the index is rebuilt from the heads."""
    import rados
    st = json.loads(sh(["radosgw-admin", "bucket", "stats", "--bucket", a.bucket]).stdout)
    marker = st["marker"]
    sel = [o for o in json.load(open(os.path.join(a.dir, "select.json")))["objects"]
           if o["pool"] == a.pool_id and o["snap"] == "head" and o["name"].startswith(marker + "_")]
    c = rados.Rados(conffile=CONF)
    c.connect()
    io_ = c.open_ioctx(a.data_pool)
    t0, res, keys = time.time(), [], []
    for o in sel:
        io_.set_namespace(o["nspace"])
        io_.set_locator_key(o["key"])
        p = o["chosen"]["path"]
        b = open(os.path.join(p, "data"), "rb").read()
        io_.write_full(o["name"], b)
        for k, v in json.load(open(os.path.join(p, "xattrs.json"))).items():
            if not k.startswith("rv."):
                io_.set_xattr(o["name"], k, bytes.fromhex(v))
        rest = o["name"][len(marker) + 1:]
        head = not rest.startswith("_")   # tails: "__shadow_", "__multipart_"; keys starting with "_" are not used by wl.py
        if head:
            keys.append(rest)
        res.append({"name": o["name"], "nspace": o["nspace"], "size": len(b), "head": head,
                    "src": o["chosen"]["src"], "osd": o["chosen"]["osd"]})
    io_.close()
    c.shutdown()
    t1 = time.time()
    kf = os.path.join(a.dir, "rgw-keys-%s.txt" % a.bucket)
    open(kf, "w").write("".join(k + "\n" for k in keys))
    r = sh(["radosgw-admin", "object", "reindex", "--bucket", a.bucket, "--objects-file", kf], check=False)
    out = {"bucket": a.bucket, "marker": marker, "objects": len(res), "heads": len(keys),
           "write_seconds": t1 - t0, "reindex_rc": r.returncode, "reindex_out": (r.stdout + r.stderr)[-2000:],
           "seconds": time.time() - t0, "written": res}
    json.dump(out, open(os.path.join(a.dir, "rgw-%s.json" % a.bucket), "w"), indent=1)
    print("bucket %s: %d rados objects (%d heads) written, reindex rc=%d, %.1f s" % (
        a.bucket, len(res), len(keys), r.returncode, out["seconds"]))
    if r.returncode:
        sys.exit("object reindex failed")


def cmd_cephfs(a):
    """Deleted CephFS files (A1, A2; V6): the selected objects of the data pool, with their
    xattrs (the "parent" backtrace on each file's first object, and the layout), written into a
    new data pool; a new filesystem on it; its metadata rebuilt with cephfs-data-scan (init,
    scan_extents, scan_inodes, scan_links, cleanup), Ceph's disaster-recovery path. Names come
    from the backtraces: directory entries are omap in the metadata pool, which RV does not
    retain. The original filesystem is not touched."""
    steps, t0 = [], time.time()

    def step(name, cmd, check=True):
        t = time.time()
        r = sh(cmd, check=False, timeout=14400)
        steps.append({"step": name, "cmd": " ".join(cmd), "rc": r.returncode, "seconds": time.time() - t,
                      "out": (r.stdout + r.stderr)[-1500:]})
        print("%-14s rc=%d %.1f s" % (name, r.returncode, time.time() - t), flush=True)
        if check and r.returncode:
            json.dump({"steps": steps}, open(os.path.join(a.dir, "cephfs-%s.json" % a.fs_name), "w"), indent=1)
            sys.exit("%s failed: %s" % (name, steps[-1]["out"][-400:]))
        return r

    for pool, pg in ((a.meta_pool, "16"), (a.data_pool, "32")):
        step("pool " + pool, [CEPH, "osd", "pool", "create", pool, pg])
    newid = [p["pool_id"] for p in cj("osd", "pool", "ls", "detail") if p["pool_name"] == a.data_pool][0]
    cmd_write(argparse.Namespace(dir=a.dir, map="%s=%s" % (a.pool_id, a.data_pool), names_file=None,
                                 relayout_pool=newid))
    os.replace(os.path.join(a.dir, "write.json"), os.path.join(a.dir, "write-cephfs-%s.json" % a.fs_name))
    t_written = time.time()
    fs = a.fs_name
    step("fs new", [CEPH, "fs", "new", fs, a.meta_pool, a.data_pool, "--force", "--recover"])
    step("fs fail", [CEPH, "fs", "fail", fs])
    for t in ("session", "snap", "inode"):
        step("table " + t, ["cephfs-table-tool", "%s:all" % fs, "reset", t])
    step("journal reset", ["cephfs-journal-tool", "--rank=%s:0" % fs, "journal", "reset", "--force", "--yes-i-really-really-mean-it"], check=False)
    step("init", ["cephfs-data-scan", "init", "--force-init", "--filesystem", fs])
    step("scan_extents", ["cephfs-data-scan", "scan_extents", "--filesystem", fs])
    step("scan_inodes", ["cephfs-data-scan", "scan_inodes", "--filesystem", fs])
    step("scan_links", ["cephfs-data-scan", "scan_links", "--filesystem", fs])
    step("cleanup", ["cephfs-data-scan", "cleanup", "--filesystem", fs], check=False)
    step("joinable", [CEPH, "fs", "set", fs, "joinable", "true"])
    for _ in range(100):
        st = json.loads(sh([CEPH, "fs", "status", fs, "-f", "json"]).stdout)
        if any(m.get("state") == "active" for m in st.get("mdsmap", [])):
            break
        time.sleep(3)
    else:
        step("mds active?", [CEPH, "fs", "status", fs], check=False)
    out = {"fs": fs, "data_pool": a.data_pool, "meta_pool": a.meta_pool, "write_seconds": t_written - t0,
           "seconds": time.time() - t0, "steps": steps}
    json.dump(out, open(os.path.join(a.dir, "cephfs-%s.json" % fs), "w"), indent=1)
    print("filesystem %s rebuilt in %.1f s" % (fs, out["seconds"]))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="cmd", required=True)
    p = sp.add_parser("export")
    p.add_argument("--pool-ids", required=True)
    p.add_argument("--dir", required=True)
    p.add_argument("--osds", default="all")
    p.add_argument("--no-fsck", action="store_true")
    p.add_argument("--ow-jobs", help="also dump epoch-start states (overwrites, A6/A7); see ow_plan")
    p = sp.add_parser("ow-write")
    p.add_argument("--dir", required=True)
    p.add_argument("--pool", required=True)
    p.add_argument("--image")
    p.add_argument("--dest-pool", required=True)
    p.add_argument("--dest-image")
    p = sp.add_parser("select")
    p.add_argument("--dir", required=True)
    p.add_argument("--before", type=float, required=True)
    p.add_argument("--pool-ids")
    p = sp.add_parser("write")
    p.add_argument("--dir", required=True)
    p.add_argument("--map", required=True)
    p.add_argument("--names-file")
    p = sp.add_parser("rbd")
    p.add_argument("--dir", required=True)
    p.add_argument("--pool-id", required=True)
    p.add_argument("--nspace", default="")
    p.add_argument("--image", required=True)
    p.add_argument("--dest-pool", required=True)
    p.add_argument("--dest-image", required=True)
    p = sp.add_parser("rgw")
    p.add_argument("--dir", required=True)
    p.add_argument("--pool-id", required=True)
    p.add_argument("--data-pool", required=True)
    p.add_argument("--bucket", required=True)
    p = sp.add_parser("cephfs")
    p.add_argument("--dir", required=True)
    p.add_argument("--pool-id", required=True)
    p.add_argument("--fs-name", required=True)
    p.add_argument("--data-pool", required=True)
    p.add_argument("--meta-pool", required=True)
    a = ap.parse_args()
    os.makedirs(a.dir, exist_ok=True)
    globals()["cmd_" + a.cmd.replace("-", "_")](a)


if __name__ == "__main__":
    main()
