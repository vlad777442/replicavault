#!/usr/bin/env python3
"""ReplicaVault's restore path for an RBD image (P0; plan.md §4.1): every data object of the
image back to its state at the start of its holder's epoch at the incident, read offline
from the vault, written into a new image.

Run on node0 as root (sudo -E, rv-env), after the incident:
  rv-rbd-restore.py --pool P --image I --at WALL --epochs EPOCHS.jsonl --dir D
                    [--to-primary NAME] [--to-retainer NAME] [--no-fsck]

- Holders: for each object's PG, the acting primary (rank 0) and the retainer (rank 1, the
  rc rule for size >= 2). The image restored from the primaries' copies is the result; the
  retainers' copies are restored into a second image and reported (plan.md §4.1).
- Epoch start per holder: from the rv-epochs.py samples (EPOCHS.jsonl, one per ~10 s): the
  last sample of the OSD before WALL gives vt at WALL = vt_sample + (WALL - wall_sample)
  (the clock runs at wall rate while the OSD is up); the epoch start is vt rounded down to
  a multiple of epoch_seconds. Its wall time is recorded too.
- Per OSD, one at a time (noout; the cluster stays available with size 3): stop the OSD,
  BlueStore fsck (--deep true) unless --no-fsck, owrestore.py --dump with one expect line
  per object it holds (the state at its own epoch start), restart, wait for active+clean,
  copy the dumped objects to D/dump/<osd>/.
- Objects restored as absent stay zeros in the new image (as an unallocated object reads).
Writes D/restore.json: per OSD timings, epoch starts, fsck, and per object the holder and
sha256 of the restored bytes as librbd would read them (padded to the object size; all-zero
objects omitted, as in wl.py's image_objects).
"""
import argparse
import hashlib
import io
import json
import os
import subprocess
import sys
import tarfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(REPO, "scripts"))
import pgmap  # noqa: E402

CEPH = "/usr/local/bin/ceph"
RBD = "/usr/local/bin/rbd"
CONF = "/etc/ceph/ceph.conf"
FILES = [os.path.join(REPO, "scripts", f) for f in ("owrestore.py", "vault-scan.py", "rvdigest.py")]
REMOTE = "/usr/local/lib/rv-scan"
WALL_SLACK = 2.0


def sh(cmd, check=True, timeout=7200, text=True):
    if cmd[0] in ("ssh", "scp") and os.geteuid() == 0 and os.environ.get("SUDO_USER"):
        cmd = ["sudo", "-u", os.environ["SUDO_USER"]] + cmd
    r = subprocess.run(cmd, capture_output=True, text=text, timeout=timeout)
    if check and r.returncode:
        raise RuntimeError("%s: rc=%d %s" % (" ".join(cmd)[:200], r.returncode, str(r.stderr)[-400:]))
    return r


def cj(*a):
    return json.loads(sh([CEPH] + list(a) + ["-f", "json"]).stdout)


def on(h, script, **kw):
    return sh(["ssh", "-n", "root@" + h, ". /usr/local/lib/rv-env; " + script], **kw)


def wait_clean(timeout=1800):
    end = time.time() + timeout
    while time.time() < end:
        st = cj("pg", "stat")
        states = st.get("pg_summary", st).get("num_pg_by_state", [])
        n = sum(s["num"] for s in states)
        clean = sum(s["num"] for s in states if s["name"] == "active+clean")
        if n and clean == n:
            return True
        time.sleep(3)
    return False


