#!/usr/bin/env python3
"""Local tests of S6's tools: python3 sim/s6/test_s6.py   (about 40 s; no cluster, no librbd)

The replayer runs against a fake librbd in front of a model OSD pair. Each copy applies a write at a random
instant between its issue and its completion, and keeps records from a byte map: code independent of
s6model.py's intervals. blksim (sim/tools) is checked on the same input if g++ is there."""
import collections, json, os, random, struct, subprocess, sys, tempfile, threading, time, types, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.dont_write_bytecode = True
OBJ, NS = 4 << 20, 10**9


class FakeImage:
    size_, data, log, delay = 0, None, None, (0.001, 0.03)

    def __init__(self, io, name, read_only=False): self.q = []
    def __enter__(self): return self
    def __exit__(self, *a): pass
    def size(self): return FakeImage.size_
    def stat(self): return {"block_name_prefix": "rbd_data.fake", "order": 22}
    def flush(self): pass
    def read(self, o, n): return bytes(FakeImage.data[o:o + n])

    def aio_write(self, b, off, cb):
        FakeImage.data[off:off + len(b)] = b                  # librbd keeps the submission order per object
        t0, d = time.time_ns(), random.uniform(*FakeImage.delay)
        if random.random() < .05:
            d = 0                                             # completes before aio_write returns

        def fin():
            t1 = time.time_ns()
            FakeImage.log.append((random.randint(t0, t1), random.randint(t0, t1), off, len(b)))
            cb(types.SimpleNamespace(get_return_value=lambda: 0))
        threading.Timer(d, fin).start() if d else fin()


class FakeRBD:
    def create(self, io, name, size, **k):
        FakeImage.size_, FakeImage.data, FakeImage.log = size, bytearray(size), []


sys.modules["rados"] = types.SimpleNamespace(Rados=None)
sys.modules["rbd"] = types.SimpleNamespace(RBD=FakeRBD, Image=FakeImage, RBD_FEATURE_LAYERING=1)
import compare, replay, rgw_check, s6model as m


