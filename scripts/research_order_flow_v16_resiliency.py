"""Round 16: displayed L2 depth shock and resiliency proxies.
Research motivation: Degryse et al. (2005), Lo and Hall (2015), order book resiliency.
Thresholds are fixed exploratory definitions, not replicated published profitable rules.
Top ten displayed levels only; no identification of individual orders or true liquidations.
Development data only; nonoverlapping forward observations per cell.
"""
import argparse,collections,heapq,json,math
from pathlib import Path
import verified_replay_cache as cache
from research_order_flow_v2 import NS,FEE,LOT,files,stamp,day,walk
from research_order_flow_v12_frozen_validation import public_data,INTERVAL,CAP

HORIZONS=(1,5,15,30,60,300,900,1800,3600)
SCENARIOS=((250,0,1.),(500,2,.5),(1000,5,.25))
WINDOWS=(60,300)
RESPONSES=(15,60)
FAMILIES=('REPLENISHMENT','PRICE_REJECTION','ABSORPTION','VACUUM')
NAMES=tuple(f'{k}_{w}S_RESPONSE_{r}S' for k in FAMILIES for w in WINDOWS for r in RESPONSES)
SHOCK_BPS=5.
FLOW_SHARE=.5
DEPTH_REMAIN=.5
RECOVERY=.5
# Relative to pre-shock top-ten displayed quantity, not a fixed-price depth band.
def snapshot(b,a):
    return sum(q for _,q in b),sum(q for _,q in a)
def opposed(row,d):
    return row[7] if d==1 else row[6]
def sign(v):return int(v>0)-int(v<0)
def ofi(prev,cur):
    pb,qb,pa,qa=prev;b,Q,a,A=cur
    return (Q if b>=pb else 0)-(qb if b<=pb else 0)-(A if a<=pa else 0)+(qa if a>=pa else 0)
def imbalance(b,a):return (b-a)/(b+a) if b+a>0 else 0.
def weighted_mid(b,qb,a,qa):return (a*qb+b*qa)/(qb+qa)
def inputs(rows,ois,t,b,a):
    out={};r=list(rows)
    for w in WINDOWS:
        for response in RESPONSES:
            n=w//15;m=response//15
            if len(r)<n+m+1:continue
            z=r[-(n+m+1):];base=z[0];shock=z[n];now=z[-1]
            if now[0]-base[0]>(w+response+15)*NS:continue
            v=sum(x[5] for x in z[1:n+1]);signed=sum(x[4] for x in z[1:n+1])
            if v<=0:continue
            share=signed/v;d=sign(share)
            if not d or abs(share)<FLOW_SHARE:continue
            move=d*(shock[1]-base[1])
            if move/base[1]*1e4<SHOCK_BPS:continue
            initial=opposed(base,d);depleted=opposed(shock,d);latest=opposed(now,d)
            if initial<=0 or depleted>initial*DEPTH_REMAIN:continue
            recovered=latest>=depleted+RECOVERY*(initial-depleted)
            rejected=d*(shock[1]-now[1])>=RECOVERY*move
            name=lambda k:f'{k}_{w}S_RESPONSE_{response}S'
            if recovered:out[name('REPLENISHMENT')]=-d
            if rejected:out[name('PRICE_REJECTION')]=-d
            post=z[n+1:];pv=sum(x[5] for x in post);ps=sum(x[4] for x in post)
            # Still-aggressive flow plus partial rejection and restored depth.
            if recovered and rejected and pv>0 and d*ps>0:out[name('ABSORPTION')]=-d
            # Opposing depth stays depleted while price continues.
            if latest<=initial*DEPTH_REMAIN and d*(now[1]-shock[1])>0:out[name('VACUUM')]=d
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
        rows.append((t,mid,flow,depth_sum/depth_n if depth_n else 0.,signed,volume,*snapshot(b,a)))
        sample=t;flow=volume=signed=depth_sum=0.;depth_n=0
        coverage[day(t)]+=1
        if len(rows)<6 or ap<=bp or (ap-bp)/mid>.0002:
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
    out={'window':[args.start,args.end],'scope':'development only; new signed events with per-cell nonoverlap, not portfolio trades','signal_names':NAMES,'fixed_thresholds':{'shock_move_bps':SHOCK_BPS,'absolute_flow_share':FLOW_SHARE,'depth_remaining_fraction':DEPTH_REMAIN,'recovery_fraction':RECOVERY,'windows_seconds':WINDOWS,'response_seconds':RESPONSES},'scenarios':SCENARIOS,'horizons':HORIZONS,'coverage':dict(coverage),'stats':dict(stats),'funding_proxy_count':sum(v is not None for v in settlements.values()),'funding_proxy_missing':sum(v is None for v in settlements.values()),'results':results}
    args.output.mkdir(parents=True,exist_ok=True)
    (args.output/'summary.json').write_text(json.dumps(out,indent=2))
    print('EDGE_SUMMARY',json.dumps({'window':out['window'],'coverage':out['coverage'],'stats':out['stats'],'funding_proxy_missing':out['funding_proxy_missing'],'results':[{k:v for k,v in r.items() if k!='daily'} for r in results]}),flush=True)
if __name__=='__main__':main()