def epoch_starts(path, at, osds):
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
            out[o] = {"error": "no clock sample before the incident"}
            continue
        es = d["epoch_seconds"]
        vt = d["vt"] + (at - d["wall"])
        if d.get("epoch_wall"):
            # rv_epoch_clock = wall: the epoch began at the wall boundary (BlueStore back-dates
            # its start to it in vault time). The vault time of that instant is estimated from
            # the sample (error: the tell round trip, ~0.2 s), and moved WALL_SLACK earlier:
            # a start a little early still selects the epoch's records (the previous epoch's
            # began 600 s before); one a little late would miss them. The OSD's own record
            # starts are reported afterwards (record_start_*) as the measured boundary.
            bw = (at // es) * es
            t0 = vt - (at - bw) - WALL_SLACK
            out[o] = {"vt_at": vt, "start": t0, "epoch": int(bw // es), "epoch_seconds": es,
                      "epoch_wall": True, "start_wall": bw, "wall_slack": WALL_SLACK,
                      "vt_minus_wall": d["vt"] - d["wall"], "sample_age": at - d["wall"]}
            continue
        t0 = (vt // es) * es
        out[o] = {"vt_at": vt, "start": t0, "epoch": int(t0 // es), "epoch_seconds": es,
                  "start_wall": at - (vt - t0), "sample_age": at - d["wall"]}
    return out


def record_starts(lines, rec):
    """Wall-numbered epochs: the starts (vault time) of this OSD's records of the incident's
    epoch, as owrestore lists them, and their wall time through the clock sample."""
    if not rec.get("epoch_wall"):
        return
    st = sorted({x["start"] for x in lines if x.get("kind") == "record" and x.get("epoch") == rec["epoch"]})
    rec["record_starts_vt"] = st
    if st:
        rec["record_start_wall"] = [s - rec["vt_minus_wall"] for s in st]
        rec["record_start_minus_boundary_s"] = [s - rec["vt_minus_wall"] - rec["start_wall"] for s in st]


def zpad_sha(data, osz):
    if len(data) < osz:
        data = data + b"\0" * (osz - len(data))
    if data.count(0) == len(data):
        return None
    return hashlib.sha256(data).hexdigest()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--pool", required=True)
    ap.add_argument("--image", required=True)
    ap.add_argument("--at", type=float, required=True, help="incident start, wall time")
    ap.add_argument("--epochs", required=True)
    ap.add_argument("--dir", required=True)
    ap.add_argument("--to-primary")
    ap.add_argument("--to-retainer")
    ap.add_argument("--no-fsck", action="store_true")
    a = ap.parse_args()
    import rados
    import rbd
    t_begin = time.time()
    os.makedirs(os.path.join(a.dir, "dump"), exist_ok=True)
    info = json.loads(sh([RBD, "info", "--format", "json", "%s/%s" % (a.pool, a.image)]).stdout)
    prefix, osz, size = info["block_name_prefix"], 1 << info["order"], info["size"]
    pinfo = [p for p in cj("osd", "pool", "ls", "detail") if p["pool_name"] == a.pool][0]
    pid, pg_num = pinfo["pool_id"], pinfo["pg_num"]
    acting = {p["pgid"]: p["acting"] for p in cj("pg", "ls-by-pool", a.pool)["pg_stats"]}
    nobj = (size + osz - 1) // osz
    objs = []
    for o in range(nobj):
        name = "%s.%016x" % (prefix, o)
        pg = pgmap.pg_of(pid, pg_num, name)
        ac = acting[pg]
        objs.append({"objno": o, "name": name, "pg": pg, "primary": ac[0],
                     "retainer": ac[1] if len(ac) > 1 else None})
    osds = sorted({x["primary"] for x in objs} | {x["retainer"] for x in objs if x["retainer"] is not None})
    starts = epoch_starts(a.epochs, a.at, osds)
    bad = [o for o in osds if "error" in starts[o]]
    if bad:
        sys.exit("no epoch start for osd %s" % bad)
    per_osd = {}
    for osd in osds:
        h = cj("osd", "find", str(osd))["host"]
        rec = {"host": h, **starts[osd]}
        lines = [{"name": x["name"], "pg": x["pg"], "start": starts[osd]["start"], "exists": True}
                 for x in objs if osd in (x["primary"], x["retainer"])]
        rec["objects"] = len(lines)
        sh(["scp", "-q"] + FILES + ["root@%s:/tmp/" % h])
        on(h, "install -d %s && install -m 0644 %s %s/" % (
            REMOTE, " ".join("/tmp/" + os.path.basename(f) for f in FILES), REMOTE))
        exp = "/var/tmp/p0exp-%d.jsonl" % osd
        dump = "/var/tmp/p0dump-%d" % osd
        on(h, "rm -rf %s; cat > %s <<'EOF'\n%s\nEOF" % (dump, exp, "\n".join(json.dumps(l) for l in lines)))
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
            r = on(h, "python3 %s/owrestore.py $(command -v ceph-objectstore-tool) %s %d /var/tmp/rv-rest-%d "
                      "--pool %d --expect %s --dump %s" % (REMOTE, path, osd, osd, pid, exp, dump),
                   check=False)
            rec["restore_rc"] = r.returncode
            rec["restore_err"] = r.stderr[-500:]
            rec["restored"] = time.time()
            with open(os.path.join(a.dir, "owrestore-osd%d.jsonl" % osd), "w") as f:
                f.write(r.stdout)
            record_starts([json.loads(l) for l in r.stdout.splitlines() if l.startswith("{")], rec)
        finally:
            on(h, "systemctl start rv-ceph@osd.%d" % osd, check=False, timeout=600)
            rec["started"] = time.time()
            for _ in range(100):
                if any(o["osd"] == osd and o["up"] for o in cj("osd", "dump")["osds"]):
                    break
                time.sleep(3)
            sh([CEPH, "osd", "unset", "noout"], check=False)
        rec["clean"] = wait_clean()
        rec["clean_at"] = time.time()
        tb = on(h, "cd %s 2>/dev/null && tar cf - . || tar cf - -T /dev/null" % dump, text=False).stdout
        d = os.path.join(a.dir, "dump", str(osd))
        os.makedirs(d, exist_ok=True)
        with tarfile.open(fileobj=io.BytesIO(tb)) as t:
            t.extractall(d, filter="data")
        on(h, "rm -rf %s %s" % (dump, exp), check=False)
        rec["fetched"] = time.time()
        rec["down_s"] = rec["started"] - rec["stop_begin"]
        per_osd[osd] = rec
        print("osd.%d on %s: %d objects, fsck rc=%s, restore rc=%s, down %.0f s, %s" % (
            osd, h, len(lines), rec.get("fsck_rc"), rec["restore_rc"], rec["down_s"],
            "clean" if rec["clean"] else "NOT clean"), flush=True)
    acting_end = {p["pgid"]: p["acting"] for p in cj("pg", "ls-by-pool", a.pool)["pg_stats"]}
    moved = sorted(pg for pg in acting if acting_end.get(pg) != acting[pg])
    # per-object results, and the images
    c = rados.Rados(conffile=CONF)
    c.connect()
    ioctx = c.open_ioctx(a.pool)
    out_objs = {}
    images = {}
    for role, dest in (("primary", a.to_primary), ("retainer", a.to_retainer)):
        t0 = time.time()
        img = None
        if dest:
            rbd.RBD().create(ioctx, dest, size, old_format=False, features=rbd.RBD_FEATURE_LAYERING)
            img = rbd.Image(ioctx, dest)
        written = 0
        for x in objs:
            holder = x[role]
            r = out_objs.setdefault("%016x" % x["objno"], {"pg": x["pg"]})
            r[role] = holder
            if holder is None:
                continue
            p = os.path.join(a.dir, "dump", str(holder), x["name"] + ".head")
            if not os.path.exists(p):
                r[role + "_sha256"] = None
                continue
            data = open(p, "rb").read()
            r[role + "_sha256"] = zpad_sha(data[:osz], osz)
            if img is not None and r[role + "_sha256"]:
                img.write(data[:osz], x["objno"] * osz)
                written += 1
        if img is not None:
            img.flush()
            img.close()
            images[role] = {"image": dest, "objects_written": written, "assemble_s": time.time() - t0,
                            "ready": time.time()}
    ioctx.close()
    c.shutdown()
    res = {"pool": a.pool, "image": a.image, "at": a.at, "object_size": osz, "objects": nobj,
           "begin": t_begin, "end": time.time(), "osds": per_osd, "images": images,
           "fsck_all_clean": None if a.no_fsck else all(r.get("fsck_rc") == 0 for r in per_osd.values()),
           "restore_all_ok": all(r["restore_rc"] == 0 for r in per_osd.values()),
           "acting_changed": {pg: [acting[pg], acting_end.get(pg)] for pg in moved},
           "per_object": out_objs}
    with open(os.path.join(a.dir, "restore.json"), "w") as f:
        json.dump(res, f, indent=1, sort_keys=True)
    print(json.dumps({k: res[k] for k in ("fsck_all_clean", "restore_all_ok")} |
                     {"images": images, "seconds": res["end"] - t_begin}))
    return 0 if res["restore_all_ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
