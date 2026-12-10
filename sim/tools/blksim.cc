// blksim: per-volume, per-period counts for the block model of sim/MODEL.md (§1, §3, §4, §6, §7a).
//
// Input: per-volume write files from blksplit (12-byte records: t_sec, first 4 KiB block, n blocks), in order.
// For every period P (minutes) and its bucket k = floor((minute + phase_P) / P), with phase_P drawn per P
// from the seed, it counts:
//   per minute m:  ret[P][m]  blocks first-written in their bucket that EXISTED at the bucket start
//                             (MODEL §1.1 R; also B1's and b3_ideal's copy-on-write, §3, §4.1)
//                  uniq[P][m] blocks first-written in their bucket, existing or not (B3 transfer, §4.1;
//                             R in the `upper` mode, §1.3; lost legitimate bytes, §5)
//   per bucket k:  rec[P][k]   objects touched (ReplicaVault records, B1 clones, §1.1, §1.6, §3)
//                  chg[P][k]   objects touched that existed at the bucket start (B3 4 MiB history, §4.1)
//                  runs[P][k]  runs of contiguous retained blocks per (object, bucket) (omap ranges, §1.1)
//   per minute:    newb[m]     blocks written for the first time in the trace (live bytes growth)
// "Existed" means first written earlier in the trace (modes `lower`/`warm`, §1.3); `upper` treats every
// block and object as existing, which is uniq and rec.
// Placement (§7a): object -> PG = hash(seed, vol, obj) % npg; PG -> 3 OSDs on distinct hosts, ordered.
// Fleet per-OSD per-rank sums of ret and uniq per P per minute, and newb per OSD, go to the fleet file.
//
// Time resolution: 1 minute [S]. Minutes past the trace length are clamped into the last minute.
//
// Output: OUT/v<id>.sim per volume (see write_vol), OUT/fleet_osd.bin (see main), OUT/blksim.tsv (index).
// Build: g++ -O3 -march=native -std=c++17 -pthread -o blksim blksim.cc
// Usage: blksim -i SPLITDIR -o OUTDIR -m MINUTES [-j THREADS] [-s SEED] [-c capacities.csv] [vol ...]
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <cstdint>
#include <string>
#include <vector>
#include <unordered_map>
#include <thread>
#include <mutex>
#include <atomic>
#include <algorithm>
#include <dirent.h>

static const int NP = 8;
static const uint32_t PER[NP] = {1, 5, 10, 15, 30, 60, 360, 1440};
static const uint16_t NONE = 0xffff;
static const int BPO = 1024;  // 4 KiB blocks per 4 MiB object
static const int NOSD = 8, NHOST = 4, NPG = 128, NRANK = 3;

static uint32_t M = 44640;  // trace minutes
static uint64_t SEED = 1;
static uint32_t phase[NP];
static uint8_t acting[NPG][NRANK];

static uint64_t mix(uint64_t x) {  // splitmix64
  x += 0x9e3779b97f4a7c15ull;
  x = (x ^ (x >> 30)) * 0xbf58476d1ce4e5b9ull;
  x = (x ^ (x >> 27)) * 0x94d049bb133111ebull;
  return x ^ (x >> 31);
}

struct Obj {
  uint16_t fw[BPO];          // first-write minute, NONE if never
  uint16_t lb[NP][BPO];      // last bucket in which the block was touched, per P
  uint16_t olb[NP];          // last bucket in which the object was touched, per P
  uint16_t ofw;              // first-write minute of any block of the object
  uint8_t pg;
};

struct Acc {  // per-thread fleet accumulators
  std::vector<uint64_t> ret, uniq, newb;  // [osd][rank][P][M], [osd][rank][P][M], [osd][M]
  Acc() : ret((size_t)NOSD * NRANK * NP * M), uniq((size_t)NOSD * NRANK * NP * M), newb((size_t)NOSD * M) {}
};

static inline size_t ix(int osd, int r, int p, uint32_t m) { return (((size_t)osd * NRANK + r) * NP + p) * M + m; }

struct Rec { uint32_t t, b0, n; };

static std::string IN, OUT;
static std::mutex mu;
static FILE *idx;

