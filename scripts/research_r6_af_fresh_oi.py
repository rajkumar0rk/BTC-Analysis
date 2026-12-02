"""Predeclared R6 A-F, no parameter search. Recorded L2 is execution authority;
recorded one-second trade closes are independently checked against same-lane
raw prints and used as a secondary excursion diagnostic, never as fills.
A approximates old bot's 600s OI poll using causal ticker sampling; exact
historical bot REST request timestamps/values are not archived here.
"""
import argparse,bisect,collections,gzip,hashlib,json,math,struct
from pathlib import Path
import verified_replay_cache as cache
from research_order_flow_v2 import NS,LOT,FEE,day,files,raw_events,stamp,walk
from research_order_flow_r6_nov29 import INTERVAL,CAP,public_data

class VariantSim:
    def __init__(self,n,w,h,rr,lat,slip,depth,settlements):
        self.n=n;self.w=w;self.h=h;self.rr=rr;self.lat=int(lat*NS);self.slip=slip;self.depth=depth;self.settlements=settlements
        self.equity=100.;self.peak=100.;self.dd=0.;self.pos=None;self.pending=None;self.cool=0
        self.trades=[];self.unresolved=[];self.rejects=0;self.gap_exits=0;self.last_quote=None;self.fallback=0;self.signal_risk=.005;self.pending_risk=.005;self.block=None;self.entry_level=None;self.current_level=None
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
                if why=='stop' and self.n in ('D','F'):self.block=(q['side'],self.entry_level)
        if self.pos:
            q=self.pos;price=b[0][0] if q['side']==1 else a[0][0];move=q['side']*(price/q['entry']-1)
            eq=self.equity+q['side']*(price-q['entry'])*LOT-(q['entry']+price)*LOT*FEE+q['funding']
            self.peak=max(self.peak,eq);self.dd=max(self.dd,(self.peak-eq)/self.peak)
            q['best_move']=max(q['best_move'],move)
            stop=-q['risk']
            if self.n=='OI_TRAILING' and q['best_move']>=.005:stop=max(stop,q['best_move']-.005)
            if self.n=='E' and q['best_move']>=.0075:stop=max(stop,2*FEE/(1-q['side']*FEE))
            if not self.pending:
                why='gap_recovery' if q['gap'] else 'stop' if move<=stop else 'target' if move>=q['risk']*self.rr else 'timeout' if t-q['entry_ns']>=self.h*3600*NS else None
                if why:self.pending=(t+self.lat,-q['side'],why)
        elif signal and not self.pending and t>=self.cool and min(t%INTERVAL,INTERVAL-t%INTERVAL)>15*NS:
            self.pending_risk=self.signal_risk if self.n=='OI_VOLATILITY' else .005
            self.pending=(t+self.lat,signal,'entry');self.entry_level=self.current_level
    def finish(self,hi):
        if self.pos:
            self.unresolved.append(dict(self.pos,reason='no_executable_end_quote',end_ns=hi))
            self.pos=None
    def report(self):
        ds=collections.defaultdict(float);wins=0;gp=gl=0.
        for r in self.trades:
            ds[r['day']]+=r['net'];wins+=r['net']>0;gp+=max(0,r['net']);gl-=min(0,r['net'])
        return {'strategy':self.n,'signal_minutes':self.w,'hold_hours':self.h,'rr':self.rr,'latency_ms':self.lat/1e6,'slippage_points':self.slip,'depth_fraction':self.depth,'closed_trades':len(self.trades),'wins':wins,'closed_net_usd':round(gp-gl,6),'gross_usd':round(sum(r['gross'] for r in self.trades),6),'fees_usd':round(sum(r['fee'] for r in self.trades),6),'modeled_funding_usd':round(sum(r['funding'] for r in self.trades),6),'funding_events':sum(r['funding_count'] for r in self.trades),'missing_funding_adverse_cap_events':self.fallback,'pf':gp/gl if gl else None,'observed_dd_pct':100*self.dd,'gap_recovery_exits':self.gap_exits,'unresolved':len(self.unresolved),'rejected':self.rejects,'daily_closed_net':dict(ds),'complete_pnl':not self.unresolved}

