"""Frozen candidates: next hourly candle confirms ST flip before first EMA20 touch."""
import json
from pathlib import Path
import numpy as np
import pandas as pd
from research_first_touch_asymmetric_rsi import prepare,eg,baseline_run,PARAMS,PROTECTIONS,NOTIONAL,FEE
OUT=Path("analysis/st_flip_next_candle_confirmation")
OUT.mkdir(parents=True,exist_ok=True)
CANDIDATES={
 "ETHUSD":[("frequency",504,"L45_S60","retain_50pct_at_1R",309,525.87),("consistency",504,"L50_S60","lock_0.5R_at_1R",262,1073.95),("profit",344,"L50_S60","lock_0.5R_at_1.5R",159,1578.54),("previous_consistency",334,"F","retain_50pct_at_1R",102,747.78)],
 "BTCUSD":[("frequency",420,"L45_S60","none",261,640.82),("consistency_profit",420,"L50_S60","none",258,704.78)]
}
def stats(d,months):
    n=d.net.to_numpy()
    equity=np.r_[0,np.cumsum(n)]
    monthly=d.groupby("exit_month").net.sum().reindex(months,fill_value=0)
    return dict(trades=len(d),wins=int((n>1e-8).sum()),losses=int((n< -1e-8).sum()),net=round(float(n.sum()),2),positive_months=int((monthly>1e-8).sum()),months=len(months),max_dd=round(float((np.maximum.accumulate(equity)-equity).max()),2))
ENTRY_MODE="original"
ORIGINAL_PREPARE=eg.prepare
def confirmed_prepare(f,h,m):
    hours=h.index.get_indexer(f.index,method="pad")
    mins=m.index.get_indexer(f.index,method="pad")
    O,H,L,C=[f[k].to_numpy(dtype=float) for k in ["open","high","low","close"]]
    hd,he,ha,hc,h9=[h[k].to_numpy() for k in ["direction","ema20","atr14","close","ema9"]]
    ma=m.atr14.to_numpy()
    hr=h.rsi.to_numpy();hp=h.prior_rsi.to_numpy()
    hh=h.high.to_numpy();hl=h.low.to_numpy()
    start=max(f.index.searchsorted(eg.START),6000)
    prev=hours[start-1];armed=False;pending=-1;confirmed=-1;idx=[];segs=[];sides=[];rsi=[];prior=[]
    for i in range(start,len(f)):
        j=hours[i];k=mins[i]
        if j<1 or k<0 or not np.isfinite(he[j]+ha[j]+ma[k]):continue
        if j!=prev:
            if hd[j]!=hd[prev] and hd[j]!=0 and hd[prev]!=0:
                pending=j;armed=False;confirmed=-1
            elif pending>=0:
                # The very next completed hourly candle must confirm.
                threshold=hc[pending] if ENTRY_MODE=="close" else (hh[pending] if hd[pending]==1 else hl[pending])
                armed=(j==pending+1 and hd[j]==hd[pending] and hd[j]*(hc[j]-threshold)>0)
                confirmed=j if armed else -1
                pending=-1
            prev=j
        if not armed or not L[i]<=he[j]<=H[i]:continue
        lowfirst=C[i]>O[i] or (C[i]==O[i] and O[i]-L[i]<=H[i]-O[i])
        p=[O[i],L[i],H[i],C[i]] if lowfirst else [O[i],H[i],L[i],C[i]]
        for seg,(a,b) in enumerate(zip(p,p[1:])):
            if min(a,b)<=he[j]<=max(a,b):
                assert confirmed>=0 and j>=confirmed and f.index[i]>=h.index[confirmed]
                idx.append(i);segs.append(seg);sides.append(hd[j]);rsi.append(hr[j]);prior.append(hp[j]);armed=False;break
    args=(O,H,L,C,hours,mins,hd,he,ha,hc,h9,he,ma,np.asarray(idx,dtype=np.int64),np.asarray(segs,dtype=np.int64),np.asarray(sides,dtype=np.int64))
    allowed={mode:np.array([eg.accepts(mode,s,r,p) for s,r,p in zip(sides,rsi,prior)],dtype=np.bool_) for mode in eg.FILTERS}
    return args,allowed


