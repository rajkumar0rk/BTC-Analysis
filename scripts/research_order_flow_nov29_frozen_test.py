"""Frozen R19 and R23 evaluation on November 29 IST.
No parameter changes. Prior 25h15m replay is warm-up only; new $100 accounts
start at midnight. Use archived public funding proxies where available,
otherwise inherited adverse 1% funding stress; report pre-funding P&L separately.
No live orders; one-day diagnostic only, not completed independent validation.
"""
import argparse,collections,json,math,statistics
from pathlib import Path
import verified_replay_cache as cache
from research_order_flow_v2 import NS,FEE,LOT,files,stamp,day,walk
from research_order_flow_v12_frozen_validation import public_data,INTERVAL,CAP
from research_order_flow_v18_persistent_impact import features,SCENARIOS,ofi

HOLD=3600*NS
STOP=.005
START=100.
LOOKBACK=86400*NS
SAMPLE_INTERVAL=300*NS
MIN_HISTORY=144
REGIMES=('FROZEN_HOLD','WARM_BASELINE','LOW','MIDDLE','HIGH')
def classify(value,history,t,start):
    while history and history[0][0]<t-LOOKBACK:history.popleft()
    if t-start<LOOKBACK or len(history)<MIN_HISTORY:return None,None
    assert history[-1][0]<t
    rank=sum((1. if v<value else .5 if v==value else 0.) for _,v in history)/len(history)
    return ('LOW' if rank<1/3 else 'MIDDLE' if rank<2/3 else 'HIGH'),rank

def direction(rows):
    f=features(rows,300)
    return -f[0] if f is not None and f[1:]==(0,'ALIGNED_LARGE') else 0

# All features computed at signal time, before the entry latency.
def signal_features(rows,b,a,t,signal):
    r=list(rows)[-261:]
    assert len(r)==261 and r[-1][0]==t and signal in (-1,1)
    d=-signal
    current=r[-20:]
    prior=[r[20*i:20*(i+1)+1] for i in range(12)]
    def rv(z):
        return math.sqrt(sum(math.log(y[1]/x[1])**2 for x,y in zip(z,z[1:])))*1e4
    def volume(z):return sum(x[5] for x in z[1:])
    impact=d*(r[-1][1]/r[-21][1]-1)*1e4
    past=[abs(z[-1][1]/z[0][1]-1)*1e4 for z in prior]
    past_rv=statistics.mean(rv(z) for z in prior)
    past_volume=statistics.mean(volume(z) for z in prior)
    v=sum(x[5] for x in current)
    q=sorted(past)[math.ceil(.8*len(past))-1]
    bp,bq=b[0];ap,aq=a[0]
    mid=(bp+ap)/2
    return dict(signal_ns=t,impact_bps=impact,impact_over_p80=impact/q if q>0 else None,prior_mean_5m_rv_bps=past_rv,current_5m_rv_bps=rv(r[-21:]),impact_over_prior_rv=impact/past_rv if past_rv>0 else None,volume_ratio=v/past_volume if past_volume>0 else None,absolute_tfi=abs(sum(x[4] for x in current))/v if v>0 else None,spread_bps=(ap-bp)/mid*1e4,top10_depth=sum(q for _,q in b)+sum(q for _,q in a),prior_60m_flow_aligned_bps=d*(r[-21][1]/r[0][1]-1)*1e4)

