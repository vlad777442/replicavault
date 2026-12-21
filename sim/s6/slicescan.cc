// slicescan: statistics of every 3 h window of every volume, to choose the S6 slice (sim/s6/README.md).
//
// Input: blksplit's per-volume files (uint32 t_s, first 4 KiB block, blocks). Windows are disjoint and
// aligned to multiples of 3 h from the trace's first midnight; the epochs in a window are its 18
// 600 s parts. One TSV line per window (day 8 on) with at least 1,000 writes:
//   vol win_start_s writes blocks uniq objects  = distinct 4 KiB blocks and 4 MiB objects written
//   existed   blocks written whose block was first written before the window (the overwrite share)
//   ret       sum over epochs of distinct blocks written = bytes retained per copy with a full pre-fill
//   rec       sum over epochs of distinct objects written = records per copy
//   max1 max10  most writes in any second, and in any 10 s; mb1  most MiB in any second
// Build: g++ -O3 -march=native -std=c++17 -pthread -o slicescan slicescan.cc
// Usage: slicescan SPLITDIR MAX_FILE_BYTES THREADS > out.tsv   (larger files are too busy; listed on stderr)
#include <algorithm>
#include <atomic>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <dirent.h>
#include <mutex>
#include <string>
#include <thread>
#include <unordered_map>
#include <vector>
#include <sys/stat.h>
struct Rec { uint32_t t, b, n; };
struct Obj { uint32_t win = ~0u, ep = ~0u; std::vector<uint32_t> bw, be, first; Obj() : bw(1024, ~0u), be(1024, ~0u), first(1024, ~0u) {} };
static const uint32_t W = 10800, E = 600, DAY = 86400;
static std::mutex mu;
static void run(const std::string &dir, int v) {
  FILE *f = fopen((dir + "/v" + std::to_string(v) + ".bin").c_str(), "rb");
  std::unordered_map<uint32_t, Obj> m;
  std::vector<Rec> buf(1 << 16);
  uint32_t cur = ~0u;
  uint64_t nw = 0, bl = 0, un = 0, ob = 0, ex = 0, ret = 0, rec = 0;
  std::vector<uint32_t> sec(W), blk(W);
  std::string out;
  auto flush = [&] {
    if (cur != ~0u && cur * W >= 7 * DAY && nw >= 1000) {
      uint32_t m1 = 0, m10 = 0, b1 = 0, s = 0;
      for (uint32_t i = 0; i < W; i++) {
        m1 = std::max(m1, sec[i]); b1 = std::max(b1, blk[i]);
        s += sec[i]; if (i >= 10) s -= sec[i - 10];
        m10 = std::max(m10, s);
      }
      char l[300];
      snprintf(l, sizeof l, "%d\t%u\t%lu\t%lu\t%lu\t%lu\t%lu\t%lu\t%lu\t%u\t%u\t%.1f\n", v, cur * W, nw, bl, un, ob, ex, ret, rec, m1, m10, b1 / 256.);
      out += l;
    }
    nw = bl = un = ob = ex = ret = rec = 0;
    std::fill(sec.begin(), sec.end(), 0); std::fill(blk.begin(), blk.end(), 0);
  };
  size_t k;
  while ((k = fread(buf.data(), sizeof(Rec), buf.size(), f)) > 0)
    for (size_t i = 0; i < k; i++) {
      uint32_t w = buf[i].t / W, e = buf[i].t / E;
      if (w != cur) { flush(); cur = w; }
      nw++; bl += buf[i].n; sec[buf[i].t % W]++; blk[buf[i].t % W] += buf[i].n;
      for (uint64_t b = buf[i].b, end = b + buf[i].n; b < end; b++) {
        Obj &o = m[b >> 10]; uint32_t j = b & 1023;
        if (o.win != w) { o.win = w; ob++; }
        if (o.ep != e) { o.ep = e; rec++; }
        if (o.first[j] == ~0u) o.first[j] = w;
        if (o.first[j] < w) ex++;
        if (o.bw[j] != w) { o.bw[j] = w; un++; }
        if (o.be[j] != e) { o.be[j] = e; ret++; }
      }
    }
  flush(); fclose(f);
  std::lock_guard<std::mutex> g(mu);
  fwrite(out.data(), 1, out.size(), stdout);
}
int main(int c, char **a) {
  std::string d = a[1]; long mx = atol(a[2]); int J = atoi(a[3]);
  std::vector<std::pair<long, int>> v; DIR *D = opendir(d.c_str()); int x;
  while (dirent *e = readdir(D)) if (sscanf(e->d_name, "v%d.bin", &x) == 1) {
    struct stat s; stat((d + "/" + e->d_name).c_str(), &s);
    if (s.st_size > mx) fprintf(stderr, "too busy: v%d\n", x); else v.push_back({-s.st_size, x});
  }
  std::sort(v.begin(), v.end());
  printf("vol\twin_start_s\twrites\tblocks\tuniq\tobjects\texisted\tret\trec\tmax1\tmax10\tmb1\n");
  std::atomic<size_t> n{0}; std::vector<std::thread> t;
  for (int j = 0; j < J; j++) t.emplace_back([&] { for (size_t i; (i = n++) < v.size();) run(d, v[i].second); });
  for (auto &q : t) q.join();
}