static void run_vol(uint32_t vid, uint64_t cap, Acc &A) {
  std::string path = IN + "/v" + std::to_string(vid) + ".bin";
  FILE *f = fopen(path.c_str(), "rb");
  if (!f) { perror(path.c_str()); return; }
  uint32_t nb[NP];
  for (int p = 0; p < NP; p++) nb[p] = (M + PER[p]) / PER[p] + 1;
  std::vector<uint32_t> ret((size_t)NP * M, 0), uniq((size_t)NP * M, 0), newb(M, 0);
  std::vector<std::vector<uint32_t>> rec(NP), chg(NP), runs(NP);
  for (int p = 0; p < NP; p++) { rec[p].assign(nb[p], 0); chg[p].assign(nb[p], 0); runs[p].assign(nb[p], 0); }
  std::unordered_map<uint32_t, uint32_t> map;
  std::vector<Obj *> objs;
  std::vector<Rec> buf(1 << 16);
  uint64_t nrec = 0, nblk = 0, beyond_cap = 0;
  size_t got;
  while ((got = fread(buf.data(), sizeof(Rec), buf.size(), f)) > 0) {
    for (size_t r = 0; r < got; r++) {
      uint32_t m = std::min(buf[r].t / 60, M - 1);
      uint64_t b = buf[r].b0, e = b + buf[r].n;
      nrec++; nblk += buf[r].n;
      if (cap && e * 4096 > cap) beyond_cap++;
      uint32_t k[NP]; int32_t st[NP];
      for (int p = 0; p < NP; p++) { k[p] = (m + phase[p]) / PER[p]; st[p] = (int32_t)(k[p] * PER[p]) - (int32_t)phase[p]; }
      while (b < e) {
        uint32_t o = (uint32_t)(b / BPO);
        auto it = map.find(o);
        Obj *ob;
        if (it == map.end()) {
          ob = new Obj;
          memset(ob->fw, 0xff, sizeof ob->fw); memset(ob->lb, 0xff, sizeof ob->lb); memset(ob->olb, 0xff, sizeof ob->olb);
          ob->ofw = NONE;
          ob->pg = (uint8_t)(mix(SEED ^ mix(((uint64_t)vid << 32) | o)) % NPG);
          map.emplace(o, (uint32_t)objs.size()); objs.push_back(ob);
        } else ob = objs[it->second];
        uint32_t i0 = (uint32_t)(b % BPO), i1 = (uint32_t)std::min<uint64_t>(BPO, i0 + (e - b));
        const uint8_t *act = acting[ob->pg];
        for (int p = 0; p < NP; p++) {  // object-level counts, per bucket
          if (ob->olb[p] != k[p]) {
            ob->olb[p] = (uint16_t)k[p];
            rec[p][k[p]]++;
            if (ob->ofw != NONE && (int32_t)ob->ofw < st[p]) chg[p][k[p]]++;
          }
        }
        // Periods outer, blocks inner. fw[] is updated only after every period has seen the segment, so
        // "existed at the bucket start" and the run-neighbour test both use the state before this write.
        for (int p = 0; p < NP; p++) {
          uint16_t *lb = ob->lb[p];
          const uint16_t kp = (uint16_t)k[p];
          const int32_t sp = st[p];
          uint32_t cu = 0, cr = 0; int32_t cruns = 0;
          for (uint32_t i = i0; i < i1; i++) {
            if (lb[i] == kp) continue;  // already touched in this bucket
            cu++;
            uint16_t fw = ob->fw[i];
            if (fw != NONE && (int32_t)fw < sp) {
              cr++;
              int nbr = 0;
              if (i > 0 && lb[i - 1] == kp && ob->fw[i - 1] != NONE && (int32_t)ob->fw[i - 1] < sp) nbr++;
              if (i + 1 < (uint32_t)BPO && lb[i + 1] == kp && ob->fw[i + 1] != NONE && (int32_t)ob->fw[i + 1] < sp) nbr++;
              cruns += 1 - nbr;  // a new run, or joining one or two neighbouring runs
            }
            lb[i] = kp;
          }
          if (cu) {
            uniq[(size_t)p * M + m] += cu;
            for (int r2 = 0; r2 < NRANK; r2++) A.uniq[ix(act[r2], r2, p, m)] += cu;
          }
          if (cr) {
            ret[(size_t)p * M + m] += cr;
            for (int r2 = 0; r2 < NRANK; r2++) A.ret[ix(act[r2], r2, p, m)] += cr;
          }
          runs[p][k[p]] += cruns;
        }
        uint32_t cn = 0;
        for (uint32_t i = i0; i < i1; i++)
          if (ob->fw[i] == NONE) { ob->fw[i] = (uint16_t)m; cn++; }
        if (cn) {
          newb[m] += cn;
          for (int r2 = 0; r2 < NRANK; r2++) A.newb[(size_t)act[r2] * M + m] += cn;  // every replica holds live data
          if (ob->ofw == NONE) ob->ofw = (uint16_t)m;
        }
        b += i1 - i0;
      }
    }
  }
  fclose(f);
  // per-volume output: header, then arrays
  std::string op = OUT + "/v" + std::to_string(vid) + ".sim";
  FILE *g = fopen(op.c_str(), "wb");
  uint32_t hdr[4 + NP] = {0x31534d42 /* "BMS1" */, M, (uint32_t)NP, 0};
  for (int p = 0; p < NP; p++) hdr[4 + p] = PER[p];
  fwrite(hdr, sizeof hdr, 1, g);
  fwrite(phase, sizeof phase, 1, g);
  fwrite(ret.data(), 4, ret.size(), g);
  fwrite(uniq.data(), 4, uniq.size(), g);
  fwrite(newb.data(), 4, newb.size(), g);
  for (int p = 0; p < NP; p++) { fwrite(rec[p].data(), 4, nb[p], g); fwrite(chg[p].data(), 4, nb[p], g); fwrite(runs[p].data(), 4, nb[p], g); }
  fclose(g);
  uint64_t live = 0;
  for (uint32_t m = 0; m < M; m++) live += newb[m];
  { std::lock_guard<std::mutex> l(mu);
    fprintf(idx, "%u\t%lu\t%lu\t%lu\t%zu\t%lu\t%lu\n", vid, cap, nrec, nblk, objs.size(), live, beyond_cap); fflush(idx); }
  for (Obj *ob : objs) delete ob;
}

