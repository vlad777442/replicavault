"""Which rule tells a bounded backlog from a growing one (sweep.py b)? The reclaimer as built, five levels of load in a row;
each line: the smallest and largest growth, as a share of the destruction rate, over the possible phases of the passes."""
# levels one after another without emptying, as the driver does; W = 300
import statistics as st, bisect
def slope(p):
    mx=st.mean(x for x,_ in p); my=st.mean(y for _,y in p); d=sum((x-mx)**2 for x,_ in p)
    return sum((x-mx)*(y-my) for x,y in p)/d
W=300; F=(.6,.8,.9,1.0,1.1); GAP=60
def sim(R,lim,n,off):
    def dueall(t):       # entries due by t
        x=0
        for k,f in enumerate(F):
            x+=R*f*max(0,min(t-W-k*n*W,n*W))
        return x
    T=len(F)*n*W; t=off; rel=0; ev=[]
    while t<T:
        q=dueall(t)-rel; d=min(q,lim); ev.append((t,d,rel)); rel+=d; t+=d/R+(0 if q>lim else GAP)
    st_=[a for a,_,_ in ev]
    def back(t):
        i=bisect.bisect_right(st_,t)-1
        return dueall(t)-(ev[i][2]+min(ev[i][1],(t-ev[i][0])*R) if i>=0 else 0)
    return back
sets={1.0:(30,10000),.3:(98,30000),.1:(286,80000),.03:(850,200000)}
for n in (4,6,8,12):
  print("windows",n)
  for s,(R,lim) in sets.items():
    row=[]
    for k,f in enumerate(F):
        A=[];B=[];C=[]
        for off in range(0,60,7):
            b=sim(R,lim,n,off); e=(k+1)*n*W
            A.append(slope([(x,b(x)) for x in range(e-2*W,e+1,5)])/(R*f))
            m=max(2,n//2)*W
            B.append(slope([(x,b(x)) for x in range(e-m,e+1,5)])/(R*f))
            C.append((max(b(x) for x in range(e-m//2,e+1,5))-max(b(x) for x in range(e-m,e-m//2+1,5)))/(m/2)/(R*f))
        row.append("%.1f: frozen %+.3f..%+.3f half %+.3f..%+.3f peaks %+.3f..%+.3f"%(f,min(A),max(A),min(B),max(B),min(C),max(C)))
    print("  ",s,"\n      ".join([""]+row))
