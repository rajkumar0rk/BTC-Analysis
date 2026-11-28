"""Frozen ETH 15m entry, exit-only grid. Research; no trading."""
import os
from pathlib import Path
from itertools import product as parameter_product
from numba import njit
import numpy as np
import pandas as pd
import json
YEAR=int(os.environ["REPLAY_YEAR"])
source=(Path(__file__).parent/"replay.py").read_text().split("wallet=100.;peak=100.")[0]
if YEAR==2026:
    source=source.replace('START=pd.Timestamp("2025-01-01"','START=pd.Timestamp("2026-01-01"').replace('END=pd.Timestamp("2026-01-01"','END=pd.Timestamp("2026-11-28 20:12"').replace('frames=[pd.read_csv(warmfile)]','frames=[]').replace('p.name<"2025-01.csv.gz" or p.name>"2025-12.csv.gz"','p.name<"2025-12.csv.gz" or p.name>"2026-11.csv.gz"')
source=source.replace('side=side,signal_close=float(x.close),stop_distance_points','side=side,signal_close=float(x.close),atr14=float(x.atr14),stop_distance_points')
exec(compile(source,"baseline_data_loader","exec"))
assert cv==.01 and tick==.05, "Product specification differs from prior replay"
idx=idx[idx>=START]
tr=trade.loc[idx,["open","high","low","close"]].to_numpy(dtype=np.float64)
mk=mark.loc[idx,["open","high","low","close"]].to_numpy(dtype=np.float64)
N=len(idx)
prevdir=np.zeros(N,np.int8); currdir=np.zeros(N,np.int8); side=np.zeros(N,np.int8)
sclose=np.zeros(N); atr=np.zeros(N)
for stamp,(prev,d,s) in signals.items():
    i=int((stamp-START).total_seconds()//60)
    if i<0 or i>=N:continue
    prevdir[i]=prev;currdir[i]=d
    if s:side[i]=1 if s["side"]=="buy" else -1;sclose[i]=s["signal_close"];atr[i]=s["atr14"]
months=idx.tz_convert("Asia/Kolkata").month.to_numpy(dtype=np.int64)-1
nmonths=int(months[-1]+1)
lowfirst=(tr[:,3]>tr[:,0])|((tr[:,3]==tr[:,0])&(tr[:,0]-tr[:,2]<=tr[:,1]-tr[:,0]))
@njit
def risk(e,qty,z,wallet):
    after=wallet-qty*e*.00059
    liq=(qty*e-after)/(qty*(1-.0075)) if z==1 else (qty*e+after)/(qty*(1+.0075))
    if liq<=0:return 0.,0.
    near=math.ceil((liq+.2)/.05)*.05 if z==1 else math.floor((liq-.2)/.05)*.05
    if (near-e)*z>=0:near=0.
    return liq,near
@njit
def replay(mode,a,b,atrmult,cap,allowed,timeout,only_unactivated,risk_budget):
    wallet=100.;peak=100.;dd=0.;z=0;entry=0.;qty=0.;et=0.;ef=0.
    stop=0.;liq=0.;pre=0.;act=0.;dist=0.;best=0.;active=False
    wins=0;losses=0;flat=0;gp=0.;gl=0.;fees=0.;skips=0;price_skips=0;liqs=0
    trail_exits=0;atr_exits=0;flip_exits=0;pre_exits=0;time_exits=0
    mend=np.zeros(nmonths); mcounts=np.zeros(nmonths,np.int64);eq=100.
    for i in range(N):
        mon=months[i]; op=tr[i,0]; mo=mk[i,0]
        # Four observed price nodes, with entry/flip at first node after existing stop check.
        for k in range(4):
            ix=0 if k==0 else (3 if k==3 else (2 if lowfirst[i] else 1) if k==1 else (1 if lowfirst[i] else 2))
            px=tr[i,ix];mp=mk[i,ix]
            close_reason=0; fill=px; xt=i*60.+k*20.
            if z!=0:
                if k==0:
                    e=wallet+(px-entry)*qty*z;peak=max(peak,e);dd=max(dd,1-e/peak)
                    if liq>0 and (mp-liq)*z<=0:close_reason=5
                    elif (mp-stop)*z<=0:close_reason=4 if pre>0 and (stop-pre)*z<=.025 else 1 if active else 2
                else:
                    previx=0 if k==1 else (2 if lowfirst[i] else 1) if k==2 else (1 if lowfirst[i] else 2)
                    pm=mk[i,previx]; pp=tr[i,previx]
                    if (mp-pm)*z<0 and (mp-stop)*z<=0:
                        barrier=stop;close_reason=4 if pre>0 and (stop-pre)*z<=.025 else 1 if active else 2
                        if liq>0 and (liq-barrier)*z>0:barrier=liq;close_reason=5
                        f=max(0.,min(1.,(barrier-pm)/(mp-pm)))
                        fill=pp+(px-pp)*f;xt=i*60.+(k-1+f)*20.
                        e=wallet+(fill-entry)*qty*z;peak=max(peak,e);dd=max(dd,1-e/peak)
                if close_reason==0:
                    if mode!=3 and (mp-entry)*z>=act:active=True
                    if active:
                        if (mp-best)*z>0:best=mp
                        target=entry+z*dist if mode==1 else best-z*dist
                        if (target-stop)*z>0:stop=target
                    if k==0 and ((z==1 and prevdir[i]==-1 and currdir[i]==1) or (z==-1 and prevdir[i]==1 and currdir[i]==-1)):
                        close_reason=3
                    if k==0 and close_reason==0 and timeout>0 and xt-et>=timeout*60 and (not only_unactivated or not active):
                        close_reason=6
            # Close at node or interpolated barrier.
            if close_reason!=0:
                gross=(fill-entry)*qty*z
                exitfee=0. if xt-et<=1800 or close_reason==5 else qty*fill*.00059
                penalty=qty*fill*.00059 if close_reason==5 else 0.
                before=wallet;wallet=max(0.,wallet+gross-exitfee-penalty)
                net=wallet-before-ef;fees+=ef+exitfee+penalty
                if net>0:wins+=1;gp+=net
                elif net<0:losses+=1;gl-=net
                else:flat+=1
                mcounts[mon]+=1
                if close_reason==1:trail_exits+=1
                elif close_reason==2:atr_exits+=1
                elif close_reason==3:flip_exits+=1
                elif close_reason==4:pre_exits+=1
                elif close_reason==6:time_exits+=1
                else:liqs+=1
                z=0
            if k==0 and z==0 and close_reason!=3 and close_reason!=6 and side[i]!=0 and allowed[i]:
                if abs(op-sclose[i])/sclose[i]>.002:price_skips+=1
                else:
                    notional_limit=1000.
                    if risk_budget>0:
                        sd0=max(.05,round(atrmult*atr[i]/.05)*.05)
                        if cap>0:sd0=min(sd0,op*cap)
                        notional_limit=min(1000.,risk_budget/(sd0/op+.00118),wallet/.01059)
                    contracts=math.floor(notional_limit/(op*.01)+1e-10); q=contracts*.01;notional=q*op;fee=notional*.00059
                    if contracts<1 or wallet<notional*.01+fee:skips+=1
                    else:
                        z=side[i];entry=op;qty=q;et=i*60.;ef=fee;active=False;best=entry
                        sd=max(.05,round(atrmult*atr[i]/.05)*.05)
                        if cap>0:sd=min(sd,entry*cap)
                        stop=math.ceil((entry-z*sd-1e-9)/.05)*.05 if z==1 else math.floor((entry-z*sd+1e-9)/.05)*.05
                        liq,pre=risk(entry,qty,z,wallet)
                        if pre>0 and (pre-stop)*z>0:stop=pre
                        if mode==2:act=max(.05,round(a*atr[i]/.05)*.05);dist=max(.05,round(b*atr[i]/.05)*.05)
                        else:act=max(.05,round(entry*a/.05)*.05);dist=max(.05,round(entry*b/.05)*.05)
                        wallet-=ef
                        # same entry-minute mark check as baseline; rare immediate stop.
                        cause=5 if liq>0 and (mo-liq)*z<=0 else (4 if pre>0 and (stop-pre)*z<=.025 else 2) if (mo-stop)*z<=0 else 0
                        if cause:
                            penalty=qty*op*.00059 if cause==5 else 0.
                            before=wallet;wallet=max(0.,wallet-penalty);net=wallet-before-ef
                            losses+=1;gl-=net;fees+=ef+penalty;mcounts[mon]+=1
                            if cause==5:liqs+=1
                            elif cause==4:pre_exits+=1
                            else:atr_exits+=1
                            z=0
                        elif mode!=3 and (mo-entry)*z>=act:
                            active=True;best=mo
                            target=entry+z*dist if mode==1 else best-z*dist
                            if (target-stop)*z>0:stop=target
            if k>0 and z!=0:
                e=wallet+(px-entry)*qty*z;peak=max(peak,e);dd=max(dd,1-e/peak)
            if z==0 and k>0:break
        eq=wallet+(tr[i,3]-entry)*qty*z if z!=0 else wallet
        peak=max(peak,eq);dd=max(dd,1-eq/peak);mend[mon]=eq
    mpnl=mend.copy()
    for j in range(nmonths-1,0,-1):mpnl[j]-=mend[j-1]
    mpnl[0]-=100.
    return (eq-100,wins,losses,flat,gp/gl if gl>0 else 999.,dd*100,fees,skips,price_skips,liqs,trail_exits,atr_exits,flip_exits,pre_exits,int(z!=0),mpnl,mcounts,time_exits)

# All candidate features known by signal close, except entry quote/mark open known at execution.
from indicators import rma
feature_code=(Path(__file__).parent/"loss_audit.py").read_text().split("def bars(freq):",1)[1].split("# q labels",1)[0]
exec("def bars(freq):"+feature_code)
candidate=[]
for stamp,(prev,d,s) in signals.items():
    if not s:continue
    i=int((stamp-START).total_seconds()//60)
    if i<0 or i>=N:continue
    z=side[i]
    j=q.index.get_loc(stamp-pd.Timedelta(minutes=16))
    f=indicators(q.iloc[j-999:j+1]);x=f.iloc[-1];prev=f.iloc[-2]
    cutoff=stamp-pd.Timedelta(minutes=1)
    ah=h1.loc[:cutoff].iloc[-1];bh=h4.loc[:cutoff].iloc[-1]
    prior20=f.iloc[-21:-1];hi=prior20.high.max();lo=prior20.low.min()
    loc=(x.close-lo)/max(hi-lo,1e-9)
    p1=trade.loc[stamp-pd.Timedelta(minutes=60):stamp-pd.Timedelta(minutes=1)]
    rg=max(x.high-x.low,1e-9)
    candidate.append(dict(i=i,side=z,body=abs(x.close-x.open)/rg,body_aligned=(x.close-x.open)*z>0,reclaim=(x.close-x.ema)*z/x.atr14,prior_cross=(prev.close-prev.ema)*z<=0,ema_slope=(x.ema-f.ema.iloc[-4])*z>0,atr_pct=x.atr14/x.close,atr_ratio=x.atr_ratio,volume=x.volume_ratio,st_dist=(x.close-x.st)*z/x.atr14,range_atr=rg/x.atr14,range_loc=loc if z==1 else 1-loc,momentum=z*(p1.close.iloc[-1]/p1.open.iloc[0]-1),h1_ema=(ah.close-ah.ema20)*z>0,h4_ema=(bh.close-bh.ema20)*z>0,h1_stack=(ah.ema20-ah.ema50)*z>0,h4_stack=(bh.ema20-bh.ema50)*z>0,h1_slope=ah.slope*z>0,h4_slope=bh.slope*z>0,h1_adx=ah.adx,h4_adx=bh.adx,h1_er=ah.er,h4_er=bh.er,gap=(tr[i,0]-x.close)*z/x.close,basis=(mk[i,0]-tr[i,0])*z/tr[i,0],weekend=stamp.tz_convert("Asia/Kolkata").weekday()>=5))
F=pd.DataFrame(candidate)
print("CANDIDATES",YEAR,len(F),flush=True)
rules={}
def add(name,cond):rules[name]=np.asarray(cond,dtype=np.bool_)
add("baseline",np.ones(len(F),bool))
for name in ["body_aligned","prior_cross","ema_slope","h1_ema","h4_ema","h1_stack","h4_stack","h1_slope","h4_slope"]:
    add(name,F[name])
add("h1_h4_ema",F.h1_ema&F.h4_ema)
add("h1_h4_stack",F.h1_stack&F.h4_stack)
add("weekdays",~F.weekend)
for v in [.5,.75]:add(f"body_ge_{v:g}",F.body>=v)
for v in [.25,.5,1.]:add(f"reclaim_ge_{v:g}ATR",F.reclaim>=v)
for v in [.0025,.005,.0075,.01]:add(f"ATR_pct_max_{100*v:g}",F.atr_pct<=v)
add("ATR_pct_min_0.25",F.atr_pct>=.0025)
for v in [1.1,1.25,1.5]:add(f"ATR_ratio_ge_{v:g}",F.atr_ratio>=v)
for v in [2.,3.]:add(f"volume_ge_{v:g}",F.volume>=v)
add("volume_2_to_5",F.volume.between(2,5));add("volume_3_to_5",F.volume.between(3,5));add("volume_max_5",F.volume<=5)
for v in [1.,2.,3.]:add(f"ST_distance_ge_{v:g}ATR",F.st_dist>=v)
for v in [1.,2.,3.]:add(f"signal_range_ge_{v:g}ATR",F.range_atr>=v)
add("signal_range_max_2ATR",F.range_atr<=2)
add("range_edge",F.range_loc>=.75);add("range_breakout",F.range_loc>=1)
for v in [0.,.0025,.005]:add(f"prior_hour_momentum_ge_{100*v:g}pct",F.momentum>=v)
for tf in ["h1","h4"]:
    for v in [20.,25.,40.]:add(f"{tf}_ADX_ge_{v:g}",F[tf+"_adx"]>=v)
    add(f"{tf}_ADX_le_20",F[tf+"_adx"]<=20)
    for v in [.2,.4,.6]:add(f"{tf}_efficiency_ge_{v:g}",F[tf+"_er"]>=v)
for v in [.0005,.001]:add(f"entry_gap_abs_max_{100*v:g}pct",F.gap.abs()<=v)
add("entry_gap_favorable",F.gap<=0)
add("mark_basis_abs_max_5bps",F.basis.abs()<=.0005)
add("mark_basis_abs_max_1bp",F.basis.abs()<=.0001)
# Small interpretable multi-rule set; no directional or calendar-specific exceptions.
for name,terms in {
"reclaim_body":["reclaim_ge_0.5ATR","body_aligned"],
"strong_reclaim_body":["reclaim_ge_1ATR","body_ge_0.75"],
"reclaim_HTF":["reclaim_ge_0.5ATR","h1_h4_ema"],
"reclaim_volume":["reclaim_ge_0.5ATR","volume_ge_2"],
"reclaim_structure":["reclaim_ge_0.5ATR","range_edge"],
"breakout_momentum":["range_breakout","prior_hour_momentum_ge_0pct"],
"trend_momentum":["h1_h4_ema","prior_hour_momentum_ge_0pct"],
"trend_reclaim_volume":["h1_ema","reclaim_ge_0.5ATR","volume_ge_2"],
"candle_structure":["body_aligned","range_edge"],
"strong_reclaim_ST":["reclaim_ge_1ATR","ST_distance_ge_2ATR"],
"cross_reclaim":["prior_cross","reclaim_ge_0.5ATR"],
"reclaim_cost_volatility":["reclaim_ge_0.5ATR","ATR_pct_min_0.25","ATR_pct_max_0.75"],
}.items():
    add(name,np.logical_and.reduce([rules[t] for t in terms]))
# Same original stops and trailing, with independent time exits; 5/10/15/25/30/60 minutes.
timers=[(0,False)]+[(t,no) for t in [5,10,15,25,30,60] for no in [False,True]]
rows=[];monthly=[]
out=Path("scenario_output");out.mkdir(exist_ok=True)
for name,cond in rules.items():
    mask=np.zeros(N,np.bool_);mask[F.i.to_numpy(dtype=np.int64)]=cond
    # Risk-budget variants independent of time exits, to avoid a giant tuning surface.
    configs=[(t,no,0.) for t,no in timers]+[(0,False,v) for v in [1.,2.,5.]]
    for t,no,risk_budget in configs:
        key=f"{name}|{t}|{int(no)}|{risk_budget:g}"
        r=replay(0,.001875,.000625,2.,0.,mask,t,no,risk_budget)
        net,w,l,flat,pf,dd,fees,skip,ps,liq,te,ae,fe,pe,op,mp,mc,time_exits=r
        row=dict(id=key,filter=name,time_stop=t,only_unactivated=bool(no),risk_budget=risk_budget,candidate_count=int(cond.sum()),net=net,trades=w+l+flat,wins=w,losses=l,win_rate=w/max(1,w+l+flat),pf=pf,dd=dd,fees=fees,balance_skips=skip,price_skips=ps,liq=liq,profitable_months=int((mp>1e-8).sum()),months=nmonths,worst_month=float(mp.min()),trail_exits=te,atr_exits=ae,flip_exits=fe,preliq_exits=pe,time_exits=time_exits,open_position=op)
        if not rows:
            print("BASELINE_PARITY",YEAR,json.dumps(row),flush=True)
            expected=(-93.32519483101385,247) if YEAR==2025 else (-92.4062267070699,242)
            assert abs(net-expected[0])<.02 and row["trades"]==expected[1],"Baseline parity failed"
        rows.append(row)
        for j in range(nmonths):monthly.append(dict(id=key,month=f"{YEAR}-{j+1:02}",net=float(mp[j]),trades=int(mc[j])))
        if len(rows)%100==0:print("SCENARIO_PROGRESS",YEAR,len(rows),flush=True)
df=pd.DataFrame(rows);df.to_csv(out/f"summary_{YEAR}.csv",index=False)
pd.DataFrame(monthly).to_csv(out/f"monthly_{YEAR}.csv",index=False)
print("SCENARIO_COMPLETE",YEAR,len(df),"filters",len(rules),flush=True)
