import json,re,collections,statistics as st
D='/build/p5/results/rp/lockwait/'
r=json.load(open(D+'run.json'))['legs'][0]
sc=r['scans']; a,b=r['begin'],r['end']
import subprocess
for i in range(1,5):
  h='node%d'%i; t=open(D+'lw-%s.txt'%h).read()
  sha={int(x):int(y) for x,y in re.findall(r'@shared\[(\d+)\]: (\d+)',t)}
  W=[l.split() for l in t.splitlines() if l.startswith('W ')]; W=[(int(x[1])/1e9,int(x[2])/1e6,int(x[3],16)) for x in W if len(x)==4]
  # scans of this host in monotonic time, from its own trace
  o=subprocess.run(['ssh','-n','root@'+h,'grep ^S /root/rp.out | tail -n 12'],capture_output=True,text=True).stdout
  S=[(int(x.split()[1])/1e9,int(x.split()[2])/1e9) for x in o.splitlines()]
  S=[x for x in S if x[0]>W[0][0]-5 and x[1]<W[-1][0]+5]
  ins=lambda w: any(x<w[0]+w[1]/1e3 and y>w[0] for x,y in S)
  by=collections.defaultdict(list)
  for w in W: by[w[2]].append(w)
  print(h,'scans',len(S),round(sum(y-x for x,y in S),1),'s; waits',len(W),'locks',len(by))
  for l,ws in sorted(by.items(),key=lambda k:-sum(w[1] for w in k[1]))[:4]:
    I=[w[1] for w in ws if ins(w)]; O=[w[1] for w in ws if not ins(w)]
    q=lambda v:(len(v),round(sum(v)/1e3,1),'med',round(st.median(v),1),'p99',round(sorted(v)[int(.99*len(v))],1)) if v else (0,)
    print('  lock %x'%l,'reclaimer shared it',sha.get(l,'not among its top 5'),'| in scans',q(I),'| outside',q(O))
  k=[w[1] for w in W if w[2] not in (max(by,key=lambda x:sum(w[1] for w in by[x])),)]
