#!/usr/bin/env python3
"""E3, config A: sequential read of an RBD image before and after random overwrites
(notes/eval/e3-protocol.md). One replicate = a new cluster with one fixed
PG placement (<out>/../../layout.json), one 100 GiB image, and the points
  p0       after the sequential fill
  p1, p3   after 1 and 3 epochs (10 min each) of 4 KiB random overwrites at a fixed rate, the
           same on every system, so every system's image takes the same number of overwrites
  prel     rv only: after every record was released (checked on disk at the end)
Each point: OSD caches dropped, then bench.py rbd-seqread-1m and rbd-seqread-64k.

  sudo -E env PATH PYTHONPATH LD_LIBRARY_PATH python3 e3.py --system vanilla|rv-full --run K
       --rate IOPS --out DIR [--smoke]
"""
import argparse
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import e2  # noqa: E402
from e2 import e1, RUN, CEPH, DEPLOY, ev, sh, cj, on, bench  # noqa: E402

EPOCH_S, WINDOW_S, RELEASE_S = 600, 3600, 900


def install_policy(name):
    hosts = e1.state_get("osd_hosts").split()
    for h in hosts:
        sh(["scp", "-q", os.path.join(DEPLOY, name), "root@%s:/etc/ceph/replicavault-policy.conf" % h])
        on(h, "chown root:root /etc/ceph/replicavault-policy.conf; chmod 0644 /etc/ceph/replicavault-policy.conf")
    time.sleep(0 if RUN.get("smoke") else 40)   # every OSD rereads the file every 30 s


def overwrite(a, seconds, seed):
    r = sh(["fio", "--name=ow", "--ioengine=rbd", "--clientname=admin", "--pool=bench-rbd", "--rbdname=bench",
            "--rw=randwrite", "--bs=4k", "--iodepth=32", "--direct=1", "--time_based", "--runtime=%d" % seconds,
            "--rate_iops=%d" % a.rate, "--randrepeat=1", "--randseed=%d" % seed, "--output-format=json"],
           timeout=seconds + 900, quiet=True).stdout
    w = json.loads(r[r.index("{"):])["jobs"][0]["write"]
    out = {"seconds": seconds, "ops": w["total_ios"], "iops": w["iops"], "rate": a.rate,
           "reached": w["total_ios"] >= 0.98 * a.rate * seconds, "end": time.time()}
    ev("overwritten", **out)
    return out


def point(a, name):
    for o in cj("osd", "ls"):
        sh([CEPH, "tell", "osd.%s" % o, "cache", "drop"], quiet=True)
    extra = ["--warmup", 1, "--runtime", 5, "--settle-max", 20] if a.smoke else []
    res = {}
    for w in ("rbd-seqread-1m", "rbd-seqread-64k"):
        d = os.path.join(a.out, name)
        bench("run", "--workload", w, "--system", a.system, "--run", a.run, "--out", d, *extra)
        j = json.load(open(os.path.join(d, "%s-%s-run%d.json" % (a.system, w, a.run))))
        res[w] = j["result"]["bytes_per_s"] / 1e6
    frag = {}
    for h in e1.state_get("osd_hosts").split():
        frag[h] = on(h, "for d in /var/lib/ceph/osd/ceph-*; do i=${d##*-}; echo $i $(ceph daemon osd.$i "
                        "bluestore allocator score block 2>&1 | tr -d '\\n '); done", check=False).stdout
    RUN.setdefault("points", {})[name] = {"mb_s": res, "allocator_score": frag, "df": cj("df"), "t": time.time()}
    ev("point", name=name, **{k: round(v, 1) for k, v in res.items()})


def vault_left(osds, pid):
    """On disk, not from the log: the entries each stopped OSD still holds for the image's pool."""
    files = [os.path.join(e1.REPO, "scripts", f) for f in ("vault-scan.py", "rvdigest.py")]
    for h in sorted(set(osds.values())):
        on(h, "install -d /var/tmp/e3scan")
        sh(["scp", "-q"] + files + ["root@%s:/var/tmp/e3scan/" % h])
    out = {}
    for o, h in osds.items():
        r = on(h, "m=/var/tmp/rv-scan-%s; set -o pipefail; python3 /var/tmp/e3scan/vault-scan.py "
                  "$(command -v ceph-objectstore-tool) /var/lib/ceph/osd/ceph-%s %s $m --list-only --pools %d" % (o, o, o, pid),
               check=False, timeout=3600)
        out[o] = {"rc": r.returncode, "entries": sum(1 for ln in r.stdout.split("\n") if ln.startswith("{")),
                  "sample": r.stdout[:400], "err": r.stderr[-300:]}
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--system", required=True, choices=sorted(e2.SYSTEMS))
    ap.add_argument("--run", type=int, required=True)
    ap.add_argument("--rate", type=int, required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--smoke", action="store_true")
    a = ap.parse_args()
    a.out = os.path.abspath(a.out)
    if os.path.exists(os.path.join(a.out, "run.json")):
        raise SystemExit("%s exists" % a.out)
    os.makedirs(a.out, exist_ok=True)
    rv = a.system.startswith("rv")
    RUN.update({"dir": a.out, "experiment": "E3", "system": a.system, "run": a.run, "rate": a.rate, "smoke": a.smoke,
                "started": time.time(),
                "repo_commit": sh(["git", "-C", e1.REPO, "rev-parse", "HEAD"], check=False, user=True).stdout.strip()})
    e2.deploy(a.system, interfaces=False, fresh=True,
              layout=os.path.join(os.path.dirname(os.path.dirname(a.out)), "layout.json"))
    install_policy("policy-e3.conf")
    bench("prep", "--workload", "rbd-seqread-1m", "--image-size", "2G" if a.smoke else "100G")
    ev("image_filled")
    e2.record()
    ep = 20 if a.smoke else EPOCH_S
    point(a, "p0")
    t_first = time.time()
    RUN["overwrites"] = [overwrite(a, ep, 100 * a.run + 1)]
    point(a, "p1")
    RUN["overwrites"].append(overwrite(a, 2 * ep, 100 * a.run + 2))
    t_last = time.time()
    point(a, "p3")
    RUN["retained_through_p3"] = time.time() - t_first < WINDOW_S
    ev("retained_through_p3", ok=RUN["retained_through_p3"])
    if rv and not a.smoke:
        e1.sleep_until(t_last + WINDOW_S + RELEASE_S)
        point(a, "prel")
    pid = [p["pool_id"] for p in cj("osd", "pool", "ls", "detail") if p["pool_name"] == "bench-rbd"][0]
    RUN["final_fsck"] = e2.fsck_all(scan=(lambda osds: vault_left(osds, pid)) if rv else None)
    if rv:
        ev("vault_left", entries={o: x["entries"] for o, x in RUN["final_fsck"]["scan"].items()})
    ev("final_fsck", all_clean=RUN["final_fsck"]["all_clean"])
    install_policy("policy-default.conf")
    RUN["ended"] = time.time()
    e1.save()
    print("E3 DONE %s r%d" % (a.system, a.run), flush=True)


if __name__ == "__main__":
    main()
