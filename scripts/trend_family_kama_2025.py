#!/usr/bin/env python3
"""TF-KAMA-001: independent implementation of Quant Arena TREND-11 daily long/cash baseline.
Source: https://quantarenas.com/code/trend-11-kaufman-adaptive-moving-average/
Source page dated 2025-06-01; defaults ER10, fast2, slow30, slope5.
Research adaptation: actual Delta India BTCUSD 1m next-day-open fills and fees/GST.
"""
import json, hashlib
from pathlib import Path
import numpy as np
import pandas as pd
from research_every_candle_200 import read_archive
OUT=Path("analysis/trend_following_family_20261121/kama_btc2025")
OUT.mkdir(parents=True,exist_ok=True)
f,_,_,quality=read_archive()
f=f.loc[(f.index>=pd.Timestamp("2025-01-01",tz="UTC"))&(f.index<pd.Timestamp("2025-12-31 18:30",tz="UTC"))].copy()
assert f.index.is_unique and f.index.is_monotonic_increasing
assert np.isfinite(f[["open","high","low","close"]].to_numpy()).all()
assert (f[["open","high","low","close"]]>0).all().all()
assert ((f.high>=f[["open","close","low"]].max(axis=1))&(f.low<=f[["open","close","high"]].min(axis=1))).all()
local=f.index.tz_convert("Asia/Kolkata")
daily=f.assign(day=local.floor("D")).groupby("day").agg(close=("close","last"),n=("close","size"))
daily["valid"]=daily.n.eq(1440)
# UTC archive begins 2025-01-01 00:00: Jan 1 IST lacks its first 330 minutes.
# Exclude this boundary day from signal formation, never label it testable.
assert daily.iloc[0].n==1110, "Unexpected first-day boundary; inspect source"
daily=daily.iloc[1:].copy()
assert daily.valid.all(), "Incomplete IST daily source candle; fail closed"
c=daily.close.to_numpy(dtype=float)
k=np.full(len(c),np.nan)
k[9]=c[9]
for i in range(10,len(c)):
    change=abs(c[i]-c[i-10])
    noise=np.abs(np.diff(c[i-10:i+1])).sum()
    er=change/noise if noise else 0.
    sc=(er*(2/3-2/31)+2/31)**2
    k[i]=k[i-1]+sc*(c[i]-k[i-1])
sig=np.zeros(len(c),dtype=int)
for i in range(15,len(c)):
    if c[i]>k[i] and k[i]>k[i-5]:sig[i]=1
    elif c[i]<=k[i]:sig[i]=0
    else:sig[i]=sig[i-1]
events={(day+pd.Timedelta(days=1)).tz_convert("UTC"):int(s) for day,s in zip(daily.index,sig)}
fee=.0005*1.18
cash=100.;qty=0.;entry_price=None;entry_fee=0.;orders=[];roundtrips=[];months=[];month=None
peak=100.;maxdd=0.;last_t=None;last_close=None
for t,r in f.iterrows():
    if last_t is not None and t-last_t!=pd.Timedelta(minutes=1):
        raise RuntimeError(f"Missing minute: {last_t} -> {t}")
    last_t=t;price=float(r.open);last_close=float(r.close)
    if t in events:
        target=events[t]
        if target and qty==0:
            # Fully fee-funded position, never borrow for baseline 100% allocation.
            qty=cash/(price*(1+fee))
            paid=qty*price*fee
            cash-=qty*price+paid
            entry_price=price;entry_fee=paid
            orders.append(dict(time_utc=str(t),side="BUY",qty=qty,price=price,fee=paid))
        elif not target and qty>0:
            proceeds=qty*price;paid=proceeds*fee
            cash+=proceeds-paid
            net=(price-entry_price)*qty-entry_fee-paid
            roundtrips.append(dict(entry_price=entry_price,exit_price=price,exit_utc=str(t),qty=qty,net_pnl=net,fees=entry_fee+paid))
            orders.append(dict(time_utc=str(t),side="SELL",qty=qty,price=price,fee=paid))
            qty=0.;entry_price=None;entry_fee=0.
    mark=cash+qty*last_close*(1-fee)
    m=t.tz_convert("Asia/Kolkata").strftime("%Y-%m")
    if m==month:months[-1]["end_nav"]=mark
    else:months.append(dict(month_ist=m,end_nav=mark));month=m
    peak=max(peak,mark);maxdd=max(maxdd,1-mark/peak)
