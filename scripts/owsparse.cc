// owsparse: the client side of the overwrite-retention spike's checksums.
//
//   owsparse <ceph.conf> <pool> [--snap ID] [--ns NS] [--all | names on stdin]
//
// For each object: stat, then one sparse read of the whole object (on a replicated
// pool the OSD answers it from ObjectStore::fiemap, PrimaryLogPG.cc do_sparse_read),
// so the extents are the ones BlueStore holds data for and the gaps are holes. Prints,
// per object, one header line
//   {"name": "...", "exists": true|false, "size": N, "extents": [[off, len], ...]}
// followed by exactly `size` raw bytes (holes as zeros; nothing if absent). owmanifest.py
// turns that into digests. With --snap, reads the object as of that self-managed or
// pool snapshot (RBD image snapshots: the snap id from `rbd snap ls`).
#include <rados/librados.hpp>

#include <cstdio>
#include <iostream>
#include <map>
#include <string>
#include <vector>

static std::string jstr(const std::string& s)
{
  std::string o = "\"";
  char b[8];
  for (unsigned char c : s) {
    if (c == '"' || c == '\\') {
      o += '\\';
      o += c;
    } else if (c < 0x20 || c >= 0x7f) {
      snprintf(b, sizeof(b), "\\u%04x", c);
      o += b;
    } else {
      o += c;
    }
  }
  return o + "\"";
}

int main(int argc, char **argv)
{
  if (argc < 3) {
    std::cerr << "usage: owsparse <conf> <pool> [--snap ID] [--ns NS] [--all]" << std::endl;
    return 2;
  }
  std::string conf = argv[1], pool = argv[2], ns;
  long long snap = -1;
  bool all = false;
  for (int i = 3; i < argc; i++) {
    std::string a = argv[i];
    if (a == "--snap" && i + 1 < argc) {
      snap = std::stoll(argv[++i]);
    } else if (a == "--ns" && i + 1 < argc) {
      ns = argv[++i];
    } else if (a == "--all") {
      all = true;
    } else {
      std::cerr << "unknown argument " << a << std::endl;
      return 2;
    }
  }
  librados::Rados rados;
  int r = rados.init(nullptr);
  if (r == 0) r = rados.conf_read_file(conf.c_str());
  if (r == 0) r = rados.connect();
  if (r < 0) {
    std::cerr << "connect: " << r << std::endl;
    return 1;
  }
  librados::IoCtx io;
  r = rados.ioctx_create(pool.c_str(), io);
  if (r < 0) {
    std::cerr << "ioctx " << pool << ": " << r << std::endl;
    return 1;
  }
  io.set_namespace(ns);
  if (snap >= 0) {
    io.snap_set_read(snap);
  }
  std::vector<std::string> names;
  if (all) {
    for (auto it = io.nobjects_begin(); it != io.nobjects_end(); ++it) {
      names.push_back(it->get_oid());
    }
  } else {
    std::string n;
    while (std::getline(std::cin, n)) {
      if (!n.empty()) names.push_back(n);
    }
  }
  for (auto& n : names) {
    uint64_t size = 0;
    time_t mtime;
    r = io.stat(n, &size, &mtime);
    if (r == -ENOENT) {
      std::cout << "{\"name\": " << jstr(n) << ", \"exists\": false, \"size\": 0, \"extents\": []}\n";
      continue;
    }
    if (r < 0) {
      std::cerr << "stat " << n << ": " << r << std::endl;
      return 1;
    }
    std::map<uint64_t, uint64_t> m;
    ceph::bufferlist bl;
    if (size > 0) {
      r = io.sparse_read(n, m, bl, size, 0);
      if (r < 0) {
        std::cerr << "sparse_read " << n << ": " << r << std::endl;
        return 1;
      }
    }
    std::string data(size, '\0');
    std::string flat = bl.to_str();
    uint64_t pos = 0;
    std::cout << "{\"name\": " << jstr(n) << ", \"exists\": true, \"size\": " << size
              << ", \"extents\": [";
    bool first = true;
    for (auto& [off, len] : m) {
      if (off + len > size || pos + len > flat.size()) {
        std::cerr << "bad extent " << n << " " << off << "~" << len << std::endl;
        return 1;
      }
      data.replace(off, len, flat, pos, len);
      pos += len;
      std::cout << (first ? "" : ", ") << "[" << off << ", " << len << "]";
      first = false;
    }
    std::cout << "]}\n";
    std::cout.write(data.data(), data.size());
  }
  std::cout.flush();
  return 0;
}
