import subprocess,re
P='/data/ceph/src/os/RVReclaim.cc'; src=open(P).read()
M={
"split-group (reads only the entries that look due)":("""    ++st->read;
    ReclaimItem it;""","""    ++st->read;
    if (VaultName x; parse_vault_name(name, hash, &x) && overdue(x, n.policy.windows_for(x.pool), n.ci, n.now, n.wall) < 0) { continue; }
    ReclaimItem it;"""),
"split-group (stops at the listing page)":("    if (ls.empty() || next >= end) {\n      return 0;","    if (true) {\n      return 0;"),
"retired counterpart skipped":("    if (!pools.count(rc.base.pool)) {","    if (&rc != from) {"),
"meta counterpart of a retired object skipped":("  const bool seen = !n.read.insert(hash).second;","  const bool seen = !n.read.insert(hash).second || from;\n  if (from && n.loaded.count({hash, from->base.pool})) { return 0; }\n  if (false)"),
"read error ignored":("""    if (r < 0) {
      hold_unreadable(g, n.now);
    } else if""","""    if (r < 0) {
    } else if"""),
"estimate decides":("""    if (r == 0) {
      grp.push_back(std::move(it));""","""    if (VaultName x; r == 0 && parse_vault_name(name, hash, &x) && !x.record && it.vt != VT_NEVER) {
      it.vt = it.order = n.now - (n.wall - std::min(x.when, n.wall));
    }
    if (r == 0) {
      grp.push_back(std::move(it));"""),
"held entries count toward the limit":("  if (uint64_t c = note_ready(n.policy, n.ci, n.now, n.wall, &grp); c) {","  n.releasable += grp.size();\n  if (uint64_t c = note_ready(n.policy, n.ci, n.now, n.wall, &grp); c) {"),
"memory not freed":("	not_before.erase(item_hash(*it));","	(void)it;"),
"name mismatch ignored":("""    } else if (!name_agrees(it)) {
      hold_name(g, &it, n.now);""","""    } else if (false) {"""),
"lateness not corrected":("  late_ns = late;\n","  late_ns = 0;\n"),
"pause skipped":("  if (!names_first || ended || listed < cfg.list_page) {\n    return;","  if (true) {\n    return;"),
"no pause in a group":("    pace(ls.size());	// the group","    //pace(ls.size());	// the group"),
"policy not checked before the first release":("    if (names_first && !asked) {","    if (false) {"),
"a full listing that was ended counts":("      if (r == 0 && !ended) {","      if (r == 0) {"),
"an ended listing goes on":("    if (ls.empty() || next.is_max() || (names_first && ended)) {","    if (ls.empty() || next.is_max()) {"),
}
def sh(c): return subprocess.run(c,shell=True,capture_output=True,text=True).stdout
try:
    for k,(a,b) in M.items():
        if k.startswith("meta counterpart"): b=b.replace("  if (false)","")
        assert src.count(a)==1,(k,src.count(a))
        open(P,'w').write(src.replace(a,b))
        o=sh("cd /data/ceph/build; ninja -j36 ceph_test_objectstore 2>&1 | grep -E ' error' ")
        if o: print(k,"BUILD",o); continue
        T="SameDecisions WrongEstimates SameObject Chain Errors NoStarv FreezeInPass PageB NotBefore Limit Cap PolicyInListing Pacing RecordsAcross".split()
        sh("/data/dyn/names.sh "+" ".join(T))
        bad=[]
        for t in T:
            x=open(f'/data/dyn/n-{t}.txt',errors='replace').read()
            if not re.search(r'\[  PASSED  \] 1 test',x):
                f=re.search(r'store_test.cc:(\d+): Failure',x); bad.append(t+(":"+f[1] if f else ":crash"))
        print(k,"->",", ".join(bad) or "NOT CAUGHT",flush=True)
finally:
    open(P,'w').write(src)
    print(sh("cd /data/ceph/build; ninja -j36 ceph_test_objectstore 2>&1 | tail -1; cd ..; git diff --stat"))