def slice_(seconds, n, seed, unaligned=.2):
    """n writes over 40 chunks spread on a big volume; hot blocks, a few unaligned or crossing a chunk"""
    r = random.Random(seed)
    ops = []
    for t in sorted(r.randrange(seconds * 10**6) for _ in range(n)):
        c = r.randrange(40) * 3 + r.randrange(2)
        o = c * OBJ + min(int(r.expovariate(1 / 60)), 1020) * 4096
        k = r.choice([4096, 8192, 65536, 262144])
        if r.random() < unaligned:
            o, k = o + 512 * r.randrange(8), 512 * r.randrange(1, 30)
        if r.random() < .03:
            o = (c // 3 * 3 + 1) * OBJ - 8192
        ops.append((t, o, k))
    return ops


def byte_records(ops):
    """[(epoch, offset, length)] -> records, one byte at a time in effect"""
    seen = collections.defaultdict(lambda: bytearray(OBJ // 512))
    for e, o, n in ops:
        for s in range(o // 512, (o + n) // 512):
            seen[e, s * 512 // OBJ][s % 8192] = 1
    out = {}
    for k, b in seen.items():
        runs = sum(1 for i in range(8192) if b[i] and not (i and b[i - 1]))
        out[k] = {"d_bytes": 512 * sum(b), "d_runs": runs, "footprint": 4096 * sum(any(b[i:i + 8]) for i in range(0, 8192, 8))}
    return out


class T(unittest.TestCase):
    def test_model_against_byte_map(self):
        lay = m.Layout(slice_(40, 1500, 1))
        ops = [(t // (10 * 10**6), o, n) for t, o, n in lay.ops]
        self.assertEqual(m.simulate(ops), byte_records(ops))

    def test_layout_and_fill(self):
        raw = slice_(40, 1500, 2)
        lay = m.Layout(raw)
        self.assertEqual([(o % OBJ, n) for _, o, n in raw], [(o % OBJ, n) for _, o, n in lay.ops])
        want = {b for _, o, n in lay.ops for b in range(o // 4096, (o + n - 1) // 4096 + 1)}
        got = [b for o, n in lay.fill() for b in range(o // 4096, (o + n) // 4096)]
        self.assertEqual(len(got), len(set(got)))
        self.assertEqual(set(got), want)
        self.assertTrue(all(o // OBJ == (o + n - 1) // OBJ for o, n in lay.fill()))

    def test_blksim_agrees(self):
        with tempfile.TemporaryDirectory() as d:
            src = HERE + "/../tools/blksim.cc"
            if subprocess.run(["which", "g++"], capture_output=True).returncode:
                self.skipTest("no g++")
            subprocess.run(["g++", "-O2", "-std=c++17", "-pthread", "-o", d + "/blksim", src], check=True)
            lay = m.Layout(slice_(5400, 6000, 3))
            start = (1770000000 // 600 * 600 + 5) * NS
            with open(d + "/log.csv", "w") as f:
                f.write("#%s\nx\n" % json.dumps({"epoch_seconds": 600, "start_ns": start}))
                for i, (t, o, n) in enumerate(lay.ops):
                    f.write("%d,0,%d,0,%d,%d,0\n" % (i, start + t * 1000, o, n))
            os.mkdir(d + "/in"), os.mkdir(d + "/out")
            subprocess.run([sys.executable, HERE + "/s6model.py", "to-split", d + "/log.csv", d + "/in/v1.bin"], check=True)
            # shift the file by whole minutes until blksim's P = 10 buckets start at the epoch boundaries
            M, NP = 200, 8
            def run():
                subprocess.run([d + "/blksim", "-i", d + "/in", "-o", d + "/out", "-m", str(M), "-j", "1", "1"], check=True)
                b = open(d + "/out/v1.sim", "rb").read()
                h = struct.unpack_from("<%dI" % (4 + 2 * NP), b)
                per, ph = h[4:4 + NP], h[4 + NP:]
                off = 4 * (4 + 2 * NP)
                u = struct.unpack_from("<%dI" % (NP * M), b, off + 4 * NP * M)
                p, k = off + 4 * (2 * NP * M + M), per.index(10)
                for q in range(k):
                    p += 12 * ((M + per[q]) // per[q] + 1)
                nb = (M + 10) // 10 + 1
                return ph[k], sum(u[k * M:(k + 1) * M]), [x for x in struct.unpack_from("<%dI" % nb, b, p) if x]
            ph = run()[0]
            w = [x for x in struct.iter_unpack("<III", open(d + "/in/v1.bin", "rb").read())]
            with open(d + "/in/v1.bin", "wb") as f:
                for t, b, n in w:
                    f.write(struct.pack("<III", t + 60 * (-ph % 10), b, n))
            _, uniq, rec = run()
            ep = m.per_epoch(m.simulate([(t + 5 * 10**6, o, n) for t, o, n in lay.ops], lambda t: t // (600 * 10**6)))
            self.assertEqual(uniq * 4096, m.total(ep)["footprint"])
            self.assertEqual(rec, [x["records"] for x in ep.values()])

    def test_replay_scan_compare(self):
        E, margin, raw = 4, 1, slice_(18, 3000, 4)
        lay = m.Layout(raw)
        with tempfile.TemporaryDirectory() as d:
            pf = replay.prefill(None, "x", lay)
            FakeImage.log = []
            time.sleep(.1)
            r = replay.replay(None, "x", lay, d + "/replay.csv", E, margin)
            self.assertEqual(r["error_count"], 0)
            self.assertLess(r["behind_ms"]["p99"], 50)
            self.assertEqual(replay.verify(None, "x", lay)["objects_that_differ"], 0)
            h, log = m.read_log(d + "/replay.csv")
            self.assertEqual([x[0] for x in log], list(range(len(raw))))             # every write once
            self.assertEqual([(x[4], x[5]) for x in log], [(o, n) for _, o, n in lay.ops])
            self.assertTrue(all(x[1] == h["start_ns"] + o[0] * 1000 and x[1] <= x[2] <= x[3] for x, o in zip(log, raw)))
            self.assertEqual(h["start_ns"] % (E * NS), margin * NS)

            m.E, m.MARGIN = E, margin
            json.dump({"slice": 0}, open(d + "/x", "w"))
            m.load, keep = (lambda p: ({}, raw)), m.load
            json.dump(m.predict(None), open(d + "/pred.json", "w"))
            m.load = keep
            names = ["rbd_data.fake.%016x" % i for i in range(lay.size // OBJ)]
            place = {x: random.Random(x).sample(range(8), 3) for x in names}
            json.dump(place, open(d + "/placement.json", "w"))
            json.dump({"prefill": pf, "osds": list(range(8)), "placement_changed": 0}, open(d + "/state.json", "w"))

            def scan(hurt=None):
                rows = collections.defaultdict(list)
                for c in (0, 1):
                    for (e, x), v in byte_records([(a[c] // (E * NS), a[2], a[3]) for a in FakeImage.log]).items():
                        rows[place[names[x]][c]].append({"kind": "record", "osd": place[names[x]][c], "name": names[x], "epoch": e, "existed0": True,
                            "d_bytes": v["d_bytes"], "d_footprint": v["footprint"], "d_runs": v["d_runs"], "h_bytes": 0, "c_bytes": 0, "s_bytes": 0, "read_ok": True})
                if hurt:
                    hurt(rows)
                for o in range(8):
                    with open("%s/scan-rbd-osd%d.jsonl" % (d, o), "w") as f:
                        f.writelines(json.dumps(z) + "\n" for z in rows[o] + [{"kind": "meta"}])
                rc = compare.main(d, d + "/pred.json")
                return rc, json.load(open(d + "/compare.json"))
            rc, c = scan()
            self.assertEqual((rc, c["valid"], c["within_10_pct"]), (0, True, True))
            self.assertGreater(c["writes_at_a_boundary"], 0)
            for o in c["objects"].values():
                self.assertEqual(o["differ_otherwise"], 0)
                self.assertGreater(o["identical"], .9 * o["object_epochs"])
            # what must be noticed: lost records, a record on the third OSD, retained bytes that are off
            def lose(rows):
                for o in rows: rows[o] = rows[o][::2]
            rc, c = scan(lose)
            self.assertEqual((rc, c["within_10_pct"]), (1, False))
            def third(rows):
                z = rows[place[names[0]][0]][0]
                rows[place[z["name"]][2]].append(dict(z, osd=place[z["name"]][2]))
            rc, c = scan(third)
            self.assertEqual((rc, c["valid"], c["wrong_osd_count"]), (1, False, 1))
            def off(rows):
                for z in sum(rows.values(), []): z["d_footprint"] = int(z["d_footprint"] * 1.2)
            self.assertEqual(scan(off)[0], 1)

    def test_rgw_judge(self):
        t, HEAD = 1770000000 // 600 * 600 + 10, 4 << 20
        vs = [{"began": t - (600 if v == 0 else 0) + v, "acked": t - (600 if v == 0 else 0) + v + 1, "tails": ["M__shadow_.%d_%d" % (v, i) for i in range(1, 16)]} for v in range(4)]
        with tempfile.TemporaryDirectory() as d:
            json.dump({"marker": "M", "head": "M_k", "epoch_seconds": 600, "versions": vs, "pool_id": 9}, open(d + "/rgw.json", "w"))
            def files(n):
                for o in (0, 1):
                    rec = [{"kind": "record", "osd": o, "name": "M_k", "epoch": t // 600, "existed0": i == 0, "size0": HEAD * (i == 0), "d_bytes": HEAD * (i == 0), "h_bytes": 0} for i in range(4)]
                    ent = [{"vname": "rv1_x", "rv": {"rv.oid": x}, "size": HEAD} for v in vs[:3] for x in v["tails"]][:n]
                    open(d + "/scan-rgw-osd%d.jsonl" % o, "w").writelines(json.dumps(x) + "\n" for x in rec)
                    open(d + "/scan-rgw-vault-osd%d.jsonl" % o, "w").writelines(json.dumps(x) + "\n" for x in ent)
            files(45)
            self.assertTrue(rgw_check.judge(d)["ok"])
            files(44)
            self.assertFalse(rgw_check.judge(d)["ok"])


class FakeCluster:
    """answers run_s6.py's commands with the JSON shapes of the evaluation's cluster; keeps every command"""
    POL = "[global]\nversion = 1\nfreeze = false\n\n[default]\nwindows = 2h 2h 0\n"

    def __init__(self, d, raw):
        self.d, self.cmds, self.policy, self.down, self.fail_scan = d, [], {"node%d" % i: self.POL for i in range(1, 5)}, None, None
        self.lay, self.act, self.balancer = m.Layout(raw), {}, True
        self.t = 1770000000.0                                  # a clock that only sleep() moves

    def sh(self, cmd, check=True, timeout=0):
        c = " ".join(cmd)
        self.cmds.append(c)
        out = self.host(cmd[-2][5:], cmd[-1]) if cmd[0] == "ssh" else "" if cmd[0] == "scp" else \
            "Leap status     : Normal" if cmd[0] == "chronyc" else self.ceph(cmd[1:])
        rc = 0
        if out is None:
            out, rc = "", 1
            if check:
                raise RuntimeError(c)
        return types.SimpleNamespace(stdout=out, stderr="", returncode=rc)

    def host(self, h, s):
        s = s.split("; ", 1)[1]                                # after ". rv-env"
        if s.startswith("cat /etc"):
            return self.policy[h]
        if s.startswith("set -e; "):            # really run it, on a file of our own
            p = self.d + "/policy-" + h
            open(p, "w").write(self.policy[h])
            subprocess.run(["bash", "-c", s.replace("/etc/ceph/replicavault-policy.conf", p).replace("chown root:root", "true")], check=True)
            self.policy[h] = open(p).read()
        elif "systemctl stop" in s:
            assert self.down is None
            self.down = int(s.split("osd.")[1])
        elif "systemctl start" in s:
            self.down = None
        elif "owrestore.py" in s:
            o = int(s.split("ceph-")[-1].split()[0])
            assert self.down == o and "--pool 7" in s
            if self.fail_scan == o:
                self.fail_scan = None
                return None
            return "".join(json.dumps(r) + "\n" for r in self.records(o) + [{"kind": "meta"}])
        elif s.startswith("chronyc"):
            return "Leap status     : Normal"
        return ""

    def records(self, o):
        import pgmap
        _, log = m.read_log(self.d + "/run/replay.csv")
        out = []
        for (e, x), v in byte_records([(a[2] // (600 * NS), a[4], a[5]) for a in log]).items():
            n = "rbd_data.fake.%016x" % x
            if o in self.act[pgmap.pg_of(7, 64, n)][:2]:
                out.append({"kind": "record", "osd": o, "name": n, "epoch": e, "existed0": True, "d_bytes": v["d_bytes"], "d_footprint": v["footprint"],
                            "d_runs": v["d_runs"], "h_bytes": 0, "c_bytes": 0, "s_bytes": 0, "read_ok": True})
        return out

    def ceph(self, a):
        a = [x for x in a if x not in ("-f", "json")]
        k = " ".join(a)
        if k.startswith("osd pool create"):
            self.pool = a[3]
            self.act = {"7.%x" % i: random.Random(i).sample(range(8), 3) for i in range(64)}
        if k.startswith("balancer "):
            self.balancer = {"on": True, "off": False}.get(a[1], self.balancer)
        r = {"fsid": "F", "versions": {"osd": {"ceph version 19.2.3 (8fa1b44) squid": 8}}, "osd ls": list(range(8)), "health": "HEALTH_OK",
             "balancer status": {"active": self.balancer}, "osd pool ls detail": [{"pool_name": getattr(self, "pool", ""), "pool_id": 7}],
             "pg stat": {"pg_summary": {"num_pgs": 64, "num_pg_by_state": [{"name": "active+clean", "num": 60}, {"name": "active+clean+scrubbing", "num": 4}]}},
             "osd df": {"nodes": []}, "osd dump": {"osds": [{"osd": i, "up": int(i != self.down)} for i in range(8)]},
             "log last 1000 info cluster": [{"stamp": "x", "name": "osd.1", "message": "replicavault: policy lengthened"}]}.get(k)
        if k.startswith("pg ls-by-pool"):
            r = {"pg_stats": [{"pgid": p, "acting": v} for p, v in self.act.items()]}
        elif k.startswith("osd find"):
            r = {"host": "node%d" % (int(a[2]) // 2 + 1)}
        elif k.endswith("rv clock dump"):
            r = {"epoch_seconds": 600, "epoch_wall": True, "epoch": 1}
        elif k.endswith("perf dump"):
            r = {"bluestore": {"rv_records": 1, "x": 2}}
        return r if isinstance(r, str) else json.dumps(r)


class Runner(unittest.TestCase):
    def test_every_step_on_a_simulated_cluster(self):
        import run_s6
        m.E, m.MARGIN = 600, 5
        raw = slice_(1500, 1500, 5)
        with tempfile.TemporaryDirectory() as d:
            sl, run = d + "/s.xz", d + "/run"
            open(d + "/s.csv", "w").writelines("%d,%d,%d\n" % x for x in raw)
            subprocess.run([sys.executable, HERE + "/s6model.py", "make", d + "/s.csv", sl, "--vol", "0", "--start", "0", "--seconds", "1500"], check=True)
            open(d + "/state", "w").write("fsid=F\nconfig=A\nbuild=rc-eval\nprofile=rv-full-wallep\nosd_hosts=node1 node2 node3 node4\n")
            json.dump(m.predict(sl), open(d + "/prediction.json", "w"))
            cl = FakeCluster(d, raw)

            def client(self_, cmd, *a):
                if cmd == "prefill":
                    return {"block_name_prefix": "rbd_data.fake", "image_bytes": cl.lay.size}
                if cmd == "run":
                    start = (int(cl.t) // 600 + 1) * 600 * NS + 5 * NS
                    with open(run + "/replay.csv", "w") as f:
                        f.write("#%s\nx\n" % json.dumps({"start_ns": start, "epoch_seconds": 600}))
                        for i, (t, o, n) in enumerate(cl.lay.ops):
                            f.write("%d,%d,%d,%d,%d,%d,0\n" % (i, start + t * 1000, start + t * 1000 + 100, start + t * 1000 + 9000000, o, n))
                return {}
            real = subprocess.run

            def sub(cmd, **k):                                 # compare.py with this test's prediction
                return types.SimpleNamespace(returncode=compare.main(cmd[2], d + "/prediction.json")) if cmd[1].endswith("compare.py") else real(cmd, **k)
            clock = types.SimpleNamespace(**{k: getattr(time, k) for k in ("strftime", "gmtime", "localtime")}, time=lambda: cl.t,
                                          sleep=lambda s: setattr(cl, "t", cl.t + s))
            run_s6.sh, run_s6.S6.client, run_s6.STATE, run_s6.SLICE, run_s6.HERE, run_s6.time = cl.sh, client, d + "/state", sl, d, clock
            run_s6.subprocess = types.SimpleNamespace(run=sub, TimeoutExpired=subprocess.TimeoutExpired)
            run_s6.rgw_check = types.SimpleNamespace(S3=d + "/no-rgw")

            def go(*a):
                sys.argv = ["run_s6.py", *a]
                return run_s6.main()
            # preflight stops on the wrong build and changes nothing
            text = open(d + "/state").read()
            open(d + "/state", "w").write(text.replace("rc-eval", "vanilla"))
            self.assertRaises(SystemExit, go, "all", d + "/wrong")
            self.assertFalse([c for c in cl.cmds if "sed" in c or "create" in c])
            open(d + "/state", "w").write(text)

            cl.fail_scan = 5                                   # one scan fails; the same command resumes
            self.assertRaises(RuntimeError, go, "all", run)
            self.assertIsNone(cl.down)                         # and its OSD was started again
            self.assertTrue(cl.cmds[-1].endswith("unset noout"))
            n = len(cl.cmds)
            self.assertEqual(go("all", run), 0)
            self.assertFalse([c for c in cl.cmds[n:] if "pool create" in c or "ceph-4 " in c])
            self.assertEqual(sum("systemctl stop" in c for c in cl.cmds), 9)
            c = json.load(open(run + "/compare.json"))
            self.assertTrue(c["valid"] and c["within_10_pct"])
            self.assertEqual({(o["identical"], o["differ_otherwise"]) for o in c["objects"].values()}, {(c["objects"]["primary"]["object_epochs"], 0)})
            self.assertEqual(cl.policy["node3"], cl.POL.replace("2h 2h 0", "48h 48h 0"))
            self.assertFalse(cl.balancer)
            self.assertRaises(SystemExit, go, "replay", run)   # never twice on one image
            go("cleanup", run)
            self.assertEqual(set(cl.policy.values()), {cl.POL})
            self.assertTrue(cl.balancer)
            self.assertFalse([c for c in cl.cmds if "pool rm" in c or "pool delete" in c])


if __name__ == "__main__":
    unittest.main(buffer=True)
