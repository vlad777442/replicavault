import json,glob,random,statistics as st
random.seed(1);D={}
for f in glob.glob('overhead/leg*/*-run?.json'):
    j=json.load(open(f));l=f.split('/')[1];m=j['meta'];r=j['result'];c=0
    for h in (1,2,3,4):
        s=[x for x in map(json.loads,open('overhead/%s/cpu-node%d.jsonl'%(l,h))) if m['wall_start']<=x['t']<=m['wall_end']]
        c+=(s[-1]['cpu']-s[0]['cpu'])/(s[-1]['t']-s[0]['t'])
    D.setdefault((j['workload'],l.split('-')[1]),{}).setdefault(l,[]).append((r['ops_per_s'],r['lat_ms']['p50'],r['lat_ms']['p99'],1e6*c/r['ops_per_s']))
def cmp(w,i,a,b):
    g=lambda s:[x[i] for v in D[w,s].values() for x in v]
    A,B=g(a),g(b);z=sorted(st.median(random.choices(A,k=len(A)))/st.median(random.choices(B,k=len(B))) for _ in range(5000))
    L=lambda s:[round(st.median(x[i] for x in v),2) for k,v in sorted(D[w,s].items())]
    return '%s %.4g legs %s | %s %.4g legs %s | %.3f [%.3f, %.3f]'%(a,st.median(A),L(a),b,st.median(B),L(b),st.median(A)/st.median(B),z[125],z[4875])
for a,b in (('rc','rcNP'),('dynDNP','rcNP'),('dynF','rc'),('dynD','rc')):
    for w in ('rbd-randwrite-4k','rbd-mix-4k','rados-delete'):
        for i,n in enumerate(('ops/s','p50','p99','CPUus/op')): print(w,n,cmp(w,i,a,b))
