"""Four simulated receivers with the real CoSound ServerClock; no radio/DAC."""
import json
import math
import random
from app.sync import ServerClock
from app.live import INITIAL_CLOCK_PROBES, INITIAL_CLOCK_INTERVAL, CLOCK_INTERVAL

N=4
DRIFT_PPM=(-100,-35,40,100)
OUTAGE=(10.,20.)
PHASES={"minimal":(0.002,)*N,"mixed_steady":(.01,.04,.12,.3),"uniform_high":(.3,)*N}
def delays(case,i,n):
    if case in PHASES:
        total=PHASES[case][i]
        return total/2,total/2
    # Independent seeded changes in both magnitude and path share. No >1 s RTT.
    # Profiles have distinct means, frequencies, and phase; reproducible, not observed.
    rng=random.Random(19231+104729*i+1009*n)
    total=0.008+(0.10+0.055*i)*rng.random() + (0.12+0.04*i)*(1+math.sin(0.52*n+1.3*i))/2
    share=0.2+0.6*rng.random()
    if case=="changing_symmetric_control": share=0.5
    return total*share,total*(1-share)

def local(i,t):return 100+11*i+t*(1+DRIFT_PPM[i]*1e-6)
def epoch(t):return 1000000+t
def percentile(values,q):
    v=sorted(values);f=(len(v)-1)*q;a=int(f)
    return v[a]+(f-a)*(v[min(a+1,len(v)-1)]-v[a])
def measure(case):
    clocks=[ServerClock() for _ in range(N)]
    tr=[];rtts=[[] for _ in clocks]
    bootstrap=[None]*N;relearn=[None]*N
    for start,end in ((0.,10.),(20.,60.)):
        for i in range(N):
            ts=0.
            j=0
            last_receive=start-1
            while start+ts<end:
                sent=start+ts
                forward,back=delays(case,i,j+(0 if start==0 else 1000))
                process=.002
                er=sent+forward
                es=er+process
                receive=max(es+back,last_receive+0.0001) # Preserve WebSocket TCP response order.
                last_receive=receive
                if receive<end: tr.append((receive,1,i,(sent,er,es,j)))
                ts+=INITIAL_CLOCK_INTERVAL if j+1<INITIAL_CLOCK_PROBES else CLOCK_INTERVAL
                j+=1
    for i in range(N):tr.append((20.,0,i,None))
    tr.extend((m/100,2,-1,None) for m in range(6000))
    skews={"online":[],"holdover":[],"resubscribe":[]}
    offsets={"online":[],"holdover":[],"resubscribe":[]}
    for t,ty,i,args in sorted(tr):
        if ty==0:
            clocks[i].reset()
            continue
        if ty==1:
            sent,er,es,j=args
            accepted=clocks[i].observe(local(i,sent),epoch(er),epoch(es),local(i,t))
            if accepted:
                rtts[i].append(t-sent-(es-er))
                if t < 10. and bootstrap[i] is None and clocks[i].ready:bootstrap[i]=t
                if t>=20. and relearn[i] is None and len(clocks[i]._samples)>=ServerClock.MIN_SAMPLES:relearn[i]=t-20.
            continue
        vals=[c.server_time(local(i,t)) for i,c in enumerate(clocks)]
        if None in vals: continue
        bucket="holdover" if 10<=t<20 else "resubscribe" if 20<=t<21 else "online"
        skews[bucket].append(max(vals)-min(vals))
        offsets[bucket] += [abs(x-epoch(t)) for x in vals]
    ms=lambda x:round(x*1000,3)
    return {
        "injected_rtt_ms_range_by_receiver":[[ms(min(r)),ms(max(r))] for r in rtts],
        "cold_clock_ready_ms_by_receiver":[ms(x) for x in bootstrap],
        "reconnect_three_fresh_samples_ms_by_receiver":[ms(x) for x in relearn],
        "max_pairwise_clock_skew_ms":{k:ms(max(v)) for k,v in skews.items()},
        "p95_pairwise_clock_skew_ms":{k:ms(percentile(v,.95)) for k,v in skews.items()},
        "max_absolute_clock_error_ms":{k:ms(max(v)) for k,v in offsets.items()},
    }

if __name__ == "__main__":
    print(json.dumps({k:measure(k) for k in list(PHASES)+["changing_independently","changing_symmetric_control"]},indent=2))
