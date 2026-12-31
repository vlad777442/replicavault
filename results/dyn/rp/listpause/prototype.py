# prototype only: page size and pause of the names listing, read from /run/rv-list ("PAGE PAUSE_US") at each pass
import sys
p=sys.argv[1]+'/src/os/RVReclaim.cc'; t=open(p).read()
a='''    ghobject_t next;
    while (!ended) {
      vector<ghobject_t> ls;
      r = do_list(mch, next, ghobject_t::get_max(), 1024, &ls, &next);
'''
assert t.count(a)==1
t=t.replace(a,'''    ghobject_t next;
    int page = 1024;
    long pause_us = 0;
    if (FILE *pf = fopen("/run/rv-list", "r"); pf) {
      if (fscanf(pf, "%d %ld", &page, &pause_us) != 2 || page < 1) {
	page = 1024;
	pause_us = 0;
      }
      fclose(pf);
    }
    while (!ended) {
      vector<ghobject_t> ls;
      if (pause_us && next != ghobject_t()) {
	std::this_thread::sleep_for(std::chrono::microseconds(pause_us));
      }
      r = do_list(mch, next, ghobject_t::get_max(), page, &ls, &next);
''')
open(p,'w').write(t)