int main(int argc, char **argv) {
  int J = 16; std::string capf; std::vector<uint32_t> want;
  for (int i = 1; i < argc; i++) {
    if (!strcmp(argv[i], "-i")) IN = argv[++i];
    else if (!strcmp(argv[i], "-o")) OUT = argv[++i];
    else if (!strcmp(argv[i], "-m")) M = atoi(argv[++i]);
    else if (!strcmp(argv[i], "-j")) J = atoi(argv[++i]);
    else if (!strcmp(argv[i], "-s")) SEED = strtoull(argv[++i], nullptr, 10);
    else if (!strcmp(argv[i], "-c")) capf = argv[++i];
    else want.push_back(atoi(argv[i]));
  }
  if (IN.empty() || OUT.empty() || M == 0 || M >= NONE) { fprintf(stderr, "usage: blksim -i DIR -o DIR -m MINUTES [-j N] [-s SEED] [-c caps] [vols]\n"); return 2; }
  for (int p = 0; p < NP; p++) phase[p] = (uint32_t)(mix(SEED * 1000003 + PER[p]) % PER[p]);
  for (int g = 0; g < NPG; g++) {  // 3 OSDs on 3 distinct hosts; OSD = host*2 + slot
    uint64_t h = mix(SEED ^ (0xabcdefull + g));
    int hosts[NHOST] = {0, 1, 2, 3};
    for (int a = NHOST - 1; a > 0; a--) { int b = (int)(h % (a + 1)); h = mix(h); std::swap(hosts[a], hosts[b]); }
    for (int r = 0; r < NRANK; r++) { acting[g][r] = (uint8_t)(hosts[r] * 2 + (h & 1)); h = mix(h); }
  }
  std::unordered_map<uint32_t, uint64_t> caps;
  if (!capf.empty()) {
    FILE *f = fopen(capf.c_str(), "r"); unsigned long a, b;
    while (f && fscanf(f, "%lu,%lu", &a, &b) == 2) caps[a] = b;
    if (f) fclose(f);
  }
  if (want.empty()) {
    DIR *d = opendir(IN.c_str()); struct dirent *de;
    while (d && (de = readdir(d))) { unsigned v; if (sscanf(de->d_name, "v%u.bin", &v) == 1) want.push_back(v); }
    if (d) closedir(d);
  }
  // largest files first, for load balance
  std::vector<std::pair<long, uint32_t>> order;
  for (uint32_t v : want) {
    std::string p = IN + "/v" + std::to_string(v) + ".bin"; FILE *f = fopen(p.c_str(), "rb"); long sz = 0;
    if (f) { fseek(f, 0, SEEK_END); sz = ftell(f); fclose(f); }
    order.push_back({-sz, v});
  }
  std::sort(order.begin(), order.end());
  idx = fopen((OUT + "/blksim.tsv").c_str(), "w");
  fprintf(idx, "vol\tcapacity\tn_write\twrite_blocks\tobjects\tlive_blocks_end\twrites_beyond_capacity\n");
  std::atomic<size_t> next{0};
  std::vector<Acc *> accs(J);
  std::vector<std::thread> th;
  for (int t = 0; t < J; t++) th.emplace_back([&, t] {
    accs[t] = new Acc;
    for (size_t i; (i = next++) < order.size();) { uint32_t v = order[i].second; run_vol(v, caps.count(v) ? caps[v] : 0, *accs[t]); }
  });
  for (auto &x : th) x.join();
  fclose(idx);
  for (int t = 1; t < J; t++) {
    for (size_t i = 0; i < accs[0]->ret.size(); i++) { accs[0]->ret[i] += accs[t]->ret[i]; accs[0]->uniq[i] += accs[t]->uniq[i]; }
    for (size_t i = 0; i < accs[0]->newb.size(); i++) accs[0]->newb[i] += accs[t]->newb[i];
  }
  // fleet file: header, phases, acting sets, then ret, uniq [osd][rank][P][M] and newb [osd][M], uint64
  FILE *g = fopen((OUT + "/fleet_osd.bin").c_str(), "wb");
  uint32_t hdr[8] = {0x31534f46 /* "FOS1" */, M, NP, NOSD, NRANK, NPG, (uint32_t)SEED, 0};
  fwrite(hdr, sizeof hdr, 1, g); fwrite(PER, sizeof PER, 1, g); fwrite(phase, sizeof phase, 1, g); fwrite(acting, sizeof acting, 1, g);
  fwrite(accs[0]->ret.data(), 8, accs[0]->ret.size(), g);
  fwrite(accs[0]->uniq.data(), 8, accs[0]->uniq.size(), g);
  fwrite(accs[0]->newb.data(), 8, accs[0]->newb.size(), g);
  fclose(g);
  return 0;
}
