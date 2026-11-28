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
if YEAR==2024:
    source=source.replace('START=pd.Timestamp("2025-01-01",tz="Asia/Kolkata").tz_convert("UTC")','START=pd.Timestamp(os.environ["SEGMENT_START"])')
    source=source.replace('END=pd.Timestamp("2026-01-01",tz="Asia/Kolkata").tz_convert("UTC")','END=pd.Timestamp(os.environ["SEGMENT_END"])')
    lo=source.index("def read(folder,symbol):")
    hi=source.index('trade=read(',lo)
    source=source[:lo]+"""def read(folder,symbol):
    root=ROOT.parent/"2024_recovery_candidates/ETHUSD"
    filename="trade_1m.csv.gz" if symbol=="ETHUSD" else "mark_1m.csv.gz"
    frames=[]
    for p in sorted(root.glob("2024-*/"+filename)):
        x=pd.read_csv(p)
        if len(x):frames.append(x)
    f=pd.concat(frames,ignore_index=True)
    f["time"]=pd.to_numeric(f.time).astype("int64")
    f=f[(f.time>=int(WARM.timestamp())) & (f.time<int(END.timestamp()))].drop_duplicates("time").sort_values("time")
    f.index=pd.to_datetime(f.time,unit="s",utc=True)
    for c in COLS:
        if c in f:f[c]=pd.to_numeric(f[c])
    assert not f[["open","high","low","close"]].isna().any().any()
    return f
"""+source[hi:]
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
months,monthlabels=pd.factorize(idx.tz_convert("Asia/Kolkata").strftime("%Y-%m"),sort=False)
months=months.astype(np.int64);nmonths=len(monthlabels)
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
def replay(mode,a,b,atrmult,cap,allowed,timeout,only_unactivated,risk_budget,cost,funding_hour):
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
                exitfee+=qty*fill*cost+qty*entry*funding_hour*max(0.,xt-et)/3600.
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
                    contracts=math.floor(notional_limit/(op*.01)+1e-10); q=contracts*.01;notional=q*op;fee=notional*(.00059+cost)
                    if contracts<1 or wallet<notional*.01+fee:skips+=1
                    else:
                        z=side[i];entry=op;qty=q;et=i*60.;ef=fee;active=False;best=entry
                        sd=max(.05,round(atrmult*atr[i]/.05)*.05)
                        if cap>0:sd=min(sd,entry*cap)
                        stop=math.ceil((entry-z*sd-1e-9)/.05)*.05 if z==1 else math.floor((entry-z*sd+1e-9)/.05)*.05
                        liq,pre=risk(entry,qty,z,wallet-notional*cost)
                        if pre>0 and (pre-stop)*z>0:stop=pre
                        if mode==2:act=max(.05,round(a*atr[i]/.05)*.05);dist=max(.05,round(b*atr[i]/.05)*.05)
                        else:act=max(.05,round(entry*a/.05)*.05);dist=max(.05,round(entry*b/.05)*.05)
                        wallet-=ef
                        # same entry-minute mark check as baseline; rare immediate stop.
                        cause=5 if liq>0 and (mo-liq)*z<=0 else (4 if pre>0 and (stop-pre)*z<=.025 else 2) if (mo-stop)*z<=0 else 0
                        if cause:
                            penalty=qty*op*.00059 if cause==5 else 0.
                            penalty+=qty*op*cost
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

