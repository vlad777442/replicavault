// blkstat: per-volume statistics of a block trace, streamed from stdin.
//
// Formats (-f):
//   ali      device_id,opcode,offset,length,timestamp      (bytes, bytes, microseconds; opcode R/W)
//            github.com/alibaba/block-traces README
//   tencent  Timestamp,Offset,Size,IOType,VolumeID          (seconds, 512 B sectors, sectors; 0 read 1 write)
//            inferred from github.com/NeverMore2744/block-analysis src/trace.h, to be confirmed on the data
//
// Per volume it reports: requests and bytes by type, first/last timestamp, timestamp inversions,
// write working set (unique 4 KiB blocks written), 4 KiB block-writes that hit a block already
// written earlier in the trace (overwrite share, a lower bound: blocks written before the trace
// started are unknown), 4 MiB objects touched by writes, and write bytes per day.
//
// Memory: one 1024-bit bitmap per (volume, 4 MiB object) written.
//
// Build: g++ -O3 -march=native -std=c++17 -o blkstat blkstat.cc
// Usage: pigz -dc io_traces.csv.gz | ./blkstat -f ali [-d device_size.csv] > vol_stats.tsv
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <cstdint>
#include <vector>
#include <unordered_map>
#include <string>
#include <algorithm>

static const uint64_t BLK = 4096, OBJ = 4ull << 20, BPO = OBJ / BLK;  // 1024 blocks per object

struct Vol {
  uint64_t nr = 0, nw = 0, br = 0, bw = 0;
  uint64_t t0 = UINT64_MAX, t1 = 0, inversions = 0, last_t = 0;
  uint64_t blk_writes = 0, blk_overwrites = 0, uniq_blocks = 0, objs = 0;
  uint64_t max_end = 0, capacity = 0;
  std::vector<uint64_t> wbytes_day;  // by day since the trace's first timestamp
  std::unordered_map<uint64_t, uint32_t> obj;  // object index -> bitmap slot
};

static std::vector<Vol> vols;
static std::vector<uint64_t> bitmaps;  // 16 words per slot
static uint64_t g_t0 = UINT64_MAX;     // first timestamp seen (trace units)
static uint64_t ts_per_day = 86400ull * 1000000;

static inline Vol &vol(uint32_t id) {
  if (id >= vols.size()) vols.resize(id + 1);
  return vols[id];
}

static void on_req(uint32_t vid, bool w, uint64_t off, uint64_t len, uint64_t ts) {
  Vol &v = vol(vid);
  if (ts < v.t0) v.t0 = ts;
  if (ts > v.t1) v.t1 = ts;
  if (ts < v.last_t) v.inversions++;
  v.last_t = ts;
  if (g_t0 == UINT64_MAX) g_t0 = ts;
  if (off + len > v.max_end) v.max_end = off + len;
  if (!w) { v.nr++; v.br += len; return; }
  v.nw++; v.bw += len;
  uint64_t day = ts >= g_t0 ? (ts - g_t0) / ts_per_day : 0;
  if (day >= v.wbytes_day.size()) v.wbytes_day.resize(day + 1, 0);
  v.wbytes_day[day] += len;
  if (len == 0) return;
  uint64_t b0 = off / BLK, b1 = (off + len + BLK - 1) / BLK;  // rounded out to 4 KiB
  for (uint64_t b = b0; b < b1;) {
    uint64_t o = b / BPO;
    auto it = v.obj.find(o);
    uint32_t slot;
    if (it == v.obj.end()) {
      slot = bitmaps.size() / 16;
      bitmaps.resize(bitmaps.size() + 16, 0);
      v.obj.emplace(o, slot);
      v.objs++;
    } else slot = it->second;
    uint64_t *bm = &bitmaps[(size_t)slot * 16];
    uint64_t end = std::min(b1, (o + 1) * BPO);
    for (; b < end; b++) {
      uint64_t i = b % BPO, m = 1ull << (i & 63);
      v.blk_writes++;
      if (bm[i >> 6] & m) v.blk_overwrites++;
      else { bm[i >> 6] |= m; v.uniq_blocks++; }
    }
  }
}

// Fast field parsing.
static inline const char *num(const char *p, uint64_t &x) {
  x = 0;
  while (*p >= '0' && *p <= '9') x = x * 10 + (*p++ - '0');
  return p;
}

