import pandas as pd
import numpy as np
import exchange_calendars as xc
from pathlib import Path
import json
ROOT=Path("data/delta_india")
OUT=Path("analysis/max10_overnight")
OUT.mkdir(parents=True,exist_ok=True)
FEE=.00059
cal=xc.get_calendar("XNYS")
sessions=cal.sessions_in_range("2024-01-01","2025-12-31")
closes=[cal.session_close(s) for s in sessions]
opens=[cal.session_open(s)+pd.Timedelta(minutes=30) for s in sessions]
for symbol in ("BTCUSD","ETHUSD"):
    frames=[]; coverage=[]
    retained=None
    if symbol=="BTCUSD":
        archive=ROOT/symbol/"2024_verified_archive"
        old=[]
        for p in sorted((archive/"trade_1m").glob("2024-*.csv.gz")):
            x=pd.read_csv(p)
            x.index=pd.to_datetime(x.pop("time"),unit="s",utc=True)
            old.append(x)
        retained=pd.concat(old).sort_index()
        if not retained.index.is_unique: raise ValueError("duplicate retained BTC timestamps")
    for y in (2024,2025):
        for m in range(1,13):
            key=f"{y}-{m:02d}"
            p=ROOT/"2024_recovery_candidates"/symbol/key/"trade_1m.csv.gz" if y==2024 else ROOT/symbol/"1m"/(key+".csv.gz")
            a=pd.Timestamp(key+"-01",tz="UTC"); b=a+pd.offsets.MonthBegin()
            if p.exists():
                d=pd.read_csv(p)
                d.index=pd.to_datetime(d.pop("time"),unit="s",utc=True)
            elif y==2024 and retained is not None:
                d=retained.loc[(retained.index>=a)&(retained.index<b)].copy()
            else:
                coverage.append(dict(month=key,missing="file"));continue
            expected=pd.date_range(a,b,freq="min",inclusive="left")
            valid=d.index.is_unique and d.index.sort_values().equals(expected) and np.isfinite(d[["open","high","low","close"]]).all().all() and (d.low>0).all()
            coverage.append(dict(month=key,rows=len(d),expected=len(expected),accepted=bool(valid)))
            if valid: frames.append(d.sort_index())
    pd.DataFrame(coverage).to_csv(OUT/f"{symbol}_coverage.csv",index=False)
    if not frames: continue
    d=pd.concat(frames).sort_index()
    def price(t,col):
        return d.at[t,col] if t in d.index else np.nan
    signals=pd.Series([price(t-pd.Timedelta(minutes=1),"close") for t in closes],index=closes)
    results=[]
    for name,n,overnight,selected in [("A",10,False,False),("B",10,True,False),("C",10,True,True),("D",5,True,True),("E",20,True,True)]:
        high=signals.rolling(n,min_periods=n).max()
        trades=[]
        for i,t in enumerate(closes[:-1]):
            if selected and sessions[i].weekday() not in (0,1,4):continue
            if not np.isfinite(high.iloc[i]) or signals.iloc[i]<high.iloc[i]:continue
            # Require contiguous underlying history through exit; no gap bridging.
            start=closes[i-n+1]-pd.Timedelta(minutes=1)
            end=opens[i+1] if overnight else closes[i+1]
            if start not in d.index or end not in d.index:continue
            path=d.loc[start:end]
            if len(path)!=int((end-start)/pd.Timedelta(minutes=1))+1:continue
            entry=price(t,"open"); exit=price(end,"open")
            gross=exit/entry-1; net=gross-FEE*(1+exit/entry)
            trades.append(dict(entry=t,exit=end,entry_price=entry,exit_price=exit,gross=gross,net=net,net_points=entry*net,month=end.tz_convert("Asia/Kolkata").strftime("%Y-%m")))
        tr=pd.DataFrame(trades,columns=["entry","exit","entry_price","exit_price","gross","net","net_points","month"])
        tr.to_csv(OUT/f"{symbol}_{name}_trades.csv",index=False)
        for year in (2024,2025):
            q=tr[tr.month.str.startswith(str(year)).astype(bool)] if len(tr) else tr
            r=q.net.astype(float); eq=np.r_[1.,(1+r).cumprod()]
            losses=-r[r<0].sum()
            results.append(dict(version=name,year=year,trades=len(q),win_rate=100*(r>0).mean() if len(q) else None,net_return_pct=100*(eq[-1]-1),profit_factor=r[r>0].sum()/losses if losses else None,max_closed_dd_pct=100*(1-eq/np.maximum.accumulate(eq)).max(),net_points=q.net_points.sum(),positive_months=int((q.groupby("month").net.apply(lambda x:(1+x).prod()-1)>0).sum()) if len(q) else 0))
            if len(q):
                q.groupby("month").net.agg(trades="size",net_return_pct=lambda x:100*((1+x).prod()-1)).to_csv(OUT/f"{symbol}_{name}_{year}_monthly.csv")
    pd.DataFrame(results).to_csv(OUT/f"{symbol}_summary.csv",index=False)
    print(symbol,pd.DataFrame(results).to_string(index=False))
(OUT/"limitations.json").write_text(json.dumps({"funding":"not included: observations are not verified settlements","leverage":1,"slippage":0,"fees":"0.05% taker plus GST each side","time":"America/New_York actual exchange close including early closes; next session 10 AM","signal":"current close equals rolling N session closes including current","execution":"next minute open at boundary; no intraminute triggers so Color path irrelevant","drawdown":"closed trade only","coverage":"complete UTC months only, gaps in warmup or holding window exclude trade"},indent=2))
