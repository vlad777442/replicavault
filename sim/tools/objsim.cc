// objsim: per-minute series for the object model of sim/MODEL.md §2, §3, §4.2 and the S4 delete records,
// from one IBM COS trace on stdin ("<ts_ms> REST.<M>.OBJECT <key> [size] [first last]").
//
// Destruction events: DELETE of an existing key; PUT or COPY over an existing key.
// "Existing" = seen in a PUT/COPY, or in a GET/HEAD carrying a size (MODEL §2.3). DELETEs of keys never
// sized are counted, and an imputed size is drawn from this trace's PUT/COPY sizes seen so far (decision 7;
// the first such deletes before any PUT draw from all PUT/COPY sizes of a first pass, so run with -f FILE).
//
// Per period P (minutes; bucket k = floor((minute + phase_P) / P)), per minute m, bytes:
//   ow_rados[P][m]  epoch rule (§2.1): first PUT/COPY-over of a key in its bucket, if the key existed at the
//                   bucket start: its epoch-start size, rounded up to 4 KiB.
//   ow_head[P][m]   the same for the RGW head, min(size, 4 MiB) (§2.2).
//   b1[P][m]        B1 / B3-history rule (§3, §4.2): first destruction (overwrite or delete) of a key in its
//                   bucket, if it existed at the bucket start: its size at the bucket start (whole object).
//   b1_imp[P][m]    the same with imputed sizes for unsized deletes.
//   xfer[P][m]      B3 transfer (§4.2): net bytes of keys written in the bucket, latest version only
//                   (a later write in the same bucket replaces the earlier one; a delete removes it).
//   rec[P][k]       ReplicaVault records: keys with an overwrite record in bucket k (rados rule).
// P-independent, per minute:
//   del_known, del_imp (bytes; imputed includes known), del_n, del_unknown_n, putover_perput (old size per
//   PUT-over, the upper-bound rule), tail (bytes of RGW tails destroyed: size - 4 MiB for deletes and
//   overwrites), head_del (RGW head bytes deleted), live (net change of known live bytes).
// Young-object rule (v2 candidate, Vlad 2026-12-13; not used by the main results), per P, per minute:
//   yd_known[P]  known bytes of DELETEs of keys that came to exist within the delete's own bucket (not retained
//                under the rule; for RGW also the head, min(size, 4 MiB): yd_head[P]); yd_n[P] their count.
//   yt_req[P]    RGW tail bytes destroyed (DELETE or PUT/COPY-over) whose version was written within the bucket
//                of the destroying request.
//   yt_gc[P]     the same, judged at GC time (m + 120 min): version write and GC removal in one bucket. This is
//                what an OSD sees: a RADOS object created and removed within one epoch.
// S4: one record per DELETE (float64 x 7): t_min, size (-1 unknown), age since PUT/COPY (min, -1 unknown),
//   age since last access (min, -1 unknown), n_GETs before, mean inter-GET gap (min, -1 if < 2 GETs),
//   predicted time to first miss (min, -1 if < 2 GETs): the next GET of a periodic reader with that gap.
//
// Build: g++ -O3 -march=native -std=c++17 -o objsim objsim.cc
// Usage: objsim -o OUTPREFIX -m MINUTES [-s SEED] [-f SIZESFILE]  < trace
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <cstdint>
#include <cmath>
#include <string>
#include <vector>
#include <unordered_map>
#include <random>

static const int NP = 8;
static const uint32_t PER[NP] = {1, 5, 10, 15, 30, 60, 360, 1440};
static const uint64_t HEAD = 4ull << 20;
static const uint32_t NONEK = 0xffffffffu;
static const int32_t PRE = -(1 << 30);  // "existed before the trace": earlier than every bucket start

static uint64_t fnv(const char *p, size_t n) {
  uint64_t h = 1469598103934665603ull;
  for (size_t i = 0; i < n; i++) { h ^= (unsigned char)p[i]; h *= 1099511628211ull; }
  return h;
}
static uint64_t mix(uint64_t x) {
  x += 0x9e3779b97f4a7c15ull; x = (x ^ (x >> 30)) * 0xbf58476d1ce4e5b9ull; x = (x ^ (x >> 27)) * 0x94d049bb133111ebull;
  return x ^ (x >> 31);
}
static inline uint64_t up4k(uint64_t x) { return (x + 4095) & ~4095ull; }

struct Key {
  uint64_t size = 0;       // current size if exists
  uint64_t imp = 0;        // imputed size if unsized
  uint64_t xsize[NP];      // bytes counted in xfer for this key in its current bucket
  uint32_t okb[NP];        // bucket of the last rados overwrite record
  uint32_t dkb[NP];        // bucket of the last b1 destruction
  uint32_t xkb[NP];        // bucket of the last xfer count
  int32_t first_min = 0;   // minute the key came to exist in its current life; PRE if it existed before the trace
  double t_put = -1, t_access = -1, t_lastget = -1, gapsum = 0;
  uint32_t ngets = 0;
  uint8_t exists = 0;      // 0 unknown, 1 exists, 2 deleted
  bool sized = false;
  Key() { for (int p = 0; p < NP; p++) { okb[p] = dkb[p] = xkb[p] = NONEK; xsize[p] = 0; } }
};