int main(int argc, char **argv) {
  std::string fmt = "ali", devsize;
  for (int i = 1; i < argc; i++) {
    if (!strcmp(argv[i], "-f") && i + 1 < argc) fmt = argv[++i];
    else if (!strcmp(argv[i], "-d") && i + 1 < argc) devsize = argv[++i];
    else { fprintf(stderr, "usage: blkstat -f ali|tencent [-d device_size.csv]\n"); return 2; }
  }
  bool ali = fmt == "ali";
  if (!ali && fmt != "tencent") { fprintf(stderr, "unknown format\n"); return 2; }
  if (!ali) ts_per_day = 86400;
  if (!devsize.empty()) {
    FILE *f = fopen(devsize.c_str(), "r");
    if (!f) { perror(devsize.c_str()); return 1; }
    char l[256];
    while (fgets(l, sizeof l, f)) {
      uint64_t id, cap;
      const char *p = l;
      if (*p < '0' || *p > '9') continue;  // header
      p = num(p, id); if (*p != ',') continue;
      num(p + 1, cap);
      vol(id).capacity = cap;
    }
    fclose(f);
  }
  const size_t BUF = 64 << 20;
  std::vector<char> buf(BUF + 1);
  size_t have = 0;
  uint64_t lines = 0, bad = 0, header = 0;
  for (;;) {
    size_t n = fread(buf.data() + have, 1, BUF - have, stdin);
    size_t tot = have + n;
    if (tot == 0) break;
    buf[tot] = 0;
    size_t start = 0;
    for (;;) {
      char *nl = (char *)memchr(buf.data() + start, '\n', tot - start);
      if (!nl) {
        if (n == 0 && start < tot) { buf[tot] = '\n'; nl = buf.data() + tot; tot++; }  // last line without \n
        else break;
      }
      *nl = 0;
      const char *p = buf.data() + start;
      start = nl - buf.data() + 1;
      if (!*p) continue;
      lines++;
      if (*p < '0' || *p > '9') { header++; continue; }
      uint64_t a, b, c, d, e;
      if (ali) {  // id,op,off,len,ts
        p = num(p, a); if (*p++ != ',') { bad++; continue; }
        char op = *p++; if (*p++ != ',') { bad++; continue; }
        p = num(p, c); if (*p++ != ',') { bad++; continue; }
        p = num(p, d); if (*p++ != ',') { bad++; continue; }
        p = num(p, e);
        bool w = op == 'W' || op == 'w';
        if (!w && op != 'R' && op != 'r') { bad++; continue; }
        on_req((uint32_t)a, w, c, d, e);
      } else {    // ts,off,size,type,vol
        p = num(p, a); if (*p++ != ',') { bad++; continue; }
        p = num(p, b); if (*p++ != ',') { bad++; continue; }
        p = num(p, c); if (*p++ != ',') { bad++; continue; }
        p = num(p, d); if (*p++ != ',') { bad++; continue; }
        p = num(p, e);
        if (d > 1) { bad++; continue; }
        on_req((uint32_t)e, d == 1, b * 512, c * 512, a);
      }
    }
    if (n == 0) break;
    have = tot - start;
    memmove(buf.data(), buf.data() + start, have);
  }
  fprintf(stderr, "lines %lu header %lu bad %lu bitmaps %lu MiB\n", lines, header, bad,
          (unsigned long)(bitmaps.size() * 8 >> 20));
  printf("vol\tcapacity\tmax_end\tn_read\tn_write\tbytes_read\tbytes_write\tt_first\tt_last\tinversions"
         "\tblk_writes\tblk_overwrites\tuniq_blocks\tobjs_written\tdays\twbytes_per_day\n");
  for (size_t i = 0; i < vols.size(); i++) {
    Vol &v = vols[i];
    if (v.nr + v.nw == 0) continue;
    printf("%zu\t%lu\t%lu\t%lu\t%lu\t%lu\t%lu\t%lu\t%lu\t%lu\t%lu\t%lu\t%lu\t%lu\t%zu\t", i, v.capacity, v.max_end,
           v.nr, v.nw, v.br, v.bw, v.t0, v.t1, v.inversions, v.blk_writes, v.blk_overwrites, v.uniq_blocks,
           v.objs, v.wbytes_day.size());
    for (size_t d = 0; d < v.wbytes_day.size(); d++) printf("%s%lu", d ? "," : "", v.wbytes_day[d]);
    printf("\n");
  }
  return 0;
}
