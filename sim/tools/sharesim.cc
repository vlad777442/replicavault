// sharesim: per volume, what each OSD would count for rule (b) (sim/MODEL.md §13), from blksplit's files.
//
// Holders: 0 = the whole volume (every block once); then, per placement, one per OSD, which counts the blocks of
// objects whose primary OR retainer (rank 0 or 1) it is. A block therefore counts twice over the holders of a placement.
// Placement as blksim's (§7a), for any OSD count: object -> PG = hash(seed, vol, obj) % npg; PG -> 3 OSDs on distinct
// hosts, 2 OSDs per host. With 8 OSDs, 128 PGs and the same seed it is blksim's own draw.
// Epochs: 10 min from phase 0 (Unix multiples of 600 s: the trace base is one); 60 min with blksim's phase, holder 0 only.
// Two signals per epoch length, as blksim: ret (first touch in the epoch, of a block that existed at its start), uniq (first touch).
//
// Output OUT/v<id>.shr, little-endian: u32 magic, M, holders, n10, n60, nh, nevents, 0; then
//   S10[2][holders][nh]   u32  blocks per hour (ret, uniq)          S60[2][nh] u32 (holder 0)
//   A10[2][holders][n10]  u32  blocks per epoch                     A60[2][n60] u32
//   L10[2][holders][n10]  u64  sum of blocks x (epoch end - minute)  L60[2][n60] u64
//   events[nevents] {u32 obj; u16 hour; u16 blocks}: blocks written for the first time, per object and hour
//   final live blocks per holder, u64[holders] (a check on the reader's own placement)
// OUT/acting-<nosd>.bin: u8 [npg][3].
// Build: g++ -O3 -march=native -std=c++17 -pthread -o sharesim sharesim.cc
// Usage: sharesim -i SPLITDIR -o OUTDIR -m MINUTES -s SEED [-j N] [-p10 PHASE] [-pl NOSD,NPG]... [vol ...]
#include <algorithm>
#include <atomic>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <dirent.h>
#include <string>
#include <thread>
#include <unordered_map>
#include <vector>

static const uint16_t NONE = 0xffff;
static const uint32_t BPO = 1024;
static uint32_t M = 44640, ph10 = 0, ph60;
static uint64_t SEED = 1;
static std::string IN, OUT;

static uint64_t mix(uint64_t x) {
  x += 0x9e3779b97f4a7c15ull; x = (x ^ (x >> 30)) * 0xbf58476d1ce4e5b9ull; x = (x ^ (x >> 27)) * 0x94d049bb133111ebull;
  return x ^ (x >> 31);
}
struct Place { uint32_t nosd, npg, first; std::vector<uint8_t> act; };
static std::vector<Place> PL;
static uint32_t NHOLD = 1;

static void draw(Place &p) {
  const uint32_t nh = p.nosd / 2;
  p.act.resize(p.npg * 3);
  for (uint32_t g = 0; g < p.npg; g++) {
    uint64_t h = mix(SEED ^ (0xabcdefull + g));
    std::vector<int> hosts(nh);
    for (uint32_t i = 0; i < nh; i++) hosts[i] = i;
    for (int a = (int)nh - 1; a > 0; a--) { int b = (int)(h % (a + 1)); h = mix(h); std::swap(hosts[a], hosts[b]); }
    for (int r = 0; r < 3; r++) { p.act[g * 3 + r] = (uint8_t)(hosts[r] * 2 + (h & 1)); h = mix(h); }
  }
}
struct Obj { uint16_t fw[BPO], l10[BPO], l60[BPO]; uint32_t id; int32_t ev; std::vector<uint32_t> hold; };
struct Rec { uint32_t t, b0, n; };
struct Ev { uint32_t o; uint16_t h, n; };

