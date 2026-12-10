// ibmstat: request-type census of one IBM Cloud Object Storage trace (SNIA IOTTA), from stdin.
//
// Line format (inferred from github.com/ds2-lab/infinibench simulator/readers/ibm_object_store_reader.go;
// to be confirmed on the data):  <ts_ms> REST.<METHOD>.OBJECT <object_id> [<size>] [<first> <last>]
// Unknown or malformed lines are counted, never dropped silently; the first few are echoed to stderr.
//
// Reports:
//  - lines per method; with a size field; with a range; ranged non-GETs;
//  - DELETEs: of a key known to exist (seen PUT/COPY, or a GET/HEAD with a size), of an unknown key,
//    and the destroyed bytes (last known size);
//  - PUTs over a key known to exist (a destruction even without DELETE) and the destroyed bytes;
//  - object size histogram (log2) of PUTs;
//  - time from each DELETE to the next request for the same key (log2 ms histogram), and the
//    number of deletes never followed by a request in the trace.
//
// Build: g++ -O3 -march=native -std=c++17 -o ibmstat ibmstat.cc
#include <cstdio>
#include <cstdint>
#include <cstring>
#include <string>
#include <map>
#include <unordered_map>
#include <vector>

static uint64_t fnv(const char *p, size_t n) {
  uint64_t h = 1469598103934665603ull;
  for (size_t i = 0; i < n; i++) { h ^= (unsigned char)p[i]; h *= 1099511628211ull; }
  return h;
}

struct Key {
  uint64_t size = 0;
  uint64_t del_t = 0;    // time of a pending delete (no request seen since), 0 if none
  uint8_t exists = 0;    // 0 unknown, 1 exists, 2 deleted
};

struct M { uint64_t n = 0, sized = 0, ranged = 0, bytes = 0; };

static int lg2(uint64_t x) { int b = 0; while (x > 1) { x >>= 1; b++; } return b; }

int main() {
  std::unordered_map<uint64_t, Key> keys;
  keys.reserve(1 << 22);
  std::map<std::string, M> meth;
  uint64_t lines = 0, bad = 0, t_first = 0, t_last = 0;
  uint64_t del_known = 0, del_unknown = 0, del_again = 0, del_bytes = 0;
  uint64_t put_over = 0, put_over_bytes = 0, put_new = 0, put_after_del = 0;
  uint64_t ranged_nonget = 0;
  uint64_t put_size_h[64] = {0}, ttfm_h[64] = {0}, ttfm_n = 0;
  char line[4096];
  while (fgets(line, sizeof line, stdin)) {
    lines++;
    char *f[8]; int nf = 0;
    for (char *s = strtok(line, " \t\r\n"); s && nf < 8; s = strtok(nullptr, " \t\r\n")) f[nf++] = s;
    if (nf < 3) { if (bad++ < 5) fprintf(stderr, "bad line %lu\n", lines); continue; }
    uint64_t t = strtoull(f[0], nullptr, 10);
    if (!t_first) t_first = t;
    t_last = t;
    std::string m = f[1];
    if (m.rfind("REST.", 0) == 0 && m.size() > 12 && m.compare(m.size() - 7, 7, ".OBJECT") == 0)
      m = m.substr(5, m.size() - 12);
    M &mm = meth[m];
    mm.n++;
    bool sized = nf >= 4, ranged = nf >= 6;
    uint64_t size = sized ? strtoull(f[3], nullptr, 10) : 0;
    if (sized) { mm.sized++; mm.bytes += size; }
    if (ranged) { mm.ranged++; if (m != "GET") ranged_nonget++; }
    Key &k = keys[fnv(f[2], strlen(f[2]))];
    if (k.del_t) {  // first request after a delete
      ttfm_h[lg2(t - k.del_t + 1)]++; ttfm_n++; k.del_t = 0;
    }
    if (m == "DELETE") {
      if (k.exists == 1) { del_known++; del_bytes += k.size; }
      else if (k.exists == 2) del_again++;
      else del_unknown++;
      k.exists = 2; k.del_t = t ? t : 1;
    } else if (m == "PUT" || m == "COPY") {
      if (k.exists == 1) { put_over++; put_over_bytes += k.size; }
      else if (k.exists == 2) put_after_del++;
      else put_new++;
      if (m == "PUT" && sized) put_size_h[lg2(size + 1)]++;
      k.exists = 1; if (sized) k.size = size;
    } else if ((m == "GET" || m == "HEAD") && sized && k.exists == 0) {
      k.exists = 1; k.size = size;  // the object existed before the trace
    }
  }
  uint64_t pending = 0;
  for (auto &kv : keys) if (kv.second.del_t) pending++;
  printf("lines\t%lu\nbad\t%lu\nkeys\t%zu\nt_first_ms\t%lu\nt_last_ms\t%lu\nspan_h\t%.2f\n", lines, bad,
         keys.size(), t_first, t_last, (t_last - t_first) / 3.6e6);
  printf("method\tn\twith_size\twith_range\tsize_bytes_sum\n");
  for (auto &kv : meth)
    printf("%s\t%lu\t%lu\t%lu\t%lu\n", kv.first.c_str(), kv.second.n, kv.second.sized, kv.second.ranged,
           kv.second.bytes);
  printf("ranged_non_get\t%lu\n", ranged_nonget);
  printf("delete_of_known\t%lu\ndelete_of_unknown\t%lu\ndelete_of_deleted\t%lu\ndelete_bytes_known\t%lu\n",
         del_known, del_unknown, del_again, del_bytes);
  printf("put_over_existing\t%lu\nput_over_bytes\t%lu\nput_new_key\t%lu\nput_after_delete\t%lu\n", put_over,
         put_over_bytes, put_new, put_after_del);
  printf("deletes_never_requested_again\t%lu\n", pending);
  printf("put_size_log2_hist");
  for (int i = 0; i < 64; i++) if (put_size_h[i]) printf("\t2^%d:%lu", i, put_size_h[i]);
  printf("\ntime_to_first_miss_log2ms_hist");
  for (int i = 0; i < 64; i++) if (ttfm_h[i]) printf("\t2^%d:%lu", i, ttfm_h[i]);
  printf("\n");
  return 0;
}