class Portfolio:
    def __init__(self,scenario,stop,settlements,regime):
        self.regime=regime
        l,self.slip,self.depth=scenario;self.lat=l*1000000;self.stop=stop;self.settlements=settlements
        self.cash=START;self.peak=START;self.dd=0.;self.pos=None;self.pending=None;self.next_allowed=0
        self.trades=[];self.count=collections.Counter();self.last=None;self.daily=collections.defaultdict(float)
    def fill(self,d,b,a):return walk(a if d==1 else b,d*self.slip,self.depth)
    def mark(self,eq):
        self.peak=max(self.peak,eq);self.dd=max(self.dd,(self.peak-eq)/self.peak)
    def gap(self):
        if self.pending and self.pending[2]=='entry':
            self.count['gap_cancelled_entries']+=1
        self.pending=None
        if self.pos:self.pos['gap']=True
    def funding(self,t,mid):
        q=self.pos
        if q is None:return
        while q['next_funding']<=t:
            due=q['next_funding'];v=self.settlements.get(due)
            if v is None:
                q['funding']-=LOT*max(mid,q['entry'])*CAP;self.count['missing_funding']+=1
            else:rate,index=v;q['funding']-=q['side']*LOT*index*rate
            self.count['funding_events']+=1;q['next_funding']+=INTERVAL
    def step(self,t,b,a,signal,hi,feature=None):
        mid=(b[0][0]+a[0][0])/2;self.last=(t,b[0][0],a[0][0])
        self.funding(t,mid)
        if self.pos and self.pos['gap'] and self.pending is None:
            self.pending=(t+self.lat,-self.pos['side'],'gap_recovery')
        if self.pending and t>=self.pending[0]:
            due,d,why=self.pending;self.pending=None
            if why=='entry' and t-due>5*NS:
                self.count['entry_expired']+=1
            else:
                p=self.fill(d,b,a)
                if p is None:
                    self.count['unfilled_'+why]+=1
                    if self.pos:self.pending=(t+self.lat,d,why)
                elif why=='entry':
                    if p*LOT*(1+FEE)<=self.cash:
                        self.pos={'entry_ns':t,'side':d,'entry':p,'funding':0.,'next_funding':(t//INTERVAL+1)*INTERVAL,'gap':False,'mfe':0.,'mae':0.}
                        self.pos['pre_entry_features']=self.pending_features
                        self.count['entries']+=1
                    else:self.count['insufficient_cash']+=1
                elif self.pos:
                    q=self.pos;gross=q['side']*(p-q['entry'])*LOT;fee=(q['entry']+p)*LOT*FEE;net=gross-fee+q['funding']
                    self.cash+=net;self.mark(self.cash);self.daily[day(t)]+=net
                    self.trades.append(dict(q,exit_ns=t,exit=p,reason=why,gross=gross,fee=fee,net=net,equity=self.cash))
                    self.count['exit_'+why]+=1;self.pos=None
        if self.pos:
            q=self.pos;price=b[0][0] if q['side']==1 else a[0][0]
            move=q['side']*(price/q['entry']-1)
            q['mfe']=max(q['mfe'],move);q['mae']=min(q['mae'],move)
            # Observed best quote less scenario slippage; fees for both legs.
            px=price-q['side']*self.slip
            self.mark(self.cash+q['side']*(px-q['entry'])*LOT-(px+q['entry'])*LOT*FEE+q['funding'])
            if not self.pending:
                why='gap_recovery' if q['gap'] else 'stop' if self.stop is not None and move<=-self.stop else 'timeout' if t>=q['entry_ns']+HOLD else None
                if why:
                    due=q['entry_ns']+HOLD+self.lat if why=='timeout' else t+self.lat
                    self.pending=(due,-q['side'],why)
        # Identical R18 per-cell scheduled observation cooldown. A gap recovery or
        # stop cannot allow an earlier entry; even rejected signals consume schedule.
        if signal and t>=self.next_allowed and t+HOLD+2*self.lat+10*NS<hi:
            self.next_allowed=t+HOLD+15*NS;self.count['scheduled_signals']+=1
            if self.pos or self.pending:self.count['busy_skips']+=1
            elif self.regime!='FROZEN_HOLD' and (feature['regime'] is None or (self.regime!='WARM_BASELINE' and feature['regime']!=self.regime)):
                self.count['regime_skips']+=1
            else:
                self.pending_features=feature
                self.pending=(t+self.lat,signal,'entry')
    def report(self):
        n=len(self.trades);win=sum(r['net']>0 for r in self.trades);loss=sum(r['net']<0 for r in self.trades)
        gp=sum(max(0,r['net']) for r in self.trades);gl=-sum(min(0,r['net']) for r in self.trades)
        return dict(strategy=self.regime,stop_pct=None if self.stop is None else self.stop*100,latency_ms=self.lat/1e6,slippage_points=self.slip,depth_fraction=self.depth,starting_cash=START,ending_closed_equity=self.cash,closed_trades=n,wins=win,losses=loss,breakeven=n-win-loss,net_usd=self.cash-START,gross_usd=sum(r['gross'] for r in self.trades),fees_usd=sum(r['fee'] for r in self.trades),modeled_funding_usd=sum(r['funding'] for r in self.trades),profit_factor=gp/gl if gl else None,max_observed_dd_pct=self.dd*100,mean_mfe_pct=100*sum(r['mfe'] for r in self.trades)/n if n else None,mean_mae_pct=100*sum(r['mae'] for r in self.trades)/n if n else None,daily_closed_net=dict(self.daily),counts=dict(self.count),unresolved_position=self.pos,unresolved_pending=self.pending,complete_pnl=self.pos is None)
def main():
    p=argparse.ArgumentParser()
    for key in ('archive','cache','output'):p.add_argument('--'+key,type=Path,required=True)
    for key in ('start','end'):p.add_argument('--'+key,required=True)
    p.add_argument('--eval-start',required=True)
    args=p.parse_args();lo,hi=stamp(args.start),stamp(args.end);evaluation=stamp(args.eval_start)
    assert lo+LOOKBACK<evaluation<hi
    primary,backup,rest=(files(args.archive,v,lo,hi) for v in ('delta','delta_backup','delta_rest'))
    funding_source='archived_public_proxy'
    try:_,_,settlements,_=public_data(primary,backup,lo,hi)
    except RuntimeError as exc:
        if str(exc)!='missing public rate/index archive':raise
        settlements={};funding_source='missing_public_rate_or_index_adverse_cap'
    sims=[Portfolio(sc,None,settlements,regime) for regime in ('FROZEN_HOLD','MIDDLE') for sc in SCENARIOS]
    history=collections.deque();next_history=lo;regime_counts=collections.Counter()
    stats=collections.Counter();coverage=collections.Counter();rows=collections.deque(maxlen=781)
    prev=last=sample=None;flow=volume=signed=depth_sum=0.;depth_n=0
    def reset():
        nonlocal prev,last,sample,flow,volume,signed,depth_sum,depth_n
        for sim in sims:sim.gap()
        rows.clear();prev=last=sample=None;flow=volume=signed=depth_sum=0.;depth_n=0
    for t,k,m in cache.events(args.cache,primary,backup,rest,lo,hi,stats):
        if k=='boundary':reset();stats['boundaries']+=1;continue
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
        prev=cur;last=t;depth_sum+=(bq+aq)/2;depth_n+=1;sig=0;feature=None
        if sample is None:sample=t;flow=volume=signed=depth_sum=0.;depth_n=0
        elif t-sample>=15*NS:
            rows.append((t,mid,flow,depth_sum/depth_n if depth_n else 0.,signed,volume))
            sample=t;flow=volume=signed=depth_sum=0.;depth_n=0;coverage[day(t)]+=1
            if len(rows)>=9 and ap>bp and (ap-bp)/mid<=.0002:sig=direction(rows)
            if len(rows)>=261 and rows[-1][0]-rows[-261][0]<=4161*NS and ap>bp:
                take_sample=t>=next_history
                if sig or take_sample:
                    f=signal_features(rows,b,a,t,sig or 1)
                    value=f['prior_mean_5m_rv_bps']
                    regime,rank=classify(value,history,t,lo)
                    if sig:
                        feature=dict(f,regime=regime,volatility_rank=rank,history_count=len(history))
                        regime_counts[regime or 'WARMUP']+=1
                    if take_sample:
                        history.append((t,value));next_history=t+SAMPLE_INTERVAL
        if sig and feature is None:
            feature=dict(signal_features(rows,b,a,t,sig),regime=None,volatility_rank=None,history_count=len(history))
            regime_counts['WARMUP']+=1
        if t>=evaluation:
            for sim in sims:
                if sig or sim.pos or sim.pending:sim.step(t,b,a,sig,hi,feature)
    args.output.mkdir(parents=True,exist_ok=True)
    results=[dict(s.report(),net_before_funding_usd=sum(r['gross']-r['fee'] for r in s.trades)) for s in sims]
    for i,s in enumerate(sims):
        (args.output/f'ledger-{i}.json').write_text(json.dumps(s.trades,indent=2))
    (args.output/'summary.json').write_text(json.dumps({'window':[args.eval_start,args.end],'warmup_start':args.start,'funding_source':funding_source,'scope':'single day fresh-data diagnostic; warmup only before evaluation; no re-entry from skipped signals; missing funding stressed not measured','regime_counts':dict(regime_counts),'lookback_hours':24,'minimum_history_samples':MIN_HISTORY,'coverage':dict(coverage),'stats':dict(stats),'funding_proxy_missing':sum(settlements.get(t) is None for t in range((evaluation//INTERVAL+1)*INTERVAL,hi+1,INTERVAL)),'results':results},indent=2))
if __name__=='__main__':main()
