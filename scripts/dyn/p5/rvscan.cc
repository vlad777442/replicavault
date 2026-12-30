// Offline reader of a stopped OSD's vault: what the parts of a reclaimer scan cost
// (notes/dyn/pass-cost-protocol.md). Linked with the unmodified libraries of the installed build.
// It releases nothing and queues no transaction.   rvscan -i <id> --modes list,full,s0,s1,s10,s100
//   list   collection_list alone (1,024 a call, as Reclaimer::scan_meta)
//   full   today's loop: collection_list, then getattrs and stat of every entry
//   sN     names first: list, parse every name, group by object; read (getattrs, stat) every entry of
//          N per mille of the objects, right after the listing chunk that holds them
//   retired  list + stat of every object in collections with the retired marker
#include <chrono>
#include <iostream>
#include <map>
#include <unordered_map>
#include <time.h>
#include "common/ceph_argparse.h"
#include "global/global_context.h"
#include "global/global_init.h"
#include "include/str_list.h"
#include "os/ObjectStore.h"
using namespace std;
static double wall() { return chrono::duration<double>(chrono::steady_clock::now().time_since_epoch()).count(); }
static double cpu() { timespec t; clock_gettime(CLOCK_THREAD_CPUTIME_ID, &t); return t.tv_sec + t.tv_nsec / 1e9; }
struct Acc { double w = 0; uint64_t n = 0; };
static string kind(const string& s)
{
  // rvow1_<epoch>_<pool>_...  rv1_<pool>_...
  auto f = [&](size_t a) { return s.substr(a, s.find('_', a) - a); };
  if (s.compare(0, 6, "rvow1_") == 0) { size_t a = s.find('_', 6) + 1; return "record_p" + f(a); }
  if (s.compare(0, 4, "rv1_") == 0) return "delete_p" + f(4);
  return "other";
}
// pool + nspace, key and object name in hex, and the time in the name (s or epoch)
static bool parse(const string& s, string* chain, uint64_t* when)
{
  size_t e = s.size(); int left = 3;
  while (left && e) { e = s.rfind('_', e - 1); if (e == string::npos) return false; --left; }
  if (s.compare(0, 6, "rvow1_") == 0) {
    char* p; *when = strtoull(s.c_str() + 6, &p, 10);
    size_t a = p - s.c_str() + 1; *chain = s.substr(a, s.find('_', a) - a);
  } else if (s.compare(0, 4, "rv1_") == 0) {
    *chain = s.substr(4, s.find('_', 4) - 4);
    size_t b = s.rfind('_', e - 1); *when = strtoull(s.c_str() + b + 1, nullptr, 10);
  } else return false;
  chain->append(s, e, string::npos);
  return true;
}
int main(int argc, const char** argv)
{
  auto args = argv_to_vec(argc, argv);
  auto cct = global_init(nullptr, args, CEPH_ENTITY_TYPE_OSD, CODE_ENVIRONMENT_UTILITY, 0);
  string modes = "list,full,s0,s10,s100";
  for (auto i = args.begin(); i != args.end();) {
    if (!ceph_argparse_witharg(args, i, &modes, "--modes", (char*)nullptr)) { cerr << "bad argument " << *i << "\n"; return 1; }
  }
  common_init_finish(g_ceph_context);
  auto os = ObjectStore::create(g_ceph_context, "bluestore", g_conf()->osd_data, "");
  if (!os || os->mount() < 0) { cerr << "mount failed" << "\n"; return 1; }
  auto mch = os->open_collection(coll_t::meta());
  list<string> ml; get_str_list(modes, ml);
  for (auto& m : ml) {
    map<string, Acc> attrs, sts; Acc ls_t; map<string, uint64_t> kinds;
    uint64_t entries = 0, objects = 0, read = 0, attr_bytes = 0, split = 0, bad = 0;
    unordered_map<string, uint32_t> last_hash;          // s-modes: is every object's group contiguous?
    double w0 = wall(), c0 = cpu();
    auto rd = [&](ObjectStore::CollectionHandle& ch, const ghobject_t& g, const string& k, bool a) {
      if (a) {
        map<string, bufferlist, less<>> at; double t = wall();
        if (os->getattrs(ch, g, at) < 0) ++bad;
        auto& x = attrs[k]; x.w += wall() - t; ++x.n;
        for (auto& [n, v] : at) attr_bytes += n.size() + v.length();
      }
      struct stat st; double t = wall();
      if (os->stat(ch, g, &st) < 0) ++bad;
      auto& x = sts[k]; x.w += wall() - t; ++x.n; ++read;
    };
    auto each = [&](ObjectStore::CollectionHandle& ch, auto fn, auto end) {
      ghobject_t next;
      while (true) {
        vector<ghobject_t> ls; double t = wall();
        int r = os->collection_list(ch, next, ghobject_t::get_max(), 1024, &ls, &next);
        ls_t.w += wall() - t; ++ls_t.n;
        if (r < 0) { ++bad; break; }
        for (auto& g : ls) fn(g);
        if (ls.empty() || next.is_max()) break;
      }
      end();
    };
    if (m == "list" || m == "full") {
      each(mch, [&](const ghobject_t& g) {
        if (g.hobj.nspace != "replicavault" || g.hobj.oid.name.compare(0, 6, "rvctl_") == 0) return;
        ++entries;
        if (m == "full") { string k = kind(g.hobj.oid.name); ++kinds[k]; rd(mch, g, k, true); }
      }, [] {});
    } else if (m[0] == 's') {
      const uint32_t permille = atoi(m.c_str() + 1);
      vector<ghobject_t> grp; uint32_t h = 0;
      auto flush = [&] {
        if (grp.empty()) return;
        unordered_map<string, uint64_t> newest;
        for (auto& g : grp) {
          string c; uint64_t when = 0;
          if (!parse(g.hobj.oid.name, &c, &when)) { ++bad; continue; }
          auto& n = newest[c]; n = max(n, when);
        }
        objects += newest.size();
        // the choice: a hash of the object's hash, so not a contiguous stretch of the listing
        if ((h * 2654435761u >> 12) % 1000 < permille)
          for (auto& g : grp) rd(mch, g, "all", true);
        grp.clear();
      };
      each(mch, [&](const ghobject_t& g) {
        if (g.hobj.nspace != "replicavault" || g.hobj.oid.name.compare(0, 6, "rvctl_") == 0) return;
        ++entries;
        if (g.hobj.get_hash() != h) { flush(); h = g.hobj.get_hash(); }
        grp.push_back(g);
      }, flush);
    } else if (m == "contig") {
      each(mch, [&](const ghobject_t& g) {
        if (g.hobj.nspace != "replicavault" || g.hobj.oid.name.compare(0, 6, "rvctl_") == 0) return;
        ++entries; string c; uint64_t when;
        if (!parse(g.hobj.oid.name, &c, &when)) { ++bad; return; }
        // seen before with other objects' hashes in between: the group is split
        static uint32_t cur; static uint64_t run;
        if (g.hobj.get_hash() != cur) { cur = g.hobj.get_hash(); ++run; }
        auto p = last_hash.emplace(c, uint32_t(run));
        if (!p.second && p.first->second != uint32_t(run)) { ++split; p.first->second = run; }
        objects += p.second;
      }, [] {});
    } else if (m == "retired") {
      vector<coll_t> cs; os->list_collections(cs);
      for (auto& c : cs) {
        spg_t p; if (!c.is_pg(&p)) continue;
        auto ch = os->open_collection(c); map<string, bufferlist> v;
        if (!ch || os->omap_get_values(ch, p.make_pgmeta_oid(), {"_rv_retired"}, &v) || v.size() != 1) continue;
        ++objects;
        each(ch, [&](const ghobject_t& g) { if (!g.is_pgmeta()) { ++entries; rd(ch, g, "retired", false); } }, [] {});
      }
    } else { cerr << "no mode " << m << "\n"; return 1; }
    double w = wall() - w0, c = cpu() - c0;
    cout << "{\"mode\":\"" << m << "\",\"wall\":" << w << ",\"cpu\":" << c << ",\"entries\":" << entries << ",\"objects\":" << objects
         << ",\"read\":" << read << ",\"attr_bytes\":" << attr_bytes << ",\"split\":" << split << ",\"errors\":" << bad
         << ",\"list\":[" << ls_t.w << "," << ls_t.n << "]";
    for (auto [nm, mp] : {pair("getattrs", &attrs), pair("stat", &sts)}) {
      cout << ",\"" << nm << "\":{"; const char* s = "";
      for (auto& [k, a] : *mp) { cout << s << "\"" << k << "\":[" << a.w << "," << a.n << "]"; s = ","; }
      cout << "}";
    }
    cout << "}\n" << std::flush;
  }
  mch.reset();
  return os->umount() < 0;
}
