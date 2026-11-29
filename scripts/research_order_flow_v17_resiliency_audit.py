"""Round 17 descriptive liquidity resiliency audit.
Research motivation: Degryse et al. aggressive orders; Lo & Hall 2015;
Xu et al. 2017; Clapham et al. 2020.
Not an exact replication: L2 top-ten quotes and public fills in receive order,
no order IDs or causal trade-to-book linkage. No trades, no optimized thresholds.
"""
import argparse,collections,heapq,json,math,statistics
from pathlib import Path
import verified_replay_cache as cache
from research_order_flow_v2 import NS,files,stamp,day
from research_order_flow_v16_resiliency import inputs as old_inputs,NAMES as OLD_NAMES

HORIZONS=(1,5,10,20,60,300)
UPDATE_HORIZONS=(1,5,10,20,50)
def sign(x):return int(x>0)-int(x<0)
def snap(b,a):
    return ((b[0][0]+a[0][0])/2,b[0][0],a[0][0],b[0][1],a[0][1],sum(q for _,q in b),sum(q for _,q in a),tuple(b),tuple(a))
def spread(s):return (s[2]-s[1])/s[0]*1e4
def opposite(s,d,top10=True):return s[(6 if d==1 else 5) if top10 else (4 if d==1 else 3)]
def displaced(pre,post,d):
    # Number of earlier visible prices now behind the new best on the moved side.
    # Does not identify executions vs cancellations.
    return sum(p<post[2] for p,q in pre[8]) if d==1 else sum(p>post[1] for p,q in pre[7])
def observation(pre,post,d):
    return (d*(post[0]/pre[0]-1)*1e4,spread(pre),spread(post),opposite(post,d,False)/opposite(pre,d,False),opposite(post,d)/opposite(pre,d))
def quantiles(values):
    if not values:return {'n':0}
    v=sorted(values)
    def q(p):
        x=(len(v)-1)*p;i=int(x);f=x-i
        return v[i]*(1-f)+v[min(i+1,len(v)-1)]*f
    return {'n':len(v),'mean':sum(v)/len(v),'p10':q(.1),'p25':q(.25),'p50':q(.5),'p75':q(.75),'p90':q(.9),'p99':q(.99)}
def group(pre,post,sv,vol):
    if vol<=0 or sv==0:return None
    d=sign(sv)
    count=displaced(pre,post,d)
    # Disjoint observable quote-displacement categories, not verified market-order sweeps.
    return (('no_displacement' if count==0 else 'one_level' if count==1 else 'multiple_levels'),d,count)
class Response:
    def __init__(self):self.n=0;self.sums=[0.]*6;self.reverse=0;self.spread_back=0;self.depth_back=0
    def add(self,pre,post,now,d):
        vals=[d*(now[0]/post[0]-1)*1e4,d*(now[0]/pre[0]-1)*1e4,spread(now),opposite(now,d,False)/opposite(pre,d,False),opposite(now,d)/opposite(pre,d),spread(now)-spread(post)]
        self.n+=1
        for i,x in enumerate(vals):self.sums[i]+=x
        self.reverse+=vals[0]<0
        self.spread_back+=spread(now)<=spread(pre)+1e-9
        self.depth_back+=opposite(now,d)>=opposite(pre,d)
    def report(self,requested):
        names=('mean_post_signed_mid_bps','mean_pre_signed_mid_bps','mean_spread_bps','mean_l1_depth_ratio_pre','mean_l10_depth_ratio_pre','mean_spread_change_from_shock_bps')
        return dict(requested=requested,completed=self.n,censored=requested-self.n,**{k:x/self.n if self.n else None for k,x in zip(names,self.sums)},reversal_pct=100*self.reverse/self.n if self.n else None,spread_back_pct=100*self.spread_back/self.n if self.n else None,depth_back_pct=100*self.depth_back/self.n if self.n else None)