if qty:
    paid=qty*last_close*fee
    cash+=qty*last_close-paid
    net=(last_close-entry_price)*qty-entry_fee-paid
    roundtrips.append(dict(entry_price=entry_price,exit_price=last_close,exit_utc=str(last_t),qty=qty,net_pnl=net,fees=entry_fee+paid))
    orders.append(dict(time_utc=str(last_t),side="SELL_FINAL",qty=qty,price=last_close,fee=paid))
    qty=0.
months[-1]["end_nav"]=cash
monthly=pd.DataFrame(months)
monthly["start_nav"]=monthly.end_nav.shift().fillna(100.)
monthly["net_return_pct"]=100*(monthly.end_nav/monthly.start_nav-1)
tr=pd.DataFrame(roundtrips)
gross_win=float(tr.loc[tr.net_pnl>0,"net_pnl"].sum()) if len(tr) else 0.
gross_loss=float(-tr.loc[tr.net_pnl<0,"net_pnl"].sum()) if len(tr) else 0.
assert abs(100+tr.net_pnl.sum()-cash)<1e-7, "Closed PnL NAV reconciliation failed"
assert abs(np.prod(1+monthly.net_return_pct/100)*100-cash)<1e-7, "Monthly NAV reconciliation failed"
monthly.to_csv(OUT/"monthly_ist.csv",index=False)
tr.to_csv(OUT/"roundtrips.csv",index=False)
pd.DataFrame(orders).to_csv(OUT/"orders.csv",index=False)
summary=dict(model="quant_arena_trend11_kama_default",source="https://quantarenas.com/code/trend-11-kaufman-adaptive-moving-average/",net_return_pct=100*(cash/100-1),max_dd_pct=100*maxdd,positive_months=int((monthly.net_return_pct>1e-9).sum()),negative_months=int((monthly.net_return_pct< -1e-9).sum()),flat_months=int((monthly.net_return_pct.abs()<=1e-9).sum()),roundtrips=len(tr),orders=len(orders),pf=(gross_win/gross_loss if gross_loss else None),gross_win=gross_win,gross_loss=gross_loss,total_fees=sum(o["fee"] for o in orders),final_nav=cash,source_missing_minutes=quality.get("missing_minutes"),fee_per_side=fee,slippage_points=0,funding="UNMODELED",source_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),caveat="Original long/cash signal, but Delta India futures fee-aware 1m execution is an adaptation; no 2024 warmup")
(OUT/"summary.json").write_text(json.dumps(summary,indent=2))
print("KAMA_COMPLETE",json.dumps(summary))

# TF-KAMA-001 variants: independent H4 persistence, risk-matched ATR exits.
# Predeclared grid: ER floor 0/.25/.4, trail 2/3/4 ATR; initial stop 2 ATR.
from itertools import product
bars=f.resample("4h",label="right",closed="left").agg(open=("open","first"),high=("high","max"),low=("low","min"),close=("close","last"),n=("close","size"))
bars=bars[bars.n==240].copy()
cc=bars.close
er=(cc.diff(10).abs()/cc.diff().abs().rolling(10).sum()).fillna(0)
kk=np.full(len(cc),np.nan); kk[9]=cc.iloc[9]
for i in range(10,len(cc)):
    kk[i]=kk[i-1]+(er.iloc[i]*(2/3-2/31)+2/31)**2*(cc.iloc[i]-kk[i-1])
