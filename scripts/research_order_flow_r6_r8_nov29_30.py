"""R6 and R8 frozen OI expansion and retest daily comparison.
Original R6 signal and execution rules unchanged. Archived REST OI if adequate;
otherwise documented BTCUSD ticker oi[0] in contracts, primary lane only.
Ticker-based replay is a source-change diagnostic, not exact REST replication.
Missing funding uses inherited adverse cap, not actual charges.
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
VARIANTS=('OI_EXPANSION','OI_CVD','OI_RETEST','OI_AGGRESSIVE_VOLUME','OI_TRAILING','OI_PROTECTION','OI_VOLATILITY')
RULES.update({
 'OI_CVD':'Baseline plus current five-minute cumulative signed trade volume in direction of entry',
 'OI_RETEST':'Baseline sets fixed prior-range level; subsequent touch/cross of level, then later reclaim by 0.05% within five minutes of original setup; opposite baseline invalidates',
 'OI_AGGRESSIVE_VOLUME':'Baseline plus current window volume >=100 recorded trade-size units and directional imbalance >=30%',
 'OI_TRAILING':'Baseline entry; after +0.5% favorable executable quote move, trail by 0.5 percentage points of entry price',
 'OI_PROTECTION':'Baseline entry; after +1% favorable executable quote move, lock +0.15% gross move (not guaranteed net or fill)',
 'OI_VOLATILITY':'Baseline entry; initial risk equals prior five-minute sampled mid range divided by current mid, clipped to 0.25%-1%; target 3R; risk fixed at signal',
})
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
        self.trades=[];self.unresolved=[];self.rejects=0;self.gap_exits=0;self.last_quote=None;self.fallback=0;self.signal_risk=.005;self.pending_risk=.005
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
                    self.pos={'entry_ns':t,'side':d,'entry':p,'funding':0.,'funding_count':0,'funding_estimated_missing':0,'next_funding':(t//INTERVAL+1)*INTERVAL,'gap':False,'risk':self.pending_risk,'best_move':0.}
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
            stop=-q['risk']
            if self.n=='OI_TRAILING' and q['best_move']>=.005:stop=max(stop,q['best_move']-.005)
            if self.n=='OI_PROTECTION' and q['best_move']>=.01:stop=max(stop,.0015)
            if not self.pending:
                why='gap_recovery' if q['gap'] else 'stop' if move<=stop else 'target' if move>=q['risk']*self.rr else 'timeout' if t-q['entry_ns']>=self.h*3600*NS else 'scheduled_end' if t>=hi-60*NS else None
                if why:self.pending=(t+self.lat,-q['side'],why)
        elif signal and not self.pending and t>=self.cool and t<hi-300*NS and min(t%INTERVAL,INTERVAL-t%INTERVAL)>15*NS:
            self.pending_risk=self.signal_risk if self.n=='OI_VOLATILITY' else .005
            self.pending=(t+self.lat,signal,'entry')
    def finish(self,hi):
        if self.pos:
            self.unresolved.append(dict(self.pos,reason='no_executable_end_quote',end_ns=hi))
            self.pos=None
    def report(self):
        ds=collections.defaultdict(float);wins=0;gp=gl=0.
        for r in self.trades:
            ds[r['day']]+=r['net'];wins+=r['net']>0;gp+=max(0,r['net']);gl-=min(0,r['net'])
        return {'strategy':self.n,'signal_minutes':self.w,'hold_hours':self.h,'rr':self.rr,'latency_ms':self.lat/1e6,'slippage_points':self.slip,'depth_fraction':self.depth,'closed_trades':len(self.trades),'wins':wins,'closed_net_usd':round(gp-gl,6),'gross_usd':round(sum(r['gross'] for r in self.trades),6),'fees_usd':round(sum(r['fee'] for r in self.trades),6),'modeled_funding_usd':round(sum(r['funding'] for r in self.trades),6),'funding_events':sum(r['funding_count'] for r in self.trades),'missing_funding_adverse_cap_events':self.fallback,'pf':gp/gl if gl else None,'observed_dd_pct':100*self.dd,'gap_recovery_exits':self.gap_exits,'unresolved':len(self.unresolved),'rejected':self.rejects,'daily_closed_net':dict(ds),'complete_pnl':not self.unresolved}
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
    def __init__(self):self.setup=None
    def reset(self):self.setup=None
    def step(self,t,d,mid,high,low):
        # Never retest/reclaim on the setup evaluation or touch evaluation.
        if self.setup:
            direction,level,created,touched=self.setup
            if t-created>300*NS or (d and d!=direction):
                self.setup=None
            elif not touched and direction*(mid-level)<=0:
                self.setup=(direction,level,created,True)
                return 0
            elif touched and direction*(mid-level)>=level*.0005:
                self.setup=None
                return direction
            else:return 0
        if d:self.setup=(d,high if d==1 else low,t,False)
        return 0
def variants(rows,t,base,retest):
    old=[r for r in rows if t-600*NS<=r[0]<t-300*NS]
    cur=[r for r in rows if r[0]>=t-300*NS]
    out={n:0 for n in VARIANTS}
    if not old or not cur:return out,.005
    mid=cur[-1][1];high=max(r[1] for r in old);low=min(r[1] for r in old)
    vol=sum(r[3] for r in cur);cvd=sum(r[2] for r in cur)
    for n in ('OI_EXPANSION','OI_TRAILING','OI_PROTECTION','OI_VOLATILITY'):out[n]=base
    if base and base*cvd>0:out['OI_CVD']=base
    if base and vol>=100 and base*cvd/vol>=.3:out['OI_AGGRESSIVE_VOLUME']=base
    out['OI_RETEST']=retest.step(t,base,mid,high,low)
    return out,max(.0025,min(.01,(high-low)/mid))
def archived_oi(primary,rest,lo,hi):
    from research_order_flow_v2 import oi_events
    original=[(t,v) for t,k,v in oi_events(rest,lo,hi)]
    def audit(xs):
        times=[lo]+[t for t,v in xs]+[hi]
        return dict(n=len(xs),max_gap_seconds=max((b-a)/NS for a,b in zip(times,times[1:])),first_ns=xs[0][0] if xs else None,last_ns=xs[-1][0] if xs else None)
    ra=audit(original)
    if ra['n']>=100 and ra['max_gap_seconds']<=900:
        return original,'REST_ORIGINAL',ra,None
    ticker=[]
    for t,k,m in raw_events(primary,lo,hi):
        if k!='ws_raw' or m.get('type')!='ticker' or m.get('sy')!='BTCUSD':continue
        for x in m.get('d',[]):
            if x.get('s')!='BTCUSD':continue
            try:v=float(x['oi'][0])
            except (TypeError,ValueError,KeyError,IndexError):continue
            if math.isfinite(v) and v>0:ticker.append((t,v))
    return ticker,'WS_TICKER_OI_CONTRACTS',ra,audit(ticker)

def main():
    ap=argparse.ArgumentParser();ap.add_argument('--archive',type=Path,required=True);ap.add_argument('--start',required=True);ap.add_argument('--end',required=True);ap.add_argument('--output',type=Path,required=True);ap.add_argument('--window',type=int,choices=(5,),required=True);ap.add_argument('--cache',type=Path,required=True);args=ap.parse_args()
    lo,hi=stamp(args.start),stamp(args.end);w=args.window
    primary=files(args.archive,'delta',lo,hi);backup=files(args.archive,'delta_backup',lo,hi);rest=files(args.archive,'delta_rest',lo,hi)
    funding_source='archived_public_proxy'
    try:rates,rtimes,settlements,intervals=public_data(primary,backup,lo,hi)
    except RuntimeError as exc:
        if str(exc)!='missing public rate/index archive':raise
        rates,rtimes,settlements,intervals=[],[],{},{}
        funding_source='missing_public_rate_or_index_adverse_cap'
    observations,oi_source,rest_audit,ticker_audit=archived_oi(primary,rest,lo,hi)
    print('R6_OI_SOURCE',json.dumps(dict(source=oi_source,rest=rest_audit,ticker=ticker_audit)),flush=True)
    if not observations:raise RuntimeError('no verified BTCUSD OI observations; cannot backtest R6')
    cursor=0
    sims=[Sim(n,5,4,3,l,s,d,settlements) for n in ('OI_EXPANSION','OI_RETEST') for l,s,d in ((.25,0,1),(.5,2,.5),(1.,5,.25))]
    retest=Retest()
    rows=collections.deque();ois=collections.deque();stats=collections.Counter();counts=collections.Counter();coverage=collections.Counter();last=None;last_eval=None;bucket=[]
    def reset(t,reason):
        nonlocal last,last_eval,bucket
        for sim in sims:sim.gap(t,reason)
        rows.clear();retest.reset();last=last_eval=None;bucket=[];stats['boundaries']+=1
    for t,k,m in cache.events(args.cache,primary,backup,rest,lo,hi,stats):
        if k=='boundary':reset(t,m);continue
        while cursor<len(observations) and observations[cursor][0]<=t:
            ois.append(observations[cursor]);cursor+=1
        while len(ois)>1 and ois[1][0]<t-3600*NS:ois.popleft()
        if k=='oi':continue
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
            stats['evaluations']+=1
            if ois and t-ois[-1][0]<=900*NS:
                eligible=[x for x in ois if x[0]<=t-300*NS]
                if eligible and t-300*NS-eligible[-1][0]<=900*NS and ois[-1][0]>eligible[-1][0]:stats['oi_ready_evaluations']+=1
            i=bisect.bisect_right(rtimes,t)-1
            rate=rates[i][1] if i>=0 and t-rates[i][0]<=300*NS and rates[i][2]>t else None
            if (a[0][0]-b[0][0])/mid<=.0002:
                ready=stats['ready']
                base=signals(rows,ois,t,w,rate,stats)
                if stats['ready']>ready:
                    sig,risk=variants(rows,t,base['OI_EXPANSION'],retest)
                    for sim in sims:sim.signal_risk=risk
                else:retest.reset()
            else:retest.reset()
            for n,d in sig.items():
                if d:counts[n]+=1
        for sim in sims:
            if evaluate or sim.pos or sim.pending:sim.step(t,b,a,sig.get(sim.n,0) if evaluate else None,hi)
    for sim in sims:sim.finish(hi)
    if not stats['ready']:raise RuntimeError('no ready signal evaluations')
    if stats['oi_ready_evaluations']<.95*stats['evaluations']:raise RuntimeError('insufficient OI coverage: '+str(dict(stats)))
    args.output.mkdir(parents=True,exist_ok=True)
    result={'window':[args.start,args.end],'signal_minutes':w,'files':[len(primary),len(backup),len(rest)],'stats':dict(stats),'signals':dict(counts),'evaluations_by_day':dict(coverage),'funding_interval_observations':intervals,'settlement_proxies':{str(k):v for k,v in settlements.items()},'rules':RULES,'settings':{'capital_usd':100,'lot_btc':LOT,'fee_per_side':FEE,'stop_pct':.5,'target_pct':[1.5],'hold_hours':[4],'cooldown_seconds':300,'signal_interval_seconds':15,'funding':'last public projected rate and underlying index before 8h UTC settlement, missing data adverse 1% cap scenario; not actual settlements','gap':'cancel pending; carry open position; close after latency on first recovered book; unknown gap-path excursions; unresolved end reported','scope':'fixed two-candidate validation; no tuning; no OHLC signals'},'results':[s.report() for s in sims]}
    result['validation']={'selection_run':46159975693,'scope':'single fresh day; source change if ticker fallback; no parameter tuning','candidates':['OI_EXPANSION','OI_RETEST'],'scenarios':[(250,0,1),(500,2,.5),(1000,5,.25)]}
    result.update(oi_source=oi_source,rest_oi_audit=rest_audit,ticker_oi_audit=ticker_audit,funding_source=funding_source)
    for row,sim in zip(result['results'],sims):
        row['daily_closed_net']={d:row['daily_closed_net'].get(d,0.) for d in sorted(coverage)}
        row['win_rate_pct']=100*row['wins']/row['closed_trades'] if row['closed_trades'] else None
        row['net_before_funding_usd']=sum(t['gross']-t['fee'] for t in sim.trades)
        row['gap_exit_net']=round(sum(t['net'] for t in sim.trades if t['reason']=='gap_recovery'),6)
        row['positive_days']=sum(v>0 for v in row['daily_closed_net'].values())
        row['negative_days']=sum(v<0 for v in row['daily_closed_net'].values())
        row['flat_days']=sum(v==0 for v in row['daily_closed_net'].values())
    (args.output/'summary.json').write_text(json.dumps(result,indent=2))
    for i,s in enumerate(sims):
        (args.output/f'candidate_{i:03d}.json').write_text(json.dumps({'config':s.report(),'closed_trades':s.trades,'unresolved':s.unresolved}))
    print('ORDER_FLOW_SUMMARY',json.dumps(result),flush=True)
if __name__=='__main__':main()
