"""Round 11 predeclared structural invalidation; no parameter search. Historical exploration only.
No OHLC signals. No live orders. Funding modeled from archived public quotes.
"""
import argparse, bisect, collections, heapq, json, math, statistics
from pathlib import Path
import verified_replay_cache as cache
from research_order_flow_v2 import NS, LOT, FEE, day, files, merged, stamp, raw_events, walk, side

NAMES=('AGGRESSIVE_BREAKOUT','FLOW_EXHAUSTION','OI_EXPANSION','LARGE_TRADE_MOMENTUM','FUNDING_OI_REVERSAL','LIQUIDITY_MIGRATION')
RULES={
 'AGGRESSIVE_BREAKOUT':'Current window signed trade imbalance >=30% and breaks prior equal-window mid range by 0.05%',
 'FLOW_EXHAUSTION':'Previous window trade imbalance >=50% and mid moves >=0.2% with flow, current window imbalance reverses >=20% and mid reverses >=0.1%',
 'OI_EXPANSION':'OI rises >=0.5% in window with 0.05% breakout beyond prior range',
 'LARGE_TRADE_MOMENTUM':'Trades at least 5x prior-window mean trade size; large-trade volume imbalance >=50%, at least 3 large prints and price moves >=0.1% in direction',
 'FUNDING_OI_REVERSAL':'Absolute public projected funding >=0.03%, OI declines >=0.5%, mid reverses >=0.1% against funding sign after prior move >=0.2% in funding direction',
 'LIQUIDITY_MIGRATION':'Top10 depth-weighted bid/ask centroid both move >=0.1% in same direction vs prior window mean, current normalized depth imbalance >=0.2 and mid moves >=0.1%',
}
# (holding hours, initial risk fraction, reward multiple, exit mode)
# All retest exit variants share the exact original 300s / 0.05% entry signal.
EXIT_CONFIGS={
 'OI_EXPANSION':(4,.005,3,'fixed'),
 'OI_RETEST':(4,.005,3,'fixed'),
 'RETEST_WIDER_STOP':(4,.0075,3,'fixed'),
 'RETEST_STRUCTURE':(4,.005,3,'structure'),
 'RETEST_WIDE_STRUCTURE':(4,.0075,3,'structure'),
}
VARIANTS=tuple(EXIT_CONFIGS)
RETEST_CONFIGS={'OI_RETEST':(300,.0005,False)}
def stop_level(mode,risk,best_move):
    stop=-risk
    if mode=='trail' and best_move>=.01:stop=max(stop,best_move-.005)
    if mode=='protect' and best_move>=.0125:stop=max(stop,.0015)
    return stop
for name,(hold,risk,rr,mode) in EXIT_CONFIGS.items():
    if name!='OI_EXPANSION':
        RULES[name]=f'Original retest; hold {hold}h, stop {risk*100:.3f}%, target {risk*rr*100:.3f}%; mode={mode}'
for n in ('RETEST_STRUCTURE','RETEST_WIDE_STRUCTURE'):
    RULES[n]+='; exit after two consecutive post-fill 15-second midquote evaluations strictly beyond the original retest level against position; hard stop and target unchanged'
def invalidation_count(side,mid,level,count):
    if level is None:raise ValueError('missing fixed retest level')
    return count+1 if side*(mid-level)<0 else 0
INTERVAL=28800*NS
CAP=.01
def public_events(paths,lo,hi):
    for t,k,m in raw_events(paths,lo,hi):
        if k!='ws_raw':continue
        typ=m.get('type')
        try:
            if typ=='funding_rate' and m.get('sy')=='BTCUSD':
                rate=float(m['fr'])/100.;due=int(m['nfr'])*1000;interval=int(m['fi'])
                if math.isfinite(rate) and abs(rate)<=CAP+1e-9 and due>=t-10*NS:
                    yield t,'rate',(rate,due,interval)
            elif typ=='spot_price' and m.get('sy')=='.DEXBTUSD':
                p=float(m['p'])
                if math.isfinite(p) and p>0:yield t,'index',p
        except (ValueError,TypeError,KeyError,OverflowError):continue