def price_audit(root,venue,raw,lo,hi):
    series={};duplicates=0
    for p in sorted((root/('price1s_'+venue)).glob('*/*.price1s.bin.gz')):
        m=Path(str(p)+'.manifest.json')
        if not m.exists():continue
        a=json.loads(m.read_text())
        if a['end_epoch_s_exclusive']*NS<=lo or a['start_epoch_s']*NS>=hi:continue
        data=p.read_bytes()
        if hashlib.sha256(data).hexdigest()!=a['sha256'] or len(data)!=a['bytes']:raise ValueError('1s manifest mismatch')
        v=gzip.decompress(data);magic,start,scale=struct.unpack('<4sQI',v[:16])
        if magic!=b'DC1S' or start!=a['start_epoch_s'] or scale!=1000 or len(v)!=16+4*a['records']:raise ValueError('bad 1s header')
        for i,(value,) in enumerate(struct.iter_unpack('<I',v[16:])):
            sec=start+i
            if sec*NS<lo or (sec+1)*NS>hi:continue
            if sec in series:
                duplicates+=1
                if series[sec]!=value:raise ValueError('conflicting 1s seconds')
            series[sec]=value
    print_last={};oi=[]
    for t,k,m in raw_events(raw,lo,hi):
        if k!='ws_raw' or m.get('sy')!='BTCUSD':continue
        if m.get('type')=='trades' and t//NS in series:
            try:print_last[t//NS]=round(float(m['p'])*1000)
            except (KeyError,ValueError,TypeError):pass
        elif m.get('type')=='ticker':
            for x in m.get('d',[]):
                if x.get('s')!='BTCUSD':continue
                try:
                    v=float(x['oi'][0])
                    if math.isfinite(v) and v>0:oi.append((t,v))
                except (KeyError,IndexError,ValueError,TypeError):pass
    expected=(hi-lo)//NS
    report=dict(venue=venue,expected_seconds=expected,stored_seconds=len(series),nonzero_seconds=sum(v>0 for v in series.values()),zero_no_observed_trade=sum(v==0 for v in series.values()),duplicate_seconds=duplicates,raw_match=sum(v==print_last.get(t,0) for t,v in series.items()),raw_mismatch=sum(v!=print_last.get(t,0) for t,v in series.items()),ticker_oi_observations=len(oi))
    return report,series,oi

def sig(rows,ois,t,fresh):
    span=300*NS
    if not rows or not ois or rows[0][0]>t-2*span or t-2*span-rows[0][0]>30*NS:return 0,None,False
    old=[r for r in rows if t-2*span<=r[0]<t-span];cur=[r for r in rows if r[0]>=t-span]
    if min(len(old),len(cur))<17:return 0,None,False
    i=bisect.bisect_right(ois,(t-span,float('inf')))-1
    maxage=(15 if fresh else 900)*NS
    if i<0 or t-ois[-1][0]>maxage or t-span-ois[i][0]>maxage or ois[-1][0]<=ois[i][0]:return 0,None,False
    if ois[-1][1]/ois[i][1]-1<.005:return 0,None,True
    mid=cur[-1][1];high=max(x[1] for x in old)*1.0005;low=min(x[1] for x in old)*.9995
    return (1,high,True) if mid>=high else (-1,low,True) if mid<=low else (0,None,True)

def main():
    p=argparse.ArgumentParser()
    for k in ('archive','output','cache'):p.add_argument('--'+k,type=Path,required=True)
    p.add_argument('--start',required=True);p.add_argument('--end',required=True)
    a=p.parse_args();lo,hi=map(stamp,(a.start,a.end))
    primary,backup,rest=(files(a.archive,v,lo,hi) for v in ('delta','delta_backup','delta_rest'))
    if not primary:raise RuntimeError('no primary archive')
    one,series,oi=price_audit(a.archive,'delta',primary,lo,hi)
    two,_,_=price_audit(a.archive,'delta_backup',backup,lo,hi)
    print('R6_AF_1S',json.dumps([one,two]),flush=True)
    if not oi:raise RuntimeError('no primary ticker OI; do not substitute price for OI')
    try:_,_,settlements,_=public_data(primary,backup,lo,hi)
    except RuntimeError as e:
        if str(e)!='missing public rate/index archive':raise
        settlements={}
    # Scenario A: take first observed ticker after each 600-second interval;
    # not actual bot poll phase. All other variants use the same fresh ticker.
    sims=[VariantSim(n,5,4,3,l,s,d,settlements) for n in 'ABCDEF' for l,s,d in ((.25,0,1),(.5,2,.5),(1.,5,.25))]
    samples=collections.deque();fresh=[];slow=[];cursor=0;next_poll=lo;last=None;last_eval=None;previous=(0,None);stats=collections.Counter();coverage=collections.Counter();signals=collections.Counter()
    def reset(t,why):
        nonlocal last,last_eval,previous
        for sim in sims:sim.gap(t,why)
        samples.clear();last=last_eval=None;previous=(0,None);stats['boundaries']+=1
    for t,k,m in cache.events(a.cache,primary,backup,rest,lo,hi,stats):
        if k=='boundary':reset(t,m);continue
        if k!='book':continue
        if last is not None and t-last>5*NS:reset(t,'book_silence')
        last=t;b,c=m.levels();mid=(b[0][0]+c[0][0])/2
        while cursor<len(oi) and oi[cursor][0]<=t:
            ot,ov=oi[cursor];fresh.append((ot,ov))
            if ot>=next_poll:slow.append((ot,ov));next_poll=ot+600*NS
            cursor+=1
        # trim only old OI; retain last pre-cutoff observation
        if len(fresh)>1000:fresh=fresh[-500:]
        if len(slow)>30:slow=slow[-15:]
        evaluate=last_eval is None or t-last_eval>=15*NS
        if evaluate:
            last_eval=t;samples.append((t,mid));coverage[day(t)]+=1
            while len(samples)>1 and samples[1][0]<=t-600*NS:samples.popleft()
            sa,la,ra=sig(samples,slow,t,False);sb,lb,rb=sig(samples,fresh,t,True)
            stats['slow_ready']+=ra;stats['fresh_ready']+=rb;stats['eval']+=1
            if (c[0][0]-b[0][0])/mid>.0002:sa=sb=0
            prev,lev=previous
            sc=sb if sb and prev==sb and lev is not None and sb*(mid-lev)>=0 else 0
            previous=(sb,lb)
        for sim in sims:
            signal=None
            if evaluate:
                signal=sa if sim.n=='A' else sc if sim.n in ('C','F') else sb
                level=la if sim.n=='A' else lb
                # D/F: after SL, same side forbidden until later evaluation
                # returns inside original fixed breakout level AND raw fresh
                # signal no longer supports that side. Opposite side allowed.
                if sim.block is not None:
                    bd,bl=sim.block
                    if bl is not None and bd*(mid-bl)<0 and sb!=bd:sim.block=None
                    elif signal==bd:signal=0
                sim.current_level=level
                if signal:signals[sim.n]+=1
            if evaluate or sim.pos or sim.pending:sim.step(t,b,c,signal,hi)
    a.output.mkdir(parents=True,exist_ok=True);results=[]
    # Incomplete end positions are retained as unresolved, never forced closed.
    secs=sorted(t for t,v in series.items() if v)
    for sim in sims:
        sim.finish(hi);report=sim.report()
        report.update(net_before_funding_usd=sum(x['gross']-x['fee'] for x in sim.trades),
                      losses=sum(x['net']<0 for x in sim.trades),losses_before_funding=sum(x['gross']-x['fee']<0 for x in sim.trades),
                      exits=dict(collections.Counter(x['reason'] for x in sim.trades)))
        bfp=[x['gross']-x['fee'] for x in sim.trades];gl=-sum(min(0,x) for x in bfp)
        report['pf_before_funding']=sum(max(0,x) for x in bfp)/gl if gl else None
        for x in sim.trades:
            start=(x['entry_ns']+NS-1)//NS;end=x['exit_ns']//NS
            prices=[series[t]/1000 for t in secs[bisect.bisect_left(secs,start):bisect.bisect_left(secs,end)]]
            x['one_second_observed_trade_seconds']=len(prices)
            x['one_second_mfe_points']=max([0]+[x['side']*(p-x['entry']) for p in prices]) if prices else None
        report['trades_with_recorded_1s']=sum(x['one_second_mfe_points'] is not None for x in sim.trades)
        results.append(report)
        (a.output/f"{sim.n}-{sim.lat}.json").write_text(json.dumps(dict(report=report,trades=sim.trades,unresolved=sim.unresolved),indent=2))
        print('R6_AF_RESULT',json.dumps(report),flush=True)
    summary=dict(window=[a.start,a.end],stats=dict(stats),coverage_by_ist_day=dict(coverage),signals=dict(signals),one_second=[one,two],results=results,rules=dict(A='600s causal ticker sampling proxy for bot REST, original 900s staleness allowance',B='fresh WS OI both observations <=15s old',C='B + consecutive same-side signals and price outside first threshold',D='B + no same-side reentry after stop until neutral/opposite signal and return inside old threshold',E='B + fee-adjusted breakeven after 0.75% favorable executable quote',F='C + D',execution='verified quotes, 250/500/1000ms with 0/2/5 points and 100/50/25% visible depth; 4h hold, 0.5% SL, 1.5% TP, 5m cooldown',funding='archived public proxy when valid; missing adverse 1% notional per settlement; no actual funding',end='open positions unresolved, no forced closure'))
    (a.output/'summary.json').write_text(json.dumps(summary,indent=2))
    print('R6_AF_META',json.dumps({k:v for k,v in summary.items() if k!='results'}),flush=True)
if __name__=='__main__':main()
