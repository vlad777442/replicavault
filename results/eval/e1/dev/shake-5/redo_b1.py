import json, os, sys
sys.argv = ["e1"]
import importlib.util as u
sp = u.spec_from_file_location("e1", "/users/vlad777/research/replicavault/scripts/eval/e1.py")
m = u.module_from_spec(sp); sp.loader.exec_module(m)
d = os.path.abspath("results/eval/e1/dev/shake-5")
m.RUN.update(json.load(open(os.path.join(d, "run.json")))); m.RUN["dir"] = d
assert m.sh([m.CEPH, "fsid"], quiet=True).stdout.strip() == m.RUN["fsid"] == m.state_get("fsid")
keep = os.path.join(d, "b1-attempt2"); os.makedirs(keep)
for f in os.listdir(d):
    if f.startswith(("check-b1-", "read-b1-", "names-b1-")):
        os.rename(os.path.join(d, f), os.path.join(keep, f))
m.sh([m.CEPH, "config", "set", "mon", "mon_allow_pool_delete", "true"])
for t in ("r", "s", "d", "o"):
    rp = m.nm("b1", t) + "-b1r"
    m.sh([m.CEPH, "osd", "pool", "rm", rp, rp, "--yes-i-really-really-mean-it"], check=False)
m.sh([m.CEPH, "config", "rm", "mon", "mon_allow_pool_delete"])
for i in ("a1", "a2", "a6f", "a6p"):
    m.sh([m.RBD, "rm", "%s/%s-b1r" % (m.nm("b1", "b"), i)], check=False)
m.RUN.setdefault("restore_attempts", []).append({"moved_to": keep, "b1": m.RUN["restore"]["b1"],
    "why": "names file for the pool-snapshot restore was a JSON list; b1-snapshots.py reads one name per line"})
m.RUN["restore"]["b1"] = m.restore_b1()
m.save(); m.judge(d)
print("done")