def main():
    p=argparse.ArgumentParser()
    for k in ('archive','cache','output'):p.add_argument('--'+k,type=Path,required=True)
    for k in ('start','end'):p.add_argument('--'+k,required=True)
    args=p.parse_args();lo,hi=stamp(args.start),stamp(args.end)
    paths=[files(args.archive,v,lo,hi) for v in ('delta','delta_backup','delta_rest')]
    stats=collections.Counter();coverage=collections.Counter();groups=collections.Counter();daily=collections.Counter()
    metrics=collections.defaultdict(list);funnel=collections.defaultdict(collections.Counter)
    old_active=set();old_entries=collections.Counter()
    requested=collections.Counter();responses=collections.defaultdict(Response)
    clock=[];updates=[];seq=0;quote_index=0
    rows=collections.deque(maxlen=42);anchor=anchor_t=last=prev=sample15=None;sv=vol=sv15=vol15=0.
    def reset():
        nonlocal anchor,anchor_t,last,prev,sample15,sv,vol,sv15,vol15,old_active
        stats['censored_clock_tasks']+=len(clock);stats['censored_update_tasks']+=len(updates)
        clock.clear();updates.clear();rows.clear();old_active=set()
        anchor=anchor_t=last=prev=sample15=None;sv=vol=sv15=vol15=0.
    for t,k,m in cache.events(args.cache,*paths,lo,hi,stats):
        if k=='boundary':reset();stats['boundaries']+=1;continue
        if k=='trade':
            if last is None:continue
            try:q=float(m['s']);d=1 if m['r']=='t' else -1 if m['r']=='m' else 0
            except (ValueError,TypeError,KeyError):stats['invalid_trade']+=1;continue
            if d and math.isfinite(q) and q>0:
                sv+=d*q;vol+=q;sv15+=d*q;vol15+=q;stats['valid_trade_prints']+=1
            continue
        if k!='book':continue
        if last is not None and t-last>5*NS:reset();stats['book_silences']+=1
        b,a=m.levels();now=snap(b,a);last=t
        if min(now[3:7])<=0 or now[2]<=now[1]:reset();stats['invalid_quote']+=1;continue
        if prev is None or now[1:5]!=prev[1:5]:quote_index+=1
        prev=now
        for queue,cur in ((clock,t),(updates,quote_index)):
            while queue and queue[0][0]<=cur:
                due,_,key,pre,post,d,st=heapq.heappop(queue)
                if queue is clock and t-due>5*NS:continue
                # Bound update-based labels by 300 seconds; no stale responses.
                if queue is updates and t-st>300*NS:continue
                responses[key].add(pre,post,now,d)
        if anchor is None:anchor=now;anchor_t=t;sv=vol=0.
        elif t-anchor_t>=NS:
            coverage[day(t)]+=1
            g=group(anchor,now,sv,vol)
            if g is not None:
                name,d,count=g;groups[name]+=1;daily[(day(t),name)]+=1
                vals=observation(anchor,now,d)
                for key,x in zip(('signed_impact_bps','spread_before_bps','spread_after_bps','opposing_l1_ratio','opposing_l10_ratio'),vals):
                    metrics[(name,key)].append(x)
                metrics[(name,'abs_tfi')].append(abs(sv)/vol)
                metrics[(name,'displaced_levels')].append(count)
                # All windows are fixed observation horizons, not trading holds.
                for kind,hs,queue,current in [('seconds',HORIZONS,clock,t),('best_quote_updates',UPDATE_HORIZONS,updates,quote_index)]:
                    for h in hs:
                        if (kind=='seconds' and t+h*NS>=hi) or (kind!='seconds' and t+300*NS>=hi):continue
                        key=(name,kind,h);requested[key]+=1;seq+=1
                        heapq.heappush(queue,(current+(h*NS if kind=='seconds' else h),seq,key,anchor,now,d,t))
            else:groups['no_signed_trade_flow']+=1
            anchor=now;anchor_t=t;sv=vol=0.
        # Reproduce R16's exact 15s sampling, spread filter and condition chain.
        if sample15 is None:sample15=t;sv15=vol15=0.;continue
        if t-sample15<15*NS:continue
        rows.append((t,now[0],0.,0.,sv15,vol15,now[5],now[6]))
        sample15=t;sv15=vol15=0.;stats['samples_15s']+=1
        if len(rows)<6 or spread(now)>2.:
            old_active=set();continue
        active=set(old_inputs(rows,[],t,b,a))
        for name,d in active-old_active:old_entries[name]+=1
        old_active=active
        r=list(rows)
        for w in (60,300):
            for h in (15,60):
                key=f'{w}s_{h}s';c=funnel[key];n=w//15;m=h//15
                if len(r)<n+m+1:continue
                z=r[-(n+m+1):];base,shock,end=z[0],z[n],z[-1]
                if end[0]-base[0]>(w+h+15)*NS:continue
                c['eligible']+=1
                v=sum(x[5] for x in z[1:n+1]);s=sum(x[4] for x in z[1:n+1])
                if not v:continue
                c['nonzero_volume']+=1
                share=s/v;d=sign(share)
                metrics[(key,'abs_tfi')].append(abs(share))
                if not d:continue
                impact=d*(shock[1]-base[1])/base[1]*1e4
                idx=7 if d==1 else 6
                initial=base[idx];depleted=shock[idx];latest=end[idx]
                if initial>0:
                    metrics[(key,'shock_depth_ratio')].append(depleted/initial)
                    metrics[(key,'response_depth_ratio')].append(latest/initial)
                metrics[(key,'signed_impact_bps')].append(impact)
                if abs(share)<.5:continue
                c['tfi_ge_50pct']+=1
                if impact<5.:continue
                c['impact_ge_5bps']+=1
                if initial<=0 or depleted>initial*.5:continue
                c['depth_loss_ge_50pct']+=1
                recovery=latest>=depleted+.5*(initial-depleted)
                rejection=d*(shock[1]-end[1])>=.5*d*(shock[1]-base[1])
                if recovery:c['replenishment']+=1
                if rejection:c['rejection']+=1
                ps=sum(x[4] for x in z[n+1:]);pv=sum(x[5] for x in z[n+1:])
                if recovery and rejection and pv>0 and d*ps>0:c['absorption']+=1
                if latest<=initial*.5 and d*(end[1]-shock[1])>0:c['vacuum']+=1
    out={'window':[args.start,args.end],'scope':'descriptive event study; no PnL, no new strategy, no causal linkage of individual orders','stats':dict(stats),'coverage':dict(coverage),'group_counts':dict(groups),'daily_groups':{f'{d}/{g}':n for (d,g),n in daily.items()},'round16_funnel':{k:dict(v) for k,v in funnel.items()},'round16_new_events':{k:old_entries[k] for k in OLD_NAMES},'distributions':[{ 'group':g,'metric':m,**quantiles(v)} for (g,m),v in sorted(metrics.items())],'responses':[{'group':g,'clock':kind,'horizon':h,**responses[g,kind,h].report(n)} for (g,kind,h),n in sorted(requested.items())]}
    args.output.mkdir(parents=True,exist_ok=True);(args.output/'summary.json').write_text(json.dumps(out,indent=2))
if __name__=='__main__':main()
