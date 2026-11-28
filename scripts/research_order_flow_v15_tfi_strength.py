"""Round 15: predefined TFI strength/volume bands, not threshold optimization.
Disjoint bins by contemporaneous normalized signed flow and volume ratio.
Development only; nonoverlapping per-cell observations, not portfolio trades.
"""
import argparse,collections,heapq,json,math
from pathlib import Path
import verified_replay_cache as cache
from research_order_flow_v2 import NS,FEE,LOT,files,stamp,day,walk
from research_order_flow_v12_frozen_validation import public_data,INTERVAL,CAP

HORIZONS=(1,5,15,30,60,300,900,1800,3600)
SCENARIOS=((250,0,1.),(500,2,.5),(1000,5,.25))
WINDOWS=(60,300)
STRENGTH_BANDS=((0.,.2),(.2,.4),(.4,.6),(.6,.8),(.8,1.000000001))
VOLUME_BANDS=((0.,1.),(1.,2.),(2.,float('inf')))
def cell(w,i,j):return f'TFI_{w}S_STRENGTH_{i}_VOL_{j}'
NAMES=tuple(cell(w,i,j) for w in WINDOWS for i in range(5) for j in range(3))
def bin_index(value,bands):
    return next((i for i,(lo,hi) in enumerate(bands) if lo<=value<hi),None)
def sign(v):return int(v>0)-int(v<0)
def ofi(prev,cur):
    pb,qb,pa,qa=prev;b,Q,a,A=cur
    return (Q if b>=pb else 0)-(qb if b<=pb else 0)-(A if a<=pa else 0)+(qa if a>=pa else 0)
def imbalance(b,a):return (b-a)/(b+a) if b+a>0 else 0.
def weighted_mid(b,qb,a,qa):return (a*qb+b*qa)/(qb+qa)
def window_features(rows,w):
    n=w//15
    if len(rows)<2*n+1:return None
    r=list(rows)[-(2*n+1):]
    # Each sample represents a complete causal bucket; reject excess drift.
    if r[-1][0]-r[0][0]> (2*w+15)*NS:return None
    old=r[1:n+1];cur=r[n+1:]
    def summarize(part,base):
        flow=sum(x[2] for x in part)
        depth=sum(x[3] for x in part)/len(part)
        vol=sum(x[5] for x in part)
        signed=sum(x[4] for x in part)
        move=(part[-1][1]/base-1)*1e4
        return flow,depth,vol,signed/vol if vol>0 else 0.,move
    return summarize(old,r[0][1]),summarize(cur,r[n][1])
def inputs(rows,ois,t,b,a):
    out={}
    for w in WINDOWS:
        pair=window_features(rows,w)
        if pair is None:continue
        (_,_,pv,_,_),(_,_,v,share,_)=pair
        if pv<=0 or v<=0 or not share:continue
        i=bin_index(abs(share),STRENGTH_BANDS)
        j=bin_index(v/pv,VOLUME_BANDS)
        if i is not None and j is not None:out[cell(w,i,j)]=sign(share)
    return tuple(out.items())
def fills(b,a,slip,depth):
    return {1:walk(a,slip,depth),-1:walk(b,-slip,depth)}
def return_bps(direction,entry,exit,funding):
    gross=direction*(exit-entry)/entry*1e4
    fee=(entry+exit)/entry*FEE*1e4
    return gross,fee,gross-fee+funding/(entry*LOT)*1e4
