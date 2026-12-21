#!/usr/bin/env python3
"""S6's RGW check (MODEL.md §11; draft: rgw-overwrite-check.md).

  rgw_check.py write DIR            PUT one 64 MiB key; in the next epoch PUT it three more times; run GC (no 2 h wait)
  rgw_check.py judge DIR            the disk scan against the prediction (no cluster needed)

Prediction, per copy (primary and retainer):
- the head: one record with data, the 4 MiB of version 1's head. Version 1 must be older than the epoch of the
  other PUTs: otherwise its head was created in that epoch, and nothing of it is retained. Each PUT removes and
  recreates the head in one op (rgw_rados.cc:6494-6496, :3194), so it is a new onode with its own empty record:
  3 records without data in that epoch as well;
- the tails: 3 x 15 = 45 vault entries of 4 MiB, those of versions 1 to 3; none for version 4's live tails."""
import hashlib, json, os, re, subprocess, sys, time

MB, SIZE, PUTS, HEAD = 1 << 20, 64 << 20, 4, 4 << 20
S3 = "/etc/ceph/rv-s3.json"
DATA = "default.rgw.buckets.data"


def admin(*a):
    r = subprocess.run(["radosgw-admin"] + list(a), capture_output=True, text=True)
    if r.returncode:
        raise RuntimeError("radosgw-admin %s: %s" % (" ".join(a), r.stderr[-300:]))
    return r.stdout


def rados_names(prefix):
    r = subprocess.run(["rados", "-p", DATA, "ls"], capture_output=True, text=True, check=True).stdout.splitlines()
    return sorted(x for x in r if x.startswith(prefix))


def write(d, epoch=600):
    import boto3
    from botocore.config import Config
    cr = json.load(open(S3))
    u = cr["users"]["wl"]
    s3 = boto3.client("s3", endpoint_url=cr["endpoint"], aws_access_key_id=u["access_key"], region_name="default",
                      aws_secret_access_key=u["secret_key"], config=Config(s3={"addressing_style": "path"}, retries={"max_attempts": 0}))
    b, k = "s6-" + time.strftime("%m%d%H%M%S"), "k"
    s3.create_bucket(Bucket=b)
    marker = json.loads(admin("bucket", "stats", "--bucket", b))["marker"]
    res = {"bucket": b, "marker": marker, "epoch_seconds": epoch, "versions": []}
    for v in range(PUTS):
        data = os.urandom(SIZE)
        if v == 1:                                          # version 1 must exist at the start of the others' epoch
            time.sleep(epoch - time.time() % epoch + 3)
        t = time.time()
        s3.put_object(Bucket=b, Key=k, Body=data)           # below boto3's transfer manager: a single part
        t2, names = time.time(), rados_names(marker + "_")
        old = {n for x in res["versions"] for n in x["tails"]}
        res["versions"].append({"began": t, "acked": t2, "head_sha256": hashlib.sha256(data[:HEAD]).hexdigest(),
                                "tails": [n for n in names if n not in old and n != marker + "_" + k]})
    res["head"] = marker + "_" + k
    res["gc_list_before"] = sum(len(x["objs"]) for x in json.loads(admin("gc", "list", "--include-all")) if any(
        o["oid"].startswith(marker) for o in x["objs"]))
    res["gc_began"] = time.time()
    for _ in range(10):                                     # `gc process` may leave a shard that RGW itself has locked
        admin("gc", "process", "--include-all")
        left = rados_names(marker + "_")
        if len(left) == 1 + len(res["versions"][-1]["tails"]):
            break
        time.sleep(15)
    res["gc_ended"], res["objects_left"] = time.time(), left
    j = json.loads(subprocess.run(["ceph", "osd", "map", DATA, res["head"], "-f", "json"], capture_output=True, text=True, check=True).stdout)
    res["pool_id"] = j["pool_id"]
    json.dump(res, open(d + "/rgw.json", "w"), indent=1)
    print("rgw: %d tails per version, %d objects left after GC" % (len(res["versions"][0]["tails"]), len(left)))


def judge(d):
    w = json.load(open(d + "/rgw.json"))
    tails = {n: v for v, x in enumerate(w["versions"]) for n in x["tails"]}
    ep = {int(t // w["epoch_seconds"]) for x in w["versions"][1:] for t in (x["began"], x["acked"])}
    first = int(w["versions"][0]["acked"] // w["epoch_seconds"])
    out = {"overwrites_in_one_later_epoch": len(ep) == 1 and first < min(ep), "tails_per_version": [len(x["tails"]) for x in w["versions"]], "osds": {}}
    recs, ents = [], []
    for f in sorted(os.listdir(d)):
        m = re.match(r"scan-rgw(-vault)?-osd(\d+)\.jsonl$", f)
        for r in map(json.loads, open(os.path.join(d, f))) if m else ():
            if not m[1] and r.get("kind") == "record" and r["name"].startswith(w["marker"] + "_"):
                recs.append(r)
            elif m[1] and r.get("vname", "").startswith("rv1_") and r["rv"].get("rv.oid", "").startswith(w["marker"] + "_"):
                ents.append(dict(r, osd=int(m[2])))
    head = [r for r in recs if r["name"] == w["head"]]
    empty = [r for r in head if r["epoch"] in ep and not r["existed0"]]
    kept = [r for r in head if r["d_bytes"]]
    per = {}
    for x in ents:
        n = x["rv"]["rv.oid"]
        per.setdefault(tails.get(n, "head" if n == w["head"] else "unknown"), []).append((n, x["osd"], x["size"]))
    out.update(head_records=[{k: r[k] for k in ("osd", "epoch", "existed0", "size0", "d_bytes", "h_bytes")} for r in head],
               head_records_with_data=len(kept), head_records_without_data_in_that_epoch=len(empty),
               tail_records_with_data=sum(1 for r in recs if r["name"] != w["head"] and r["d_bytes"]),
               vault_entries_by_version={str(k): {"entries": len(v), "names": len({n for n, _, _ in v}), "bytes": sum(s for _, _, s in v)} for k, v in per.items()})
    out["ok_tails"] = all(len(per.get(v, [])) == 30 and sum(s for _, _, s in per[v]) == 2 * (SIZE - HEAD) for v in range(PUTS - 1)) \
        and not per.get(PUTS - 1) and not per.get("unknown")
    out["ok_head"] = len(kept) == 2 and len({r["osd"] for r in kept}) == 2 and \
        all(r["existed0"] and r["epoch"] in ep and r["d_bytes"] == HEAD for r in kept)
    out["ok"] = out["overwrites_in_one_later_epoch"] and out["ok_head"] and out["ok_tails"]
    json.dump(out, open(d + "/rgw-judge.json", "w"), indent=1)
    print(json.dumps(out, indent=1))
    return out


if __name__ == "__main__":
    {"write": write, "judge": judge}[sys.argv[1]](os.path.abspath(sys.argv[2]))
