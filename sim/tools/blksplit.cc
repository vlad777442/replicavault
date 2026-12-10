// blksplit: split a block trace (stdin, CSV) into per-volume binary files of writes, for blksim.
//
// Record (12 bytes, little-endian): uint32 t  (seconds since the trace's base time, clamped at 0)
//                                   uint32 b0 (first 4 KiB block; requests rounded out to blocks)
//                                   uint32 n  (number of 4 KiB blocks)
// Order within a volume is the trace's order (ties within a second keep file order).
// Reads are not written; their count per volume is in the summary.
//
// Base times: ali 1577808000 (2020-01-01 00:00 GMT+8), tencent 1538323200 (2018-10-01 00:00 GMT+8).
// Formats as in blkstat.cc.
//
// Build: g++ -O3 -march=native -std=c++17 -o blksplit blksplit.cc
// Usage: ... | blksplit -f ali|tencent -o OUTDIR      (writes OUTDIR/v<id>.bin and OUTDIR/summary.tsv)
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <cstdint>
#include <string>
#include <vector>

struct Rec { uint32_t t, b0, n; };
struct Vol { std::vector<Rec> buf; uint64_t nw = 0, nr = 0, wblocks = 0, clamped = 0, inv = 0; uint32_t last = 0; bool used = false; };

static std::string outdir;
static std::vector<Vol> vols;
static const size_t FLUSH = 1 << 15;  // records per flush (384 KiB)

static void flush(uint32_t id) {
  Vol &v = vols[id];
  if (v.buf.empty()) return;
  std::string p = outdir + "/v" + std::to_string(id) + ".bin";
  FILE *f = fopen(p.c_str(), "ab");
  if (!f) { perror(p.c_str()); exit(1); }
  if (fwrite(v.buf.data(), sizeof(Rec), v.buf.size(), f) != v.buf.size()) { perror("fwrite"); exit(1); }
  fclose(f);
  v.buf.clear();
}

static inline const char *num(const char *p, uint64_t &x) {
  x = 0;
  while (*p >= '0' && *p <= '9') x = x * 10 + (*p++ - '0');
  return p;
}

static void on_req(uint32_t id, bool w, uint64_t off, uint64_t len, int64_t tsec) {
  if (id >= vols.size()) vols.resize(id + 1);
  Vol &v = vols[id];
  v.used = true;
  if (!w) { v.nr++; return; }
  if (tsec < 0) { v.clamped++; tsec = 0; }
  uint32_t t = (uint32_t)tsec;
  if (t < v.last) v.inv++;
  v.last = t;
  uint64_t b0 = off / 4096, b1 = (off + len + 4095) / 4096;
  if (b1 == b0) return;  // zero-length write
  if (b1 > 0xffffffffull) { fprintf(stderr, "block index overflow vol %u\n", id); exit(1); }
  v.buf.push_back({t, (uint32_t)b0, (uint32_t)(b1 - b0)});
  v.nw++; v.wblocks += b1 - b0;
  if (v.buf.size() >= FLUSH) flush(id);
}

int main(int argc, char **argv) {
  std::string fmt;
  for (int i = 1; i < argc; i++) {
    if (!strcmp(argv[i], "-f") && i + 1 < argc) fmt = argv[++i];
    else if (!strcmp(argv[i], "-o") && i + 1 < argc) outdir = argv[++i];
  }
  if ((fmt != "ali" && fmt != "tencent") || outdir.empty()) { fprintf(stderr, "usage: blksplit -f ali|tencent -o DIR\n"); return 2; }
  bool ali = fmt == "ali";
  const int64_t base = ali ? 1577808000ll : 1538323200ll;
  const size_t BUF = 64 << 20;
  std::vector<char> buf(BUF + 2);
  size_t have = 0;
  uint64_t lines = 0, bad = 0;
  for (;;) {
    size_t n = fread(buf.data() + have, 1, BUF - have, stdin);
    size_t tot = have + n;
    if (tot == 0) break;
    if (n == 0 && buf[tot - 1] != '\n') buf[tot++] = '\n';
    size_t start = 0;
    for (;;) {
      char *nl = (char *)memchr(buf.data() + start, '\n', tot - start);
      if (!nl) break;
      *nl = 0;
      const char *p = buf.data() + start;
      start = nl - buf.data() + 1;
      if (*p < '0' || *p > '9') continue;
      lines++;
      uint64_t a, b, c, d, e;
      if (ali) {
        p = num(p, a); if (*p++ != ',') { bad++; continue; }
        char op = *p++; if (*p++ != ',') { bad++; continue; }
        p = num(p, c); if (*p++ != ',') { bad++; continue; }
        p = num(p, d); if (*p++ != ',') { bad++; continue; }
        num(p, e);
        bool w = op == 'W' || op == 'w';
        if (!w && op != 'R' && op != 'r') { bad++; continue; }
        on_req((uint32_t)a, w, c, d, (int64_t)(e / 1000000) - base);
      } else {
        p = num(p, a); if (*p++ != ',') { bad++; continue; }
        p = num(p, b); if (*p++ != ',') { bad++; continue; }
        p = num(p, c); if (*p++ != ',') { bad++; continue; }
        p = num(p, d); if (*p++ != ',') { bad++; continue; }
        num(p, e);
        if (d > 1) { bad++; continue; }
        on_req((uint32_t)e, d == 1, b * 512, c * 512, (int64_t)a - base);
      }
    }
    if (n == 0) break;
    have = tot - start;
    memmove(buf.data(), buf.data() + start, have);
  }
  for (uint32_t i = 0; i < vols.size(); i++) flush(i);
  std::string p = outdir + "/summary.tsv";
  FILE *f = fopen(p.c_str(), "w");
  fprintf(f, "vol\tn_write\tn_read\twrite_blocks\tclamped_before_base\tinversions\n");
  for (uint32_t i = 0; i < vols.size(); i++)
    if (vols[i].used)
      fprintf(f, "%u\t%lu\t%lu\t%lu\t%lu\t%lu\n", i, vols[i].nw, vols[i].nr, vols[i].wblocks, vols[i].clamped, vols[i].inv);
  fclose(f);
  fprintf(stderr, "lines %lu bad %lu\n", lines, bad);
  return bad ? 3 : 0;
}
