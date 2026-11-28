"""Round 14 selective flow events. Fixed exploratory hypotheses, not proven rules.
No tuning, future holdout access, portfolio trades or live orders.
The sweep proxy is not a verified sweep; absorption and exhaustion are proxies.
"""
import argparse,collections,heapq,json,math
from pathlib import Path
import verified_replay_cache as cache
from research_order_flow_v2 import NS,FEE,LOT,files,stamp,day,walk
from research_order_flow_v12_frozen_validation import public_data,INTERVAL,CAP

HORIZONS=(1,5,15,30,60,300,900,1800,3600)
SCENARIOS=((250,0,1.),(500,2,.5),(1000,5,.25))
WINDOWS=(60,300)
FAMILIES=('EXTREME_OFI','EXTREME_TFI','ABSORPTION_PROXY','EXHAUSTION_PROXY','SWEEP_PROXY')
NAMES=tuple(f'{k}_{w}S' for k in FAMILIES for w in WINDOWS)+('EXTREME_QUEUE_L1','EXTREME_QUEUE_L10')
# Fixed before replay: no in-sample quantiles, grid or selection by day.
FLOW_SHARE=.8
BURST_MULT=2.
DEPTH_MULT=2.
STALL_BPS=1.
PROGRESS_BPS=5.
QUEUE_THRESHOLD=.8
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
    bp,bq=b[0];ap,aq=a[0]
    for w in WINDOWS:
        pair=window_features(rows,w)
        if pair is None:continue
        (pf,pdep,pv,ps,pm),(f,dep,v,share,move)=pair
        d=sign(share);pd=sign(ps)
        burst=pv>0 and v>=BURST_MULT*pv
        # Large OFI relative to both prevailing displayed depth and prior flow.
        if dep>0 and pdep>0 and abs(f)/dep>=DEPTH_MULT*max(1.,abs(pf)/pdep):
            out[f'EXTREME_OFI_{w}S']=sign(f)
        if burst and abs(share)>=FLOW_SHARE:
            out[f'EXTREME_TFI_{w}S']=d
            # Aggressive flow without corresponding price progress.
            if d*move<=STALL_BPS:out[f'ABSORPTION_PROXY_{w}S']=-d
            # High aggressive flow plus already observed directional displacement.
            if d*move>=PROGRESS_BPS:out[f'SWEEP_PROXY_{w}S']=d
        # Earlier aggressive flow and progress, then falling volume and price/flow reversal.
        if pd and abs(ps)>=FLOW_SHARE and pd*pm>=PROGRESS_BPS and pv>0 and 0<v<=pv/BURST_MULT and pd*share<0 and pd*move<0:
            out[f'EXHAUSTION_PROXY_{w}S']=-pd
    for name,q in [('EXTREME_QUEUE_L1',imbalance(bq,aq)),('EXTREME_QUEUE_L10',imbalance(sum(q for _,q in b),sum(q for _,q in a)))]:
        if abs(q)>=QUEUE_THRESHOLD:out[name]=sign(q)
    return tuple((n,d) for n,d in out.items() if d)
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
        self.requested=0;self.n=0;self.net=0.;self.gross=0.;self.fee=0.;self.mid=0.;self.hit=0;self.win=0;self.missing=0;self.days=collections.defaultdict(lambda:[0,0.])
    def add(self,date,gross,fee,net,mid,missing):
        self.n+=1;self.gross+=gross;self.fee+=fee;self.net+=net;self.mid+=mid
        self.hit+=mid>0;self.win+=net>0;self.missing+=missing
        self.days[date][0]+=1;self.days[date][1]+=net
    def report(self):
        n=self.n
        return {'requested':self.requested,'completed':n,'censored_or_unfilled':self.requested-n,'mean_gross_bps':self.gross/n if n else None,'mean_fee_bps':self.fee/n if n else None,'mean_net_bps':self.net/n if n else None,'mean_signed_mid_bps':self.mid/n if n else None,'direction_hit_pct':100*self.hit/n if n else None,'net_positive_pct':100*self.win/n if n else None,'missing_funding_events':self.missing,'daily':{k:{'n':v[0],'mean_net_bps':v[1]/v[0]} for k,v in sorted(self.days.items())}}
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
        # Only a newly appearing signed event is eligible; do not repeat every sample.
        signals=tuple(sorted(active-previous_active));previous_active=active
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
    out={'window':[args.start,args.end],'scope':'development only; new signed events with per-cell nonoverlap, not portfolio trades','signal_names':NAMES,'fixed_thresholds':{'flow_share':FLOW_SHARE,'volume_burst_multiple':BURST_MULT,'depth_ofi_multiple':DEPTH_MULT,'stall_bps':STALL_BPS,'progress_bps':PROGRESS_BPS,'queue_threshold':QUEUE_THRESHOLD},'scenarios':SCENARIOS,'horizons':HORIZONS,'coverage':dict(coverage),'stats':dict(stats),'funding_proxy_count':sum(v is not None for v in settlements.values()),'funding_proxy_missing':sum(v is None for v in settlements.values()),'results':results}
    args.output.mkdir(parents=True,exist_ok=True)
    (args.output/'summary.json').write_text(json.dumps(out,indent=2))
    print('EDGE_SUMMARY',json.dumps({'window':out['window'],'coverage':out['coverage'],'stats':out['stats'],'funding_proxy_missing':out['funding_proxy_missing'],'results':[{k:v for k,v in r.items() if k!='daily'} for r in results]}),flush=True)
if __name__=='__main__':main()
