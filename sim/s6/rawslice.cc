// rawslice: the original writes (microseconds, bytes) of one volume in one window of the raw Alibaba CSV.
// The split files keep whole seconds and whole blocks only. Reads stdin, prints "t_us,offset,length"
// with t_us relative to the window start, and stops once the trace is 120 s past the window.
// Decompresses the archive itself (libz; one thread inflates, one parses), about 65 MB/s of archive.
// zlib.h is not needed: the few declarations used are below, checked by inflateInit2_'s size argument.
// Build: g++ -O3 -march=native -std=c++17 -pthread -o rawslice rawslice.cc /lib/x86_64-linux-gnu/libz.so.1
// Usage: rawslice ARCHIVE.tar.gz VOL WIN_START_S SECONDS > slice.csv
#include <condition_variable>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <mutex>
#include <thread>
#include <vector>
#include <fcntl.h>
#include <unistd.h>
extern "C" {
struct z_stream { const unsigned char *next_in; unsigned avail_in; unsigned long total_in; unsigned char *next_out; unsigned avail_out;
  unsigned long total_out; const char *msg; void *state; void *zalloc; void *zfree; void *opaque; int data_type; unsigned long adler, reserved; };
int inflateInit2_(z_stream *, int, const char *, int);
int inflate(z_stream *, int);
}
static const size_t B = 16 << 20, PAD = 4096;       // PAD: room before each buffer for the previous one's partial line
struct Buf { std::vector<char> d = std::vector<char>(B + PAD); size_t n = 0; bool full = false; } q[4];
static std::mutex mu; static std::condition_variable cv; static bool eof = false, stop = false, bad = false;
static const char *num(const char *p, uint64_t &x) { x = 0; while (*p >= '0' && *p <= '9') x = x * 10 + (*p++ - '0'); return p; }
static void inflater(int fd) {
  z_stream z{}; std::vector<unsigned char> in(8 << 20);
  if (inflateInit2_(&z, 31, "1", sizeof z)) { fprintf(stderr, "zlib init failed\n"); exit(2); }
  for (int i = 0;; i = (i + 1) % 4) {
    { std::unique_lock<std::mutex> l(mu); cv.wait(l, [&] { return !q[i].full || stop; }); if (stop) return; }
    z.next_out = (unsigned char *)q[i].d.data() + PAD; z.avail_out = B;
    int r = 0;
    while (z.avail_out && r == 0) {
      if (!z.avail_in) { ssize_t k = read(fd, in.data(), in.size()); if (k <= 0) { r = -99; break; } z.next_in = in.data(); z.avail_in = k; }
      r = inflate(&z, 0);
    }
    std::lock_guard<std::mutex> l(mu); q[i].n = B - z.avail_out; q[i].full = true;
    if (r) { eof = true; bad = r != 1; cv.notify_all(); return; }
    cv.notify_all();
  }
}
int main(int, char **a) {
  const uint64_t vol = strtoull(a[2], 0, 10), t0 = (1577808000ull + strtoull(a[3], 0, 10)) * 1000000, len = strtoull(a[4], 0, 10) * 1000000;
  int fd = open(a[1], O_RDONLY); if (fd < 0) { perror(a[1]); return 2; }
  posix_fadvise(fd, 0, 0, POSIX_FADV_SEQUENTIAL);
  std::thread th(inflater, fd);
  std::vector<char> rest; uint64_t lines = 0, out = 0, mx = 0; bool past = false;
  for (int i = 0; !past; i = (i + 1) % 4) {
    { std::unique_lock<std::mutex> l(mu); cv.wait(l, [&] { return q[i].full || eof; }); if (!q[i].full) break; }
    if (rest.size() > PAD) { fprintf(stderr, "line too long\n"); return 2; }
    char *s = q[i].d.data() + PAD - rest.size(), *end = q[i].d.data() + PAD + q[i].n, *nl;
    memcpy(s, rest.data(), rest.size());
    while ((nl = (char *)memchr(s, '\n', end - s))) {
      const char *p = s; s = nl + 1;
      if (*p < '0' || *p > '9') continue;
      uint64_t v, off, l, t; p = num(p, v); if (*p != ',') continue;
      lines++;
      if (v != vol && lines % 1024) continue;       // the time of 1 line in 1,024 is enough to know when to stop
      char op = p[1]; if (p[2] != ',') continue;
      p = num(p + 3, off); if (*p != ',') continue; p = num(p + 1, l); if (*p != ',') continue; num(p + 1, t);
      if (t > mx) { if (mx / 86400000000 != t / 86400000000) fprintf(stderr, "day %lu\n", (unsigned long)(t / 1000000 - 1577808000ull) / 86400 + 1); mx = t; }
      if (t > t0 + len + 120000000ull) { past = true; break; }
      if (v == vol && (op == 'W' || op == 'w') && t >= t0 && t < t0 + len) { printf("%lu,%lu,%lu\n", t - t0, off, l); out++; }
    }
    rest.assign(s, end);
    std::lock_guard<std::mutex> l(mu); q[i].full = false; stop = past; cv.notify_all();
  }
  th.join();
  fprintf(stderr, "lines %lu, writes in the window %lu, stopped %s, newest time seen %lu s after the base\n", lines, out,
          past ? "past the window" : bad ? "on a read error" : "at the end", (unsigned long)(mx / 1000000 - 1577808000ull));
  return past ? 0 : 3;
}