def funding_amount(d,et,xt,entry,exit,settlements):
    cash=0.;missing=0
    for due in range((et//INTERVAL+1)*INTERVAL,xt+1,INTERVAL):
        v=settlements.get(due)
        if v is None:cash-=LOT*max(entry,exit)*CAP;missing+=1
        else:rate,index=v;cash-=d*LOT*index*rate
    return cash,missing
class Aggregate:
    def __init__(self):
        self.requested=0;self.n=0;self.net=0.;self.net_sq=0.;self.gross=0.;self.fee=0.;self.mid=0.;self.hit=0;self.win=0;self.missing=0;self.days=collections.defaultdict(lambda:[0,0.])
    def add(self,date,gross,fee,net,mid,missing):
        self.n+=1;self.gross+=gross;self.fee+=fee;self.net+=net;self.net_sq+=net*net;self.mid+=mid
        self.hit+=mid>0;self.win+=net>0;self.missing+=missing
        self.days[date][0]+=1;self.days[date][1]+=net
    def report(self):
        n=self.n
        return {'requested':self.requested,'completed':n,'censored_or_unfilled':self.requested-n,'mean_gross_bps':self.gross/n if n else None,'mean_fee_bps':self.fee/n if n else None,'mean_net_bps':self.net/n if n else None,'sample_sd_net_bps':math.sqrt(max(0.,(self.net_sq-self.net*self.net/n)/(n-1))) if n>1 else None,'mean_signed_mid_bps':self.mid/n if n else None,'direction_hit_pct':100*self.hit/n if n else None,'net_positive_pct':100*self.win/n if n else None,'missing_funding_events':self.missing,'daily':{k:{'n':v[0],'mean_net_bps':v[1]/v[0]} for k,v in sorted(self.days.items())}}
def main():
    p=argparse.ArgumentParser()
    for key in ('archive','cache','output'):p.add_argument('--'+key,type=Path,required=True)
    for key in ('start','end'):p.add_argument('--'+key,required=True)
    args=p.parse_args();lo,hi=stamp(args.start),stamp(args.end)
    primary,backup,rest=(files(args.archive,v,lo,hi) for v in ('delta','delta_backup','delta_rest'))
    _,_,settlements,intervals=public_data(primary,backup,lo,hi)
    agg={(n,h,s[0]):Aggregate() for n in NAMES for h in HORIZONS for s in SCENARIOS}
    stats=collections.Counter();coverage=collections.Counter();rows=collections.deque(maxlen=42);ois=collections.deque()
    prev=last=sample=None;flow=volume=signed=depth_sum=0.;depth_n=0
    pending=[];seq=0;next_allowed={};previous_active=set()
    def reset():
        nonlocal prev,last,sample,flow,volume,signed,depth_sum,depth_n,previous_active
        stats['pending_tasks_censored_by_gap']+=len(pending);pending.clear();rows.clear();previous_active=set()
        prev=last=sample=None;flow=volume=signed=depth_sum=0.;depth_n=0
    for t,k,m in cache.events(args.cache,primary,backup,rest,lo,hi,stats):
        if k=='boundary':reset();stats['boundaries']+=1;continue
        if k=='oi':
            ois.append((t,m))
            while len(ois)>1 and ois[1][0]<t-3600*NS:ois.popleft()
            continue
        if k=='trade':
            if last is None:continue
            try:q=float(m['s']);d=1 if m['r']=='t' else -1 if m['r']=='m' else 0
            except (ValueError,TypeError,KeyError):continue
            if d and math.isfinite(q) and q>0:volume+=q;signed+=d*q
            continue
        if k!='book':continue
        if last is not None and t-last>5*NS:reset();stats['book_silences']+=1
        b,a=m.levels();bp,bq=b[0];ap,aq=a[0];mid=(bp+ap)/2;cur=(bp,bq,ap,aq)
        if prev is not None:flow+=ofi(prev,cur)
        prev=cur;last=t;depth_sum+=(bq+aq)/2;depth_n+=1
        quote_cache={}
        # Only consume labels using subsequent quotes, never in signal construction.
        while pending and pending[0][0]<=t:
            due,_,kind,payload=heapq.heappop(pending)
            if t-due>5*NS:stats['expired_tasks']+=1;continue
            if kind=='entry':
                sc,by_horizon,smid,sd=payload
                l,slip,depth=sc
                if l not in quote_cache:quote_cache[l]=fills(b,a,slip,depth)
                entry=quote_cache[l]
                for h,signals in by_horizon.items():
                    seq+=1;heapq.heappush(pending,(t+h*NS+l*1000000,seq,'exit',(sc,signals,smid,sd,h,t,entry)))
            else:
                sc,signals,smid,sd,h,et,entry=payload;l,slip,depth=sc
                if l not in quote_cache:quote_cache[l]=fills(b,a,slip,depth)
                exits=quote_cache[l];vals={}
                for d in (1,-1):
                    ep,xp=entry[d],exits[-d]
                    if ep is None or xp is None:continue
                    fund,missing=funding_amount(d,et,t,ep,xp,settlements)
                    gross,fee,net=return_bps(d,ep,xp,fund)
                    vals[d]=(gross,fee,net,d*(mid/smid-1)*1e4,missing)
                for name,d in signals:
                    if d in vals:agg[name,h,l].add(sd,*vals[d])
        if sample is None:
            sample=t;flow=volume=signed=depth_sum=0.;depth_n=0
            continue
        if t-sample<15*NS:continue
        rows.append((t,mid,flow,depth_sum/depth_n if depth_n else 0.,signed,volume))
        sample=t;flow=volume=signed=depth_sum=0.;depth_n=0
        coverage[day(t)]+=1
        if len(rows)<9 or ap<=bp or (ap-bp)/mid>.0002:
            previous_active=set();continue
        active=set(inputs(rows,ois,t,b,a))
        # Systematic per-cell sampling; horizon cooldown prevents overlapping labels.
        signals=tuple(sorted(active));previous_active=active
        for sc in SCENARIOS:
            l=sc[0];by_horizon={}
            for h in HORIZONS:
                if t+h*NS+2*l*1000000+10*NS>=hi:continue
                eligible=[]
                for name,d in signals:
                    key=(name,h,l)
                    if t<next_allowed.get(key,0):continue
                    # No overlapping scheduled labels within the same cell, even across gaps.
                    # 15s buffer exceeds two modeled latencies plus both maximum 5s fill delays.
                    next_allowed[key]=t+(h+15)*NS
                    agg[key].requested+=1;eligible.append((name,d))
                if eligible:by_horizon[h]=tuple(eligible)
            if by_horizon:
                seq+=1;heapq.heappush(pending,(t+l*1000000,seq,'entry',(sc,by_horizon,mid,day(t))))
    results=[dict(signal=n,horizon_seconds=h,latency_ms=l,**a.report()) for (n,h,l),a in agg.items()]
    out={'window':[args.start,args.end],'scope':'development only; disjoint strength/volume bands at observation time, per-cell nonoverlap, not portfolio trades','signal_names':NAMES,'fixed_thresholds':{'strength_bands':[[0,.2],[.2,.4],[.4,.6],[.6,.8],[.8,1]],'volume_ratio_bands':[[0,1],[1,2],[2,None]],'strength_upper_bound_inclusive_only_at_one':True},'scenarios':SCENARIOS,'horizons':HORIZONS,'coverage':dict(coverage),'stats':dict(stats),'funding_proxy_count':sum(v is not None for v in settlements.values()),'funding_proxy_missing':sum(v is None for v in settlements.values()),'results':results}
    args.output.mkdir(parents=True,exist_ok=True)
    (args.output/'summary.json').write_text(json.dumps(out,indent=2))
    print('EDGE_SUMMARY',json.dumps({'window':out['window'],'coverage':out['coverage'],'stats':out['stats'],'funding_proxy_missing':out['funding_proxy_missing'],'results':[{k:v for k,v in r.items() if k!='daily'} for r in results]}),flush=True)
if __name__=='__main__':main()