atr=pd.concat([bars.high-bars.low,(bars.high-cc.shift()).abs(),(bars.low-cc.shift()).abs()],axis=1).max(axis=1).ewm(alpha=1/14,adjust=False,min_periods=14).mean()
slope=pd.Series(kk,index=bars.index).diff(5)
ev={t:(int(np.sign(slope.loc[t])) if (cc.loc[t]-kk[i])*slope.loc[t]>0 else 0,float(er.loc[t]),float(atr.loc[t])) for i,t in enumerate(bars.index) if i>=15}
times=f.index
oo,hh,ll,cl=f[["open","high","low","close"]].to_numpy().T
events_i={i:ev[t] for i,t in enumerate(times) if t in ev}
month_keys=times.tz_convert("Asia/Kolkata").strftime("%Y-%m").to_numpy()
rows=[]
for floor,trail in product([0,.25,.4],[2,3,4]):
    tag=f"ER{floor}_ATR{trail}"
    nav=100.; q=0.; side=0; stop=0.; entry=0.; ef=0.; extreme=0.; peak=100.; dd=0.; wickdd=0.; ledger=[]; marks={}; exposure=0; armed=True; prev=0
    for i,(o,h,l,c) in enumerate(zip(oo,hh,ll,cl)):
        event=events_i.get(i)
        exit_price=None
        if event:
            direction,eff,a=event
            if direction!=prev: armed=True
            prev=direction
            if side and direction!=side: exit_price=o
            if side and exit_price is None:
                stop=max(stop,extreme-trail*a) if side==1 else min(stop,extreme+trail*a)
        if side and exit_price is None:
            if side==1 and l<=stop: exit_price=min(o,stop)
            if side==-1 and h>=stop: exit_price=max(o,stop)
        if side and exit_price is not None:
            pnl=side*q*(exit_price-entry)-ef-q*exit_price*fee
            nav+=pnl
            ledger.append(dict(exit=str(times[i]),net_pnl=pnl,fees=ef+q*exit_price*fee))
            side=0; q=0; armed=False
        elif not side and event and armed and direction and eff>=floor and np.isfinite(a) and a>0:
            side=direction; entry=o; stop=o-side*2*a; extreme=o
            q=min(nav*.01/(2*a+fee*(o+stop)),nav/(o*(1+fee)))
            ef=q*o*fee
            armed=False
            if (side==1 and l<=stop) or (side==-1 and h>=stop):
                pnl=side*q*(stop-entry)-ef-q*stop*fee
                nav+=pnl; ledger.append(dict(exit=str(times[i]),net_pnl=pnl,fees=ef+q*stop*fee)); side=0;q=0
        if side:
            exposure+=1
            extreme=max(extreme,h) if side==1 else min(extreme,l)
        mark=nav+side*q*(c-entry)-(ef+q*c*fee if side else 0)
        adverse=nav+side*q*((l if side==1 else h)-entry)-(ef+q*(l if side==1 else h)*fee if side else 0)
        wickdd=max(wickdd,1-adverse/peak)
        peak=max(peak,mark); dd=max(dd,1-mark/peak)
        marks[month_keys[i]]=mark
    if side:
        pnl=side*q*(cl[-1]-entry)-ef-q*cl[-1]*fee
        nav+=pnl; ledger.append(dict(exit=str(times[-1]),net_pnl=pnl,fees=ef+q*cl[-1]*fee))
    marks[month_keys[-1]]=nav
    tr=pd.DataFrame(ledger,columns=["exit","net_pnl","fees"])
    assert abs(100+tr.net_pnl.sum()-nav)<1e-7
    mm=pd.Series(marks); returns=100*(mm/mm.shift().fillna(100)-1)
    loss=-tr.net_pnl.clip(upper=0).sum()
    row=dict(id=tag,net_pct=nav-100,pf=tr.net_pnl.clip(lower=0).sum()/loss if loss else None,trades=len(tr),positive_months=int((returns>1e-9).sum()),negative_months=int((returns< -1e-9).sum()),flat_months=int((returns.abs()<=1e-9).sum()),worst_month=returns.min(),close_dd=100*dd,wick_dd_lower_bound=100*wickdd,fees=tr.fees.sum(),exposure=exposure/len(f),funding="UNMODELED")
    rows.append(row)
    tr.to_csv(OUT/(tag+"_trades.csv"),index=False)
    returns.to_csv(OUT/(tag+"_monthly.csv"))
pd.DataFrame(rows).to_csv(OUT/"h4_variant_summary.csv",index=False)
print(pd.DataFrame(rows).to_string(index=False))
