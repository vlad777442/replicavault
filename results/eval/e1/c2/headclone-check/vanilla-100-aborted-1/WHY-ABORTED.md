# vanilla-100, attempt 1 (2026-12-15): aborted at step 1

T was picked while the new pool's PG stats were still empty (IndexError: acting []). Nothing was attacked. Fixed: the script waits for every PG active+clean and the stats holding every object.
