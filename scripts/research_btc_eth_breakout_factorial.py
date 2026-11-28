"""Predeclared breakout retest factorial. No 2026 input, no live orders."""
import json
from itertools import product
from pathlib import Path
import numpy as np
import pandas as pd
from numba import njit
from research_btc_eth_daily_loss_diagnostics import load, indicators, FEE, FUND
OUT=Path("scratch/breakout_retest_factorial")
OUT.mkdir(parents=True,exist_ok=True)
PLAN=list(product((60,120,240,480,1440),(2.,3.,4.,6.),(0,1,2)))
@njit
def replay(a,sig,atr,hold,rr,cap):
    days=len(a)//1440
    daily=np.zeros(days); daybase=np.ones(days); entrycount=np.zeros(days,np.int64); exitcount=np.zeros(days,np.int64)
    eq=1.; peak=1.; dd=0.; gross=0.; cost=0.; trades=0; wins=0; gain=0.; loss=0.; duration=0.; i=1200
    prev_day=-1
    while i<len(a)-1:
        if i%15: i+=1; continue
        day=i//1440
        if day!=prev_day:
            daybase[day]=eq;prev_day=day
        if (cap>0 and entrycount[day]>=cap) or daily[day]>=.01*daybase[day] or daily[day]<=-.005*daybase[day]:
            i+=15;continue
        j=i//15-1;d=sig[j]
        if not d or not np.isfinite(atr[j]) or atr[j]<=0:
            i+=15;continue
        ep=a[i,0];risk=1.5*atr[j];stop=ep-d*risk;target=ep+d*rr*risk
        qty=min(.0025*eq/risk,eq/ep)
        end=min(len(a)-1,i+hold-1); x=end; xp=a[end,3]
        entrycount[day]+=1
        for k in range(i,end+1):
            o,h,l,c=a[k,0],a[k,1],a[k,2],a[k,3]
            if d*(o-stop)<=0: x=k;xp=o;break
            if d*(o-target)>=0: x=k;xp=target;break
            seq=(o,l,h,c) if c>o or (c==o and o-l<=h-o) else (o,h,l,c)
            hit=False
            for u in range(3):
                z=seq[u+1]
                if d*(z-stop)<=0: x=k;xp=stop;hit=True;break
                if d*(z-target)>=0: x=k;xp=target;hit=True;break
            if hit:break
        g=d*(xp-ep)*qty;fee=(FEE*(ep+xp)+FUND*ep*(x-i+1))*qty
        net=g-fee; exitday=x//1440
        if exitday!=day:
            daybase[exitday]=eq;prev_day=exitday
        daily[exitday]+=net;exitcount[exitday]+=1
        eq+=net;gross+=g;cost+=fee;trades+=1;wins+=int(net>0);duration+=x-i+1
        if net>0:gain+=net
        else:loss-=net
        peak=max(peak,eq);dd=max(dd,(peak-eq)/peak)
        i=x+1
    return (eq-1,gross,cost,trades,wins,gain,loss,dd,int(np.sum(daily>0)),int(np.sum(daily<0)),int(np.sum((daily==0)&(exitcount>0))),int(np.sum(exitcount==0)),int(np.sum(daily>=.01*daybase)),duration,days)
def main():
    rows=[];coverage=[]
    for symbol in ("BTCUSD","ETHUSD"):
        for year in (2024,2025):
            for month in range(1,13):
                a,source=load(symbol,year,month)
                coverage.append(dict(symbol=symbol,year=year,month=month,source=source,complete=a is not None))
                if a is None:
                    if year==2025:raise ValueError(f"Missing 2025 month {symbol} {month}")
                    continue
                sig,atr,*_=indicators(a)
                for hold,rr,cap in PLAN:
                    values=replay(a,sig[3],atr,hold,rr,cap)
                    row=dict(zip(("net","gross","cost","trades","wins","gain","loss","realized_dd","positive_days","negative_days","flat_exit_days","no_exit_days","target_days","duration","days"),values))
                    row.update(symbol=symbol,year=year,month=month,hold=hold,rr=rr,cap=cap)
                    rows.append(row)
                print(f"processed {symbol} {year}-{month:02d}",flush=True)
    df=pd.DataFrame(rows)
    keys=["symbol","year","hold","rr","cap"]
    summary=[]
    for key,g in df.groupby(keys):
        g=g.sort_values("month"); weights=np.r_[1.,np.cumprod(1+g.net.to_numpy())[:-1]]
        row=dict(zip(keys,key))
        for col in ("gross","cost","gain","loss"):row[col]=float(np.sum(weights*g[col].to_numpy()))
        for col in ("trades","wins","positive_days","negative_days","flat_exit_days","no_exit_days","target_days","duration","days"):row[col]=int(g[col].sum())
        row.update(net=float(np.prod(1+g.net)-1),profitable_months=int((g.net>0).sum()),months=len(g),max_month_realized_dd=float(g.realized_dd.max()))
        row["pf"]=row["gain"]/row["loss"] if row["loss"] else None
        row["daily_win_pct"]=100*row["positive_days"]/row["days"]
        row["trade_win_pct"]=100*row["wins"]/row["trades"] if row["trades"] else None
        row["mean_hold_minutes"]=row["duration"]/row["trades"] if row["trades"] else None
        summary.append(row)
    s=pd.DataFrame(summary); cols=["symbol","hold","rr","cap"]
    a=s[s.year==2024].drop(columns="year"); b=s[s.year==2025].drop(columns="year")
    ranked=a.merge(b,on=cols,suffixes=("_2024","_2025"),validate="one_to_one")
    ranked["both_profitable"]=(ranked.net_2024>0)&(ranked.net_2025>0)
    ranked["min_return"]=ranked[["net_2024","net_2025"]].min(axis=1)
    ranked["min_daily_win_pct"]=ranked[["daily_win_pct_2024","daily_win_pct_2025"]].min(axis=1)
    ranked=ranked.sort_values(["both_profitable","min_daily_win_pct","min_return"],ascending=False)
    df.to_csv(OUT/"monthly.csv",index=False);s.to_csv(OUT/"yearly.csv",index=False);ranked.to_csv(OUT/"ranked.csv",index=False)
    (OUT/"coverage.json").write_text(json.dumps(coverage,indent=2))
    print("coverage",json.dumps([x for x in coverage if x["complete"]]),flush=True)
    for symbol in ("BTCUSD","ETHUSD"):
        r=ranked[ranked.symbol==symbol]
        print("pass count",symbol,int(r.both_profitable.sum()),"of",len(r),flush=True)
        print("ranked",symbol,r.head(8).to_json(orient="records"),flush=True)
        print("best2025",symbol,r.sort_values("net_2025",ascending=False).head(3).to_json(orient="records"),flush=True)
        print("baseline",symbol,r[(r.hold==60)&(r.rr==2)&(r.cap==0)].to_json(orient="records"),flush=True)
if __name__=="__main__":main()