static void run(uint32_t vid) {
  FILE *f = fopen((IN + "/v" + std::to_string(vid) + ".bin").c_str(), "rb");
  if (!f) { perror("open"); exit(1); }
  const uint32_t nh = (M + 59) / 60, n10 = (M + ph10) / 10 + 1, n60 = (M + ph60) / 60 + 1, H = NHOLD;
  std::vector<uint32_t> S10((size_t)2 * H * nh), S60(2 * nh), A10((size_t)2 * H * n10), A60(2 * n60);
  std::vector<uint64_t> L10((size_t)2 * H * n10), L60(2 * n60), fin(H);
  std::vector<Ev> ev;
  std::unordered_map<uint32_t, uint32_t> map; std::vector<Obj *> objs; std::vector<Rec> buf(1 << 16);
  size_t got;
  while ((got = fread(buf.data(), sizeof(Rec), buf.size(), f)) > 0)
    for (size_t r = 0; r < got; r++) {
      const uint32_t m = std::min(buf[r].t / 60, M - 1), h = m / 60;
      const uint32_t k10 = (m + ph10) / 10, k60 = (m + ph60) / 60;
      const int32_t s10 = (int32_t)(k10 * 10) - (int32_t)ph10, s60 = (int32_t)(k60 * 60) - (int32_t)ph60;
      const uint32_t left10 = s10 + 10 - m, left60 = s60 + 60 - m;
      uint64_t b = buf[r].b0, e = b + buf[r].n;
      while (b < e) {
        const uint32_t o = (uint32_t)(b / BPO), i0 = (uint32_t)(b % BPO), i1 = (uint32_t)std::min<uint64_t>(BPO, i0 + (e - b));
        auto it = map.find(o); Obj *ob;
        if (it == map.end()) {
          ob = new Obj; memset(ob->fw, 0xff, sizeof ob->fw); memset(ob->l10, 0xff, sizeof ob->l10); memset(ob->l60, 0xff, sizeof ob->l60);
          ob->id = o; ob->ev = -1; ob->hold.push_back(0);
          for (auto &p : PL) {
            const uint32_t g = (uint32_t)(mix(SEED ^ mix(((uint64_t)vid << 32) | o)) % p.npg);
            for (int q = 0; q < 2; q++) ob->hold.push_back(p.first + p.act[g * 3 + q]);
          }
          map.emplace(o, (uint32_t)objs.size()); objs.push_back(ob);
        } else ob = objs[it->second];
        uint32_t c10[2] = {0, 0}, c60[2] = {0, 0}, cn = 0;
        for (uint32_t i = i0; i < i1; i++) {
          const uint16_t fw = ob->fw[i];
          if (ob->l10[i] != k10) { ob->l10[i] = (uint16_t)k10; c10[1]++; c10[0] += fw != NONE && (int32_t)fw < s10; }
          if (ob->l60[i] != k60) { ob->l60[i] = (uint16_t)k60; c60[1]++; c60[0] += fw != NONE && (int32_t)fw < s60; }
          if (fw == NONE) { ob->fw[i] = (uint16_t)m; cn++; }
        }
        for (int q = 0; q < 2; q++) {
          if (c10[q]) for (uint32_t x : ob->hold) {
            const size_t a = ((size_t)q * H + x) * n10 + k10;
            S10[((size_t)q * H + x) * nh + h] += c10[q]; A10[a] += c10[q]; L10[a] += (uint64_t)c10[q] * left10;
          }
          if (c60[q]) { S60[q * nh + h] += c60[q]; A60[q * n60 + k60] += c60[q]; L60[q * n60 + k60] += (uint64_t)c60[q] * left60; }
        }
        if (cn) {
          for (uint32_t x : ob->hold) fin[x] += cn;
          if (ob->ev >= 0 && ev[ob->ev].h == h) ev[ob->ev].n += (uint16_t)cn;
          else { ob->ev = (int32_t)ev.size(); ev.push_back({o, (uint16_t)h, (uint16_t)cn}); }
        }
        b += i1 - i0;
      }
    }
  fclose(f);
  for (Obj *o : objs) delete o;
  FILE *g = fopen((OUT + "/v" + std::to_string(vid) + ".shr").c_str(), "wb");
  const uint32_t hdr[8] = {0x31524853, M, H, n10, n60, nh, (uint32_t)ev.size(), 0};
  fwrite(hdr, sizeof hdr, 1, g);
  auto w = [&](auto &v) { fwrite(v.data(), sizeof v[0], v.size(), g); };
  w(S10); w(S60); w(A10); w(A60); w(L10); w(L60); w(ev); w(fin);
  if (fclose(g)) { perror("write"); exit(1); }
}

int main(int argc, char **argv) {
  int J = 16; std::vector<uint32_t> want;
  for (int i = 1; i < argc; i++) {
    std::string a = argv[i];
    if (a == "-i") IN = argv[++i]; else if (a == "-o") OUT = argv[++i]; else if (a == "-m") M = atoi(argv[++i]);
    else if (a == "-s") SEED = strtoull(argv[++i], 0, 10); else if (a == "-j") J = atoi(argv[++i]);
    else if (a == "-p10") ph10 = atoi(argv[++i]);
    else if (a == "-pl") { Place p; if (sscanf(argv[++i], "%u,%u", &p.nosd, &p.npg) != 2 || p.nosd > 254 || p.nosd < 6) return 2; PL.push_back(p); }
    else want.push_back(atoi(argv[i]));
  }
  if (IN.empty() || OUT.empty() || !M || M >= NONE) { fprintf(stderr, "usage: see the source\n"); return 2; }
  ph60 = (uint32_t)(mix(SEED * 1000003 + 60) % 60);
  for (auto &p : PL) {
    p.first = NHOLD; NHOLD += p.nosd; draw(p);
    FILE *g = fopen((OUT + "/acting-" + std::to_string(p.nosd) + ".bin").c_str(), "wb"); fwrite(p.act.data(), 1, p.act.size(), g); fclose(g);
  }
  if (want.empty()) {
    DIR *d = opendir(IN.c_str()); struct dirent *de;
    while (d && (de = readdir(d))) { unsigned v; if (sscanf(de->d_name, "v%u.bin", &v) == 1) want.push_back(v); }
  }
  std::vector<std::pair<long, uint32_t>> order;
  for (uint32_t v : want) { FILE *f = fopen((IN + "/v" + std::to_string(v) + ".bin").c_str(), "rb"); long s = 0; if (f) { fseek(f, 0, SEEK_END); s = ftell(f); fclose(f); } order.push_back({-s, v}); }
  std::sort(order.begin(), order.end());
  std::atomic<size_t> next{0}; std::vector<std::thread> th;
  for (int t = 0; t < J; t++) th.emplace_back([&] { for (size_t i; (i = next++) < order.size();) run(order[i].second); });
  for (auto &x : th) x.join();
  FILE *g = fopen((OUT + "/params.txt").c_str(), "w"); fprintf(g, "seed %lu ph10 %u ph60 %u M %u\n", SEED, ph10, ph60, M); fclose(g);
}