def prepared_for(symbol,year,entry_mode):
    global ENTRY_MODE
    ENTRY_MODE=entry_mode
    eg.prepare=ORIGINAL_PREPARE if entry_mode=="original" else confirmed_prepare
    try:
        p=prepare(symbol,year)
        print("SIGNALS",json.dumps(dict(symbol=symbol,year=year,entry_rule=entry_mode,signals=sum(len(b[0][13]) for b in p[0]))),flush=True)
        return p
    finally:
        eg.prepare=ORIGINAL_PREPARE

rows=[];summaries=[]
for symbol,cs in CANDIDATES.items():
    for entry_mode in ["original","close","extreme"]:
        prep={y:prepared_for(symbol,y,entry_mode) for y in [2024,2025,2026]}
        for name,idx,filt,prot,count,net in cs:
            config=eg.grid(symbol)[idx]
            p=next(x[1:] for x in PROTECTIONS if x[0]==prot)
            books={}
            for policy,blocked in [("all",()),("saturday",(5,)),("sunday",(6,)),("weekend",(5,6))]:
                ledger=[];allmonths=[]
                for y,(blocks,months,good,cov,rsis) in prep.items():
                    allmonths.extend(f"{y}-{m:02d}" for m in good)
                    for (args,allowed,_,sidoffset),meta in zip(blocks,cov["blocks"]):
                        origin=pd.Timestamp(f'{y}-{meta["months"][0]:02d}-01',tz="UTC")-pd.Timedelta(minutes=meta["warmup_before_start"])
                        times=origin+pd.to_timedelta(args[13],unit="min")
                        excluded=np.isin(times.tz_convert("Asia/Kolkata").dayofweek,blocked)
                        eligible=allowed[filt].copy()
                        eligible &= ~excluded
                        raw=baseline_run(*args,eligible,*[config[k] for k in PARAMS],*p)
                        for sid,ei,xi,side,entry,exit,reason,risk in raw:
                            et=origin+pd.Timedelta(minutes=int(ei));xt=origin+pd.Timedelta(minutes=int(xi))
                            qty=NOTIONAL/entry
                            pnl=(side*(exit-entry)-FEE*(entry+exit))*qty
                            local=et.tz_convert("Asia/Kolkata")
                            assert local.dayofweek not in blocked
                            ledger.append(dict(symbol=symbol,candidate=name,entry_rule=entry_mode,policy=policy,year=y,signal_id=int(sid)+sidoffset,entry_ist=local.isoformat(),exit_ist=xt.tz_convert("Asia/Kolkata").isoformat(),entry_weekday=local.day_name(),exit_month=xt.strftime("%Y-%m"),side="LONG" if side==1 else "SHORT",entry=float(entry),exit=float(exit),net=float(pnl),hold_minutes=int(xi-ei)))
                d=pd.DataFrame(ledger,columns=["symbol","candidate","entry_rule","policy","year","signal_id","entry_ist","exit_ist","entry_weekday","exit_month","side","entry","exit","net","hold_minutes"])
                books[policy]=d
                if policy=="all" and entry_mode=="original":assert len(d)==count and abs(d.net.sum()-net)<.025,(symbol,name,len(d),d.net.sum())
                for y,q in [(0,d),*((y,d[d.year==y]) for y in [2024,2025,2026])]:
                    mon=allmonths if y==0 else [m for m in allmonths if m.startswith(str(y))]
                    z=dict(symbol=symbol,candidate=name,entry_rule=entry_mode,policy=policy,year=int(y),**stats(q,mon))
                    summaries.append(z)
                    print("RESULT",json.dumps(z),flush=True)
                rows.extend(ledger)
pd.DataFrame(rows).to_csv(OUT/"trade_ledger.csv",index=False)
pd.DataFrame(summaries).to_csv(OUT/"summary.csv",index=False)