def public_data(primary,backup,lo,hi):
    rates=[];indexes=[];intervals=collections.Counter()
    for t,k,v in heapq.merge(public_events(primary,lo,hi),public_events(backup,lo,hi),key=lambda r:r[0]):
        if k=='rate':rates.append((t,*v));intervals[v[2]]+=1
        else:indexes.append((t,v))
    # Every observed interval must agree with the documented BTC schedule.
    if any(x!=28800 for x in intervals):raise RuntimeError('historical funding interval differs from 8h: '+str(intervals))
    if not rates or not indexes:raise RuntimeError('missing public rate/index archive')
    times=[r[0] for r in rates];it=[r[0] for r in indexes]
    settlements={}
    for due in range((lo//INTERVAL+1)*INTERVAL,hi+1,INTERVAL):
        i=bisect.bisect_left(times,due)-1;j=bisect.bisect_left(it,due)-1
        row=rates[i] if i>=0 else None;idx=indexes[j] if j>=0 else None
        # Last published projected rate targeting exactly this settlement; causal only.
        valid=row is not None and row[2]==due and due-row[0]<=300*NS and idx is not None and due-idx[0]<=300*NS
        settlements[due]=(row[1],idx[1]) if valid else None
    return rates,times,settlements,dict(intervals)

class Sim:
    def __init__(self,n,w,h,rr,lat,slip,depth,settlements):
        self.n=n;self.w=w;self.h=h;self.rr=rr;self.lat=int(lat*NS);self.slip=slip;self.depth=depth;self.settlements=settlements
        self.equity=100.;self.peak=100.;self.dd=0.;self.pos=None;self.pending=None;self.cool=0
        self.trades=[];self.unresolved=[];self.rejects=0;self.gap_exits=0;self.last_quote=None;self.fallback=0;self.signal_risk=.005;self.pending_risk=EXIT_CONFIGS[n][1];self.mode=EXIT_CONFIGS[n][3];self.signal_level=None;self.pending_level=None
    def gap(self,t,reason):
        self.pending=None
        if self.pos:self.pos['gap']=True;self.pos['gap_reason']=reason
        self.cool=t+300*NS
    def fill(self,d,b,a):return walk(a if d==1 else b,d*self.slip,self.depth)
    def funding(self,t,mid):
        if not self.pos:return
        p=self.pos
        while p['next_funding']<=t:
            due=p['next_funding'];data=self.settlements.get(due)
            if data is None:
                # Conservative adverse-cap scenario, not measured settlement.
                amount=-LOT*max(mid,p['entry'])*CAP
                self.fallback+=1;p['funding_estimated_missing']+=1
            else:
                rate,index=data;amount=-p['side']*LOT*index*rate
            p['funding']+=amount;p['funding_count']+=1;p['next_funding']+=INTERVAL
    def step(self,t,b,a,signal,hi):
        mid=(b[0][0]+a[0][0])/2
        if self.pos:
            self.funding(t,mid)
            if self.pos['gap'] and self.pending is None:self.pending=(t+self.lat,-self.pos['side'],'gap_recovery')
        if self.pending and t>=self.pending[0]:
            _,d,why=self.pending;self.pending=None;p=self.fill(d,b,a)
            if p is None:
                self.rejects+=1
                if self.pos:self.pending=(t+self.lat,d,why)
            elif why=='entry':
                if p*LOT*(1+FEE)<=self.equity:
                    self.pos={'entry_ns':t,'side':d,'entry':p,'funding':0.,'funding_count':0,'funding_estimated_missing':0,'next_funding':(t//INTERVAL+1)*INTERVAL,'gap':False,'risk':self.pending_risk,'best_move':0.,'retest_level':self.pending_level,'invalid_count':0}
                else:self.rejects+=1;self.cool=t+300*NS
            elif self.pos:
                q=self.pos;gross=q['side']*(p-q['entry'])*LOT;fee=(q['entry']+p)*LOT*FEE;net=gross-fee+q['funding']
                self.equity+=net;self.peak=max(self.peak,self.equity);self.dd=max(self.dd,(self.peak-self.equity)/self.peak)
                if q['gap']:self.gap_exits+=1
                self.trades.append(dict(q,exit_ns=t,exit=p,day=day(t),gross=gross,fee=fee,net=net,reason=why))
                self.pos=None;self.cool=t+300*NS
        if self.pos:
            q=self.pos;price=b[0][0] if q['side']==1 else a[0][0];move=q['side']*(price/q['entry']-1)
            eq=self.equity+q['side']*(price-q['entry'])*LOT-(q['entry']+price)*LOT*FEE+q['funding']
            self.peak=max(self.peak,eq);self.dd=max(self.dd,(self.peak-eq)/self.peak)
            q['best_move']=max(q['best_move'],move)
            stop=stop_level(self.mode,q['risk'],q['best_move'])
            if self.mode=='structure' and signal is not None and t>q['entry_ns'] and not q['gap']:
                q['invalid_count']=invalidation_count(q['side'],mid,q['retest_level'],q['invalid_count'])
            if not self.pending:
                why='gap_recovery' if q['gap'] else 'stop' if move<=stop else 'target' if move>=q['risk']*self.rr else 'structural_invalidation' if self.mode=='structure' and q['invalid_count']>=2 else 'timeout' if t-q['entry_ns']>=self.h*3600*NS else 'scheduled_end' if t>=hi-60*NS else None
                if why:self.pending=(t+self.lat,-q['side'],why)
        elif signal and not self.pending and t>=self.cool and t<hi-300*NS and min(t%INTERVAL,INTERVAL-t%INTERVAL)>15*NS:
            self.pending_risk=EXIT_CONFIGS[self.n][1]
            self.pending_level=self.signal_level
            if self.mode=='structure' and self.pending_level is None:raise ValueError('missing retest level at entry signal')
            self.pending=(t+self.lat,signal,'entry')
    def finish(self,hi):
        if self.pos:
            self.unresolved.append(dict(self.pos,reason='no_executable_end_quote',end_ns=hi))
            self.pos=None
    def report(self):
        ds=collections.defaultdict(float);wins=0;gp=gl=0.
        for r in self.trades:
            ds[r['day']]+=r['net'];wins+=r['net']>0;gp+=max(0,r['net']);gl-=min(0,r['net'])
        return {'strategy':self.n,'signal_minutes':self.w,'hold_hours':self.h,'rr':self.rr,'stop_pct':EXIT_CONFIGS[self.n][1]*100,'target_pct':EXIT_CONFIGS[self.n][1]*self.rr*100,'exit_mode':self.mode,'latency_ms':self.lat/1e6,'slippage_points':self.slip,'depth_fraction':self.depth,'closed_trades':len(self.trades),'wins':wins,'closed_net_usd':round(gp-gl,6),'gross_usd':round(sum(r['gross'] for r in self.trades),6),'fees_usd':round(sum(r['fee'] for r in self.trades),6),'modeled_funding_usd':round(sum(r['funding'] for r in self.trades),6),'funding_events':sum(r['funding_count'] for r in self.trades),'missing_funding_adverse_cap_events':self.fallback,'pf':gp/gl if gl else None,'observed_dd_pct':100*self.dd,'gap_recovery_exits':self.gap_exits,'unresolved':len(self.unresolved),'rejected':self.rejects,'daily_closed_net':dict(ds),'complete_pnl':not self.unresolved}
def signals(rows,ois,t,w,rate,stats):
    out={n:0 for n in NAMES};span=w*60*NS
    if not rows or rows[0][0]>t-2*span or t-2*span-rows[0][0]>30*NS:return out
    old=[r for r in rows if t-2*span<=r[0]<t-span]
    cur=[r for r in rows if r[0]>=t-span]
    if min(len(old),len(cur))<int(w*60/15*.85):return out
    stats['ready']+=1
    mid=cur[-1][1];oldmid=old[0][1];base=cur[0][1];r=mid/base-1;prev=base/oldmid-1
    high=max(x[1] for x in old);low=min(x[1] for x in old)
    breakout=1 if mid>=high*1.0005 else -1 if mid<=low*.9995 else 0
    vol=sum(x[3] for x in cur);vold=sum(x[3] for x in old);nold=sum(x[4] for x in old)
    f=sum(x[2] for x in cur)/vol if vol else 0.;f0=sum(x[2] for x in old)/vold if vold else 0.
    if vol>=100 and breakout and breakout*f>=.3:out[NAMES[0]]=breakout
    d=side(f0,.5)
    if vold>=100 and vol>=100 and d and d*prev>=.002 and d*f<=-.2 and d*r<=-.001:out[NAMES[1]]=-d
    oi_change=None
    if ois and t-ois[-1][0]<=900*NS:
        eligible=[x for x in ois if x[0]<=t-span]
        if eligible and t-span-eligible[-1][0]<=900*NS and ois[-1][0]>eligible[-1][0]:
            oi_change=ois[-1][1]/eligible[-1][1]-1
    if oi_change is not None and oi_change>=.005 and breakout:out[NAMES[2]]=breakout
    if nold>=10 and vold>0:
        cutoff=5*vold/nold
        big=[(d,q) for row in cur for d,q in row[8] if q>=cutoff]
        if len(big)>=3:
            bigvol=sum(q for _,q in big);bf=sum(d*q for d,q in big)/bigvol
            d=side(bf,.5)
            if d and d*r>=.001:out[NAMES[3]]=d
    if rate is not None and oi_change is not None and oi_change<=-.005:
        d=side(rate,.0003)
        if d and d*prev>=.002 and d*r<=-.001:out[NAMES[4]]=-d
    ob=statistics.mean(x[5] for x in old);oa=statistics.mean(x[6] for x in old)
    cb=statistics.mean(x[5] for x in cur);ca=statistics.mean(x[6] for x in cur)
    imbalance=statistics.mean(x[7] for x in cur)
    if cb/ob-1>=.001 and ca/oa-1>=.001 and imbalance>=.2 and r>=.001:out[NAMES[5]]=1
    elif cb/ob-1<=-.001 and ca/oa-1<=-.001 and imbalance<=-.2 and r<=-.001:out[NAMES[5]]=-1
    return out
class Retest:
    def __init__(self,expiry=300,buffer=.0005):self.setup=None;self.expiry=expiry;self.buffer=buffer;self.reclaim_level=None
    def reset(self):self.setup=None;self.reclaim_level=None
    def step(self,t,d,mid,high,low):
        self.reclaim_level=None
        # Never retest/reclaim on the setup evaluation or touch evaluation.
        if self.setup:
            direction,level,created,touched=self.setup
            if t-created>self.expiry*NS or (d and d!=direction):
                self.setup=None
            elif not touched and direction*(mid-level)<=0:
                self.setup=(direction,level,created,True)
                return 0
            elif touched and direction*(mid-level)>=level*self.buffer:
                self.setup=None
                self.reclaim_level=level
                return direction
            else:return 0
        if d:self.setup=(d,high if d==1 else low,t,False)
        return 0
def variants(rows,t,base,retests):
    old=[r for r in rows if t-600*NS<=r[0]<t-300*NS]
    cur=[r for r in rows if r[0]>=t-300*NS]
    out={n:0 for n in VARIANTS}
    if not old or not cur:return out,.005
    mid=cur[-1][1];high=max(r[1] for r in old);low=min(r[1] for r in old)
    cvd=sum(r[2] for r in cur)
    out['OI_EXPANSION']=base
    for n,machine in retests.items():
        direction=machine.step(t,base,mid,high,low)
        out[n]=direction
        for name in VARIANTS:
            if name.startswith('RETEST_'):out[name]=direction
    return out,.005
def main():
    ap=argparse.ArgumentParser();ap.add_argument('--archive',type=Path,required=True);ap.add_argument('--start',required=True);ap.add_argument('--end',required=True);ap.add_argument('--output',type=Path,required=True);ap.add_argument('--window',type=int,choices=(5,),required=True);ap.add_argument('--cache',type=Path,required=True);args=ap.parse_args()
    lo,hi=stamp(args.start),stamp(args.end);w=args.window
    primary=files(args.archive,'delta',lo,hi);backup=files(args.archive,'delta_backup',lo,hi);rest=files(args.archive,'delta_rest',lo,hi)
    rates,rtimes,settlements,intervals=public_data(primary,backup,lo,hi)
    sims=[Sim(n,5,EXIT_CONFIGS[n][0],EXIT_CONFIGS[n][2],l,s,d,settlements) for n in VARIANTS for l,s,d in ((.25,0,1),(.5,2,.5),(1.,5,.25))]
    retests={n:Retest(expiry,buffer) for n,(expiry,buffer,_) in RETEST_CONFIGS.items()}
    rows=collections.deque();ois=collections.deque();stats=collections.Counter();counts=collections.Counter();coverage=collections.Counter();last=None;last_eval=None;bucket=[]
    def reset_retests():
        for machine in retests.values():machine.reset()
    def reset(t,reason):
        nonlocal last,last_eval,bucket
        for sim in sims:sim.gap(t,reason)
        rows.clear();reset_retests();last=last_eval=None;bucket=[];stats['boundaries']+=1
    for t,k,m in cache.events(args.cache,primary,backup,rest,lo,hi,stats):
        if k=='boundary':reset(t,m);continue
        if k=='oi':
            ois.append((t,m))
            while len(ois)>1 and ois[1][0]<t-3600*NS:ois.popleft()
            continue
        if k=='trade':
            if last is None:continue
            try:q=float(m['s']);d=1 if m['r']=='t' else -1 if m['r']=='m' else 0
            except (ValueError,TypeError,KeyError):continue
            if d and math.isfinite(q) and q>0:bucket.append((d,q))
            continue
        if k!='book':continue
        if last is not None and t-last>5*NS:reset(t,'book_silence')
        last=t
        b,a=m.levels()
        evaluate=last_eval is None or t-last_eval>=15*NS;sig={}
        if evaluate:
            coverage[day(t)]+=1
            last_eval=t;mid=(b[0][0]+a[0][0])/2;bd=sum(q for _,q in b);ad=sum(q for _,q in a)
            rows.append((t,mid,sum(d*q for d,q in bucket),sum(q for _,q in bucket),len(bucket),sum(p*q for p,q in b)/bd,sum(p*q for p,q in a)/ad,(bd-ad)/(bd+ad),bucket))
            bucket=[]
            while len(rows)>1 and rows[1][0]<=t-2*w*60*NS:rows.popleft()
            i=bisect.bisect_right(rtimes,t)-1
            rate=rates[i][1] if i>=0 and t-rates[i][0]<=300*NS and rates[i][2]>t else None
            if (a[0][0]-b[0][0])/mid<=.0002:
                ready=stats['ready']
                base=signals(rows,ois,t,w,rate,stats)
                if stats['ready']>ready:
                    sig,risk=variants(rows,t,base['OI_EXPANSION'],retests)
                    for sim in sims:
                        sim.signal_risk=risk
                        sim.signal_level=retests['OI_RETEST'].reclaim_level if sim.n!='OI_EXPANSION' else None
                else:reset_retests()
            else:reset_retests()
            for n,d in sig.items():
                if d:counts[n]+=1
        for sim in sims:
            if evaluate or sim.pos or sim.pending:sim.step(t,b,a,sig.get(sim.n,0) if evaluate else None,hi)
    for sim in sims:sim.finish(hi)
    if not stats['ready']:raise RuntimeError('no ready signal evaluations')
    args.output.mkdir(parents=True,exist_ok=True)
    result={'window':[args.start,args.end],'signal_minutes':w,'files':[len(primary),len(backup),len(rest)],'stats':dict(stats),'signals':dict(counts),'evaluations_by_day':dict(coverage),'funding_interval_observations':intervals,'settlement_proxies':{str(k):v for k,v in settlements.items()},'rules':RULES,'settings':{'capital_usd':100,'lot_btc':LOT,'fee_per_side':FEE,'stop_pct':[.5,.75],'target_pct':[1.5,2.25],'hold_hours':[4],'cooldown_seconds':300,'signal_interval_seconds':15,'funding':'last public projected rate and underlying index before 8h UTC settlement, missing data adverse 1% cap scenario; not actual settlements','gap':'cancel pending; carry open position; close after latency on first recovered book; unknown gap-path excursions; unresolved end reported','scope':'historical structural exit hypothesis only; no holdout; future validation untouched; no OHLC signals'},'results':[s.report() for s in sims]}
    result['validation']={'selection_run':46161463942,'scope':'historical exploratory comparison only','candidates':list(VARIANTS),'retest_configs':RETEST_CONFIGS,'exit_configs':EXIT_CONFIGS,'scenarios':[(250,0,1),(500,2,.5),(1000,5,.25)]}
    for row,sim in zip(result['results'],sims):
        row['daily_closed_net']={d:row['daily_closed_net'].get(d,0.) for d in sorted(coverage)}
        row['win_rate_pct']=100*row['wins']/row['closed_trades'] if row['closed_trades'] else None
        row['structural_exits']=sum(t['reason']=='structural_invalidation' for t in sim.trades)
        row['exit_reason_counts']=dict(collections.Counter(t['reason'] for t in sim.trades))
        row['sum_net_r']=sum(t['net']/(t['entry']*LOT*t['risk']) for t in sim.trades)
        row['equal_nominal_risk_scaled_net_usd']=round(row['closed_net_usd']*.005/EXIT_CONFIGS[sim.n][1],6)
        row['risk_scaling_note']='Analytical linear PnL comparison only; not a fractional lot execution simulation'
        row['gap_exit_net']=round(sum(t['net'] for t in sim.trades if t['reason']=='gap_recovery'),6)
        row['positive_days']=sum(v>0 for v in row['daily_closed_net'].values())
        row['negative_days']=sum(v<0 for v in row['daily_closed_net'].values())
        row['flat_days']=sum(v==0 for v in row['daily_closed_net'].values())
    (args.output/'summary.json').write_text(json.dumps(result,indent=2))
    for i,s in enumerate(sims):
        (args.output/f'candidate_{i:03d}.json').write_text(json.dumps({'config':s.report(),'closed_trades':s.trades,'unresolved':s.unresolved}))
    print('ORDER_FLOW_SUMMARY',json.dumps(result),flush=True)
if __name__=='__main__':main()