int main(int argc, char **argv) {
  std::string out, sizesf; uint32_t M = 0; uint64_t seed = 1;
  for (int i = 1; i < argc; i++) {
    if (!strcmp(argv[i], "-o")) out = argv[++i];
    else if (!strcmp(argv[i], "-m")) M = atoi(argv[++i]);
    else if (!strcmp(argv[i], "-s")) seed = strtoull(argv[++i], nullptr, 10);
    else if (!strcmp(argv[i], "-f")) sizesf = argv[++i];
  }
  if (out.empty() || !M) { fprintf(stderr, "usage: objsim -o PREFIX -m MINUTES [-s SEED] [-f sizes]\n"); return 2; }
  uint32_t phase[NP];
  for (int p = 0; p < NP; p++) phase[p] = (uint32_t)(mix(seed * 1000003 + PER[p]) % PER[p]);
  std::vector<uint64_t> pool;  // PUT/COPY sizes for imputation
  if (!sizesf.empty()) {
    FILE *f = fopen(sizesf.c_str(), "r"); unsigned long long x;
    while (f && fscanf(f, "%llu", &x) == 1) pool.push_back(x);
    if (f) fclose(f);
  }
  std::mt19937_64 rng(seed);
  auto S = [&](size_t n) { return std::vector<double>(n, 0.0); };
  std::vector<std::vector<double>> ow_rados(NP, S(M)), ow_head(NP, S(M)), b1(NP, S(M)), b1_imp(NP, S(M)), xfer(NP, S(M));
  std::vector<std::vector<double>> yd_known(NP, S(M)), yd_head(NP, S(M)), yd_n(NP, S(M)), yt_req(NP, S(M)), yt_gc(NP, S(M));
  std::vector<std::vector<double>> rec(NP);
  for (int p = 0; p < NP; p++) rec[p].assign((M + PER[p]) / PER[p] + 1, 0);
  auto del_known = S(M), del_imp = S(M), del_n = S(M), del_unk = S(M), putover = S(M), tail = S(M), head_del = S(M), live = S(M);
  std::vector<double> delrec;
  std::unordered_map<uint64_t, Key> keys;
  keys.reserve(1 << 22);
  char line[4096];
  uint64_t lines = 0, bad = 0, past = 0;
  double t0 = -1;
  while (fgets(line, sizeof line, stdin)) {
    lines++;
    char *f[7]; int nf = 0;
    for (char *s = strtok(line, " \t\r\n"); s && nf < 7; s = strtok(nullptr, " \t\r\n")) f[nf++] = s;
    if (nf < 3) { bad++; continue; }
    double tms = strtod(f[0], nullptr);
    if (t0 < 0) t0 = tms;
    double tmin = (tms - t0) / 60000.0;
    uint32_t m = (uint32_t)tmin;
    if (m >= M) { past++; m = M - 1; }
    const char *meth = f[1];
    char mc = (strncmp(meth, "REST.", 5) == 0) ? meth[5] : '?';  // G(ET) P(UT) H(EAD) D(ELETE) C(OPY)
    bool sized = nf >= 4;
    uint64_t size = sized ? strtoull(f[3], nullptr, 10) : 0;
    Key &k = keys[fnv(f[2], strlen(f[2]))];
    uint32_t kb[NP]; int32_t st[NP];
    for (int p = 0; p < NP; p++) { kb[p] = (m + phase[p]) / PER[p]; st[p] = (int32_t)(kb[p] * PER[p]) - (int32_t)phase[p]; }
    auto existed_at = [&](int p) { return k.exists == 1 && k.first_min < st[p]; };
    auto young_tail = [&](uint64_t tb) {  // tails of the current version, written at k.t_put (minutes)
      if (!tb || k.t_put < 0) return;
      uint32_t vm = (uint32_t)k.t_put, gm = m + 120;
      for (int p = 0; p < NP; p++) {
        uint32_t vb = (vm + phase[p]) / PER[p];
        if (vb == kb[p]) yt_req[p][m] += (double)tb;
        if (vb == (gm + phase[p]) / PER[p]) yt_gc[p][m] += (double)tb;
      }
    };
    auto destroy_b1 = [&](uint64_t old, uint64_t old_imp) {  // B1/B3-history rule
      for (int p = 0; p < NP; p++)
        if (k.dkb[p] != kb[p]) {
          if (existed_at(p)) { b1[p][m] += old; b1_imp[p][m] += old ? old : old_imp; }
          k.dkb[p] = kb[p];
        }
    };
    if (mc == 'G' || mc == 'H') {
      if (mc == 'G') {
        if (k.t_lastget >= 0) k.gapsum += tmin - k.t_lastget;
        k.t_lastget = tmin; k.ngets++;
      }
      k.t_access = tmin;
      if (sized && k.exists == 0) { k.exists = 1; k.size = size; k.sized = true; k.first_min = PRE; live[m] += size; }
    } else if (mc == 'P' || mc == 'C') {
      if (k.exists == 1) {  // PUT/COPY over an existing key: a destruction
        uint64_t old = k.sized ? k.size : 0;
        putover[m] += up4k(old);
        if (old > HEAD) { tail[m] += old - HEAD; young_tail(old - HEAD); }
        for (int p = 0; p < NP; p++)
          if (k.okb[p] != kb[p]) {
            if (existed_at(p)) { ow_rados[p][m] += up4k(old); ow_head[p][m] += up4k(std::min(old, HEAD)); rec[p][kb[p]]++; }
            k.okb[p] = kb[p];
          }
        destroy_b1(old, k.imp);
        live[m] -= (double)old;
      } else {
        k.first_min = (int32_t)m;
      }
      if (sized) pool.push_back(size);
      for (int p = 0; p < NP; p++) {  // B3 transfer: latest version of the key within the bucket
        if (k.xkb[p] != kb[p]) { k.xkb[p] = kb[p]; k.xsize[p] = 0; }
        xfer[p][m] += (double)size - (double)k.xsize[p];
        k.xsize[p] = size;
      }
      k.exists = 1; k.size = size; k.sized = sized; k.imp = 0; k.t_put = tmin; k.t_access = tmin;
      live[m] += size;
    } else if (mc == 'D' && k.exists == 2) {
      del_n[m]++;  // a DELETE of a key already deleted in the trace destroys nothing
    } else if (mc == 'D') {
      double szk = -1, imp = 0;
      if (k.exists == 1 && k.sized) {
        szk = (double)k.size; del_known[m] += k.size; del_imp[m] += k.size;
        if (k.size > HEAD) { tail[m] += k.size - HEAD; young_tail(k.size - HEAD); }
        head_del[m] += std::min(k.size, HEAD);
        for (int p = 0; p < NP; p++)
          if (!existed_at(p)) { yd_known[p][m] += k.size; yd_head[p][m] += std::min(k.size, HEAD); yd_n[p][m]++; }
      } else if (k.exists != 2) {
        del_unk[m]++;
        if (!pool.empty()) imp = (double)pool[rng() % pool.size()];
        del_imp[m] += imp;
      }
      del_n[m]++;
      if (k.exists != 1) { k.exists = 1; k.first_min = PRE; k.sized = false; k.imp = (uint64_t)imp; }  // existed before the trace
      destroy_b1(k.sized ? k.size : 0, k.imp);
      for (int p = 0; p < NP; p++)
        if (k.xkb[p] == kb[p]) { xfer[p][m] -= (double)k.xsize[p]; k.xsize[p] = 0; }  // never transferred
      if (k.sized) live[m] -= (double)k.size;
      double gap = k.ngets >= 2 ? k.gapsum / (k.ngets - 1) : -1, ttfm = -1;
      if (gap > 0) { double since = tmin - k.t_lastget; ttfm = gap - std::fmod(since, gap); }
      double r[7] = {tmin, szk, k.t_put >= 0 ? tmin - k.t_put : -1, k.t_access >= 0 ? tmin - k.t_access : -1,
                     (double)k.ngets, gap, ttfm};
      delrec.insert(delrec.end(), r, r + 7);
      k.exists = 2; k.size = 0; k.sized = false;
    } else bad++;
  }
  auto wr = [&](const std::string &name, const std::vector<double> &v) {
    FILE *g = fopen((out + "." + name + ".f64").c_str(), "wb"); fwrite(v.data(), 8, v.size(), g); fclose(g);
  };
  for (int p = 0; p < NP; p++) {
    std::string s = std::to_string(PER[p]);
    wr("ow_rados.P" + s, ow_rados[p]); wr("ow_head.P" + s, ow_head[p]); wr("b1.P" + s, b1[p]);
    wr("b1_imp.P" + s, b1_imp[p]); wr("xfer.P" + s, xfer[p]); wr("rec.P" + s, rec[p]);
    wr("yd_known.P" + s, yd_known[p]); wr("yd_head.P" + s, yd_head[p]); wr("yd_n.P" + s, yd_n[p]);
    wr("yt_req.P" + s, yt_req[p]); wr("yt_gc.P" + s, yt_gc[p]);
  }
  wr("del_known", del_known); wr("del_imp", del_imp); wr("del_n", del_n); wr("del_unknown_n", del_unk);
  wr("putover_perput", putover); wr("tail", tail); wr("head_del", head_del); wr("live", live); wr("deletes", delrec);
  FILE *g = fopen((out + ".meta").c_str(), "w");
  fprintf(g, "{\"minutes\": %u, \"lines\": %lu, \"bad\": %lu, \"past_end\": %lu, \"keys\": %zu, \"deletes\": %zu, \"seed\": %lu, \"phase\": [",
          M, lines, bad, past, keys.size(), delrec.size() / 7, seed);
  for (int p = 0; p < NP; p++) fprintf(g, "%s%u", p ? ", " : "", phase[p]);
  fprintf(g, "], \"periods\": [1, 5, 10, 15, 30, 60, 360, 1440]}\n");
  fclose(g);
  return 0;
}