# Five frozen configurations selected before evaluating 2024.
# Candidate ID, range threshold, reclaim threshold, body fraction, volume threshold, H1 confirmation, time cap.
frozen=[
("A_range30",3.,0.,0.,0.,False,30),
("B_reclaim_body60",0.,1.,.75,0.,False,60),
("C_reclaim_volume",0.,.5,0.,2.,False,0),
("D_reclaim_body",0.,1.,.75,0.,False,0),
("E_trend_reclaim_volume",0.,.5,0.,2.,True,0),
]
out=Path("frozen_output");out.mkdir(exist_ok=True)
segment=os.environ.get("SEGMENT_ID",str(YEAR))
rows=[];monthly=[]
for cfg in [("baseline",0.,0.,0.,0.,False,0)]+frozen:
    name,rg,rc,body,vol,trend,t=cfg
    variants=[("frozen",rg,rc,body,vol,t,0.,0.)]
    if name!="baseline":
        # One-at-a-time sensitivity, not optimization. No neighbor is eligible for promotion.
        for c in [.0001,.00025,.0005]:variants.append((f"cost_{c*10000:g}bps_side",rg,rc,body,vol,t,c,0.))
        variants.append(("funding_proxy_1bp_hour",rg,rc,body,vol,t,0.,.0001))
        variants.append(("cost_2.5bps_plus_funding",rg,rc,body,vol,t,.00025,.0001))
        if rg>0:
            for x in [2.5,3.5]:variants.append((f"range_{x:g}",x,rc,body,vol,t,0.,0.))
        if rc>0:
            for x in [rc*.75,rc*1.25]:variants.append((f"reclaim_{x:g}",rg,x,body,vol,t,0.,0.))
        if body>0:
            for x in [.65,.85]:variants.append((f"body_{x:g}",rg,rc,x,vol,t,0.,0.))
        if vol>0:
            for x in [1.75,2.25]:variants.append((f"volume_{x:g}",rg,rc,body,x,t,0.,0.))
        if t>0:
            for x in [t-10,t+10]:variants.append((f"time_{x:g}",rg,rc,body,vol,x,0.,0.))
    for variant,rg1,rc1,body1,vol1,t1,c,fu in variants:
        cond=(F.range_atr>=rg1)&(F.reclaim>=rc1)&(F.body>=body1)&(F.volume>=vol1)
        if trend:cond=cond&F.h1_ema
        mask=np.zeros(N,np.bool_);mask[F.i.to_numpy(dtype=np.int64)]=np.asarray(cond,dtype=np.bool_)
        net,w,l,flat,pf,dd,fees,skip,ps,liq,te,ae,fe,pe,op,mp,mc,time_exits=replay(0,.001875,.000625,2.,0.,mask,t1,False,0.,c,fu)
        row=dict(segment=segment,year=YEAR,start=str(START),end=str(actual_end),days=N/1440,id=name,variant=variant,net=net,trades=w+l+flat,wins=w,losses=l,pf=pf,dd=dd,fees_costs=fees,balance_skips=skip,liq=liq,profitable_months=int((mp>1e-8).sum()),months=nmonths,open_position=op,range_atr=rg1,reclaim_atr=rc1,body=body1,volume=vol1,h1=trend,time=t1,cost_bps_side=c*10000,funding_bps_hour=fu*10000)
        rows.append(row)
        for j in range(nmonths):monthly.append(dict(segment=segment,id=name,variant=variant,month=str(monthlabels[j]),net=float(mp[j]),trades=int(mc[j])))
df=pd.DataFrame(rows)
if YEAR in (2025,2026):
    expected={"baseline":(-93.325194831, -92.4062267071),"A_range30":(23.5163064609,24.4020137261),"B_reclaim_body60":(25.1981073389,19.816081924),"C_reclaim_volume":(39.7644343774,48.4955065557),"D_reclaim_body":(25.2542619083,30.7064290891),"E_trend_reclaim_volume":(43.9565443314,62.0889555978)}
    for x in df[df.variant=="frozen"].itertuples():
        assert abs(x.net-expected[x.id][YEAR-2025])<.02, ("prior parity",x.id,x.net,expected[x.id])
df.to_csv(out/f"summary_{segment}.csv",index=False)
pd.DataFrame(monthly).to_csv(out/f"monthly_{segment}.csv",index=False)
print("FROZEN_RESULTS",segment,df[df.variant=="frozen"].to_json(orient="records"),flush=True)
