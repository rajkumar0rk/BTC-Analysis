"""V5 reconstruction; NOT exact legacy parity. Research only; no live orders."""
import hashlib,json,time
from pathlib import Path
import numpy as np
import pandas as pd
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

ROOT=Path(__file__).resolve().parents[1]
SRC=ROOT/"data/delta_india/BTCUSD/1m"
OUT=ROOT/"scratch/v5_options"
OUT.mkdir(parents=True,exist_ok=True)
CACHE=OUT/"option_candles"
CACHE.mkdir(exist_ok=True)
START=pd.Timestamp("2025-01-01",tz="UTC")
END=pd.Timestamp("2026-01-01",tz="UTC")
TAIL=END+pd.Timedelta(days=8)
Q=.01
S=requests.Session()
S.mount("https://",HTTPAdapter(max_retries=Retry(total=4,backoff_factor=1,status_forcelist=[429,500,502,503,504],allowed_methods=["GET"])))
def load():
    m=json.loads((SRC/"manifest.json").read_text())
    pieces=[]
    for p in m["partitions"]:
        month=p["file"][:7]
        if not "2025-01"<=month<="2026-01": continue
        f=SRC/p["file"]
        if hashlib.sha256(f.read_bytes()).hexdigest()!=p["sha256_gzip"]: raise ValueError(f"checksum {f}")
        d=pd.read_csv(f)
        d["timestamp"]=pd.to_datetime(d.pop("time"),unit="s",utc=True)
        d=d.set_index("timestamp")
        if len(d)!=p["observed_candles"] or not d.index.is_unique or not d.index.is_monotonic_increasing: raise ValueError(f"invalid archive {f}")
        if month<="2026-01":
            expected=pd.date_range(p["utc_start"],p["utc_end_exclusive"],freq="min",inclusive="left")
            if not d.index.equals(expected): raise ValueError(f"coverage {f}")
        pieces.append(d)
    d=pd.concat(pieces).sort_index().loc[:TAIL]
    expected=pd.date_range(pd.Timestamp("2025-01-01",tz="UTC"),TAIL,freq="min")
    if not d.index.equals(expected):
        missing=expected.difference(d.index)
        raise ValueError(f"required warmup/evaluation/tail coverage missing: {len(missing)} intervals; first={list(missing[:5])}")
    print(f"BTC archive verified: {len(d):,} contiguous 1m rows, {d.index[0]} through {d.index[-1]}",flush=True)
    return d
def aggregate(d,freq,n):
    r=d.resample(freq,label="left",closed="left")
    a=r.agg({"open":"first","high":"max","low":"min","close":"last","volume":"sum"})
    return a.loc[r.close.count()==n].copy()
def seeded(s,n,alpha):
    x=s.to_numpy(float); y=np.full(len(x),np.nan)
    valid=np.flatnonzero(np.isfinite(x))
    if len(valid)<n:return pd.Series(y,index=s.index)
    i=valid[n-1]; y[i]=x[valid[:n]].mean()
    for j in range(i+1,len(x)): y[j]=alpha*x[j]+(1-alpha)*y[j-1]
    return pd.Series(y,index=s.index)
def wilder_rsi(c):
    change=c.diff(); g=seeded(change.clip(lower=0),14,1/14); l=seeded(-change.clip(upper=0),14,1/14)
    return (100-100/(1+g/l)).mask(l.eq(0),100).mask(g.eq(0)&l.eq(0),50)
def pd_rsi(c):
    ch=c.diff(); g=ch.clip(lower=0).ewm(alpha=1/14,adjust=False,min_periods=14).mean()
    l=(-ch.clip(upper=0)).ewm(alpha=1/14,adjust=False,min_periods=14).mean()
    return (100-100/(1+g/l)).mask(l.eq(0),100).mask(g.eq(0)&l.eq(0),50)
def warmup():
    start=START-pd.Timedelta(days=31); parts=[]
    while start<START:
        end=min(start+pd.Timedelta(minutes=5*1899),START)
        r=S.get("https://api.india.delta.exchange/v2/history/candles",params=dict(resolution="5m",symbol="BTCUSD",start=int(start.timestamp()),end=int(end.timestamp())),timeout=30)
        r.raise_for_status(); payload=r.json()
        if not payload.get("success") or not isinstance(payload.get("result"),list):raise RuntimeError(f"warmup API {payload}")
        parts.extend(payload["result"]); start=end
    b=pd.DataFrame(parts)
    b.index=pd.to_datetime(b.pop("time"),unit="s",utc=True)
    b=b.loc[~b.index.duplicated(keep="last")].sort_index()
    b=b[b.index<START][["open","high","low","close","volume"]].apply(pd.to_numeric,errors="raise")
    expected=pd.date_range(START-pd.Timedelta(days=31),START,freq="5min",inclusive="left")
    missing=expected.difference(b.index)
    if len(missing):b=b.loc[b.index>missing[-1]]
    if len(b)<7*288 or b.index[-1]!=START-pd.Timedelta(minutes=5):raise ValueError("less than seven contiguous warmup days; cannot claim full 2025")
    if not b.index.equals(pd.date_range(b.index[0],b.index[-1],freq="5min")):raise ValueError("warmup gap")
    b.to_csv(OUT/"warmup_5m.csv")
    print(f"Warmup {b.index[0]} to {b.index[-1]}, {len(b)} actual 5m rows, dropped earlier gaps={len(missing)}",flush=True)
    return b
def signals(d,warm):
    b=pd.concat([warm,aggregate(d,"5min",5)])
    h=aggregate(b,"1h",12)
    c=b.close; day=b.index.normalize()
    vwap=((b.high+b.low+c)/3*b.volume).groupby(day).cumsum()/b.volume.groupby(day).cumsum()
    # Recovered regime scoring, using continuous causal indicator history.
    e9,e20,e50=[seeded(c,n,2/(n+1)) for n in [9,20,50]]
    r=wilder_rsi(c)
    tr=pd.concat([b.high-b.low,(b.high-c.shift()).abs(),(b.low-c.shift()).abs()],axis=1).max(axis=1)
    tr.iloc[0]=np.nan; atr=seeded(tr,14,1/14)
    s20=e20-e20.shift(3);s50=e50-e50.shift(3)
    side=c>vwap
    cross=side.groupby(day).transform(lambda x:x.ne(x.shift()).astype(int).where(x.shift().notna(),0).rolling(9,min_periods=1).sum())
    # Count crossings among latest 10 bars, excluding transition from before window.
    bull=(c>vwap).astype(int)+(e9>e20).astype(int)+(e20>e50).astype(int)+r.between(55,70).astype(int)+(s20>0).astype(int)
    bear=(c<vwap).astype(int)+(e9<e20).astype(int)+(e20<e50).astype(int)+r.between(30,45).astype(int)+(s20<0).astype(int)
    flat=r.between(45,55).astype(int)+((e9-e20).abs()/c<=.0015).astype(int)+(cross>=3).astype(int)+(atr<atr.shift()).astype(int)+((s20.abs()/c<.001)&(s50.abs()/c<.001)).astype(int)
    scores=np.stack([bull,bear,flat],axis=1); rank=np.sort(scores,axis=1)
    regimes=np.where((rank[:,-1]>=4)&(rank[:,-1]-rank[:,-2]>=2),np.argmax(scores,axis=1),-1)
    regimes[:59]=-1
    a9,a20,a50=[c.ewm(span=n,adjust=False).mean() for n in [9,20,50]]
    confirm=(c>vwap)&(a9>a20)&(a20>a50)&(pd_rsi(c)>=55)&(b.volume>b.volume.shift(1).rolling(20).mean())
    hctx=(pd_rsi(h.close)<=50)&(h.close.ewm(span=20,adjust=False).mean()<=h.close.ewm(span=50,adjust=False).mean())
    hctx.index=hctx.index+pd.Timedelta(hours=1)
    records=[]
    for i in range(60,len(b)-4):
        if regimes[i]!=0 or regimes[i-1]!=2:continue
        k=i-1
        while k>=max(0,i-24) and regimes[k]==2:k-=1
        if i-k-1<3:continue
        high=b.high.iloc[k+1:i].max(); low=b.low.iloc[k+1:i].min()
        j=next((j for j in range(i,i+4) if confirm.iloc[j] and c.iloc[j]>high),None)
        if j is None:continue
        t=b.index[j]+pd.Timedelta(minutes=5)
        if not START<=t<END:continue
        ctx=bool(hctx.asof(t))
        row={"signal":t,"range_high":high,"range_low":low,"context":ctx,"status":"CONTEXT_REJECT"}
        if ctx:
            row["status"]="NO_RETEST"
            for p in range(j+1,min(j+13,len(b))):
                if c.iloc[p]<low:row["status"]="INVALIDATED";break
                if b.low.iloc[p]<=a9.iloc[p]<c.iloc[p]:
                    row.update(status="RETEST",entry=b.index[p]+pd.Timedelta(minutes=5));break
        records.append(row)
    return pd.DataFrame(records,columns=["signal","range_high","range_low","context","status","entry"])
def fee(btc,premium):return min(btc*Q*.0003,premium*Q*.10)*1.18
def candles(symbol,start,minutes=240):
    end=start+pd.Timedelta(minutes=minutes)
    path=CACHE/f"{symbol}_{start:%Y%m%d_%H%M}_{minutes}m.csv"
    if path.exists():
        x=pd.read_csv(path)
    else:
        r=S.get("https://api.india.delta.exchange/v2/history/candles",params=dict(resolution="1m",symbol=symbol,start=int(start.timestamp()),end=int(end.timestamp())),timeout=30)
        # Never interpret rate limits, server or generic errors as no liquidity.
        payload=r.json()
        if not r.ok or not payload.get("success"):
            err=str(payload.get("error",{})).lower()
            if r.status_code in (400,404) and any(s in err for s in ("symbol","product","not_found")):return None
            raise RuntimeError(f"{symbol}: HTTP {r.status_code} {payload}")
        rows=payload.get("result")
        if not isinstance(rows,list):raise ValueError("unexpected candle response")
        if not rows:return None
        x=pd.DataFrame(rows);x.to_csv(path,index=False)
        time.sleep(.08)
    x.index=pd.to_datetime(x["time"],unit="s",utc=True)
    x=x.sort_index()
    if not x.index.is_unique:raise ValueError("duplicate option candle")
    x=x.loc[start:end]
    for k in ("open","high","low","close","volume"):x[k]=pd.to_numeric(x[k],errors="raise")
    if (x[["open","high","low","close"]]<=0).any().any():raise ValueError("invalid option OHLC")
    # Explicit volume evidence when available; zero-volume carry-forwards are not fills.
    return x[x.volume>0]
def strikes(p):
    return sorted({round(p/g)*g+i*g for g in (200,100,500) for i in range(-4,5) if round(p/g)*g+i*g>0},key=lambda x:(abs(x-p),x))[:15]
def select(t,p):
    # Fixed-priority resting-order proxy; selection across candidates is retrospective.
    for day in range(1,8):
        for strike in strikes(p):
            symbol=f"C-BTC-{strike}-{(t.normalize()+pd.Timedelta(days=day)):%d%m%y}"
            x=candles(symbol,t)
            if x is not None and len(x) and x.index[0]<=t+pd.Timedelta(minutes=5):return symbol,x
    return None,None
def replay(d,t,balance=100,anchor_symbol=None):
    p=float(d.loc[t,"open"]); target=p*1.005; stop=p*.996
    if anchor_symbol:
        symbol=anchor_symbol;x=candles(symbol,t)
    else:symbol,x=select(t,p)
    row={"entry_requested":t,"symbol":symbol,"btc_reference":p}
    if x is None or x.empty or x.index[0]>t+pd.Timedelta(minutes=5):return dict(row,status="NO_ENTRY")
    entry=x.index[0]; premium=float(x.open.iloc[0])
    prior=d.loc[(d.index>=t)&(d.index<entry)]
    if ((prior.high>=target)|(prior.low<=stop)).any():return dict(row,status="STALE")
    ef=fee(float(d.loc[entry,"open"]),premium)
    row.update(entry=entry,entry_premium=premium,entry_fee=ef,entry_cash=premium*Q+ef)
    if row["entry_cash"]>balance:return dict(row,status="INSUFFICIENT_CASH")
    deadline=entry+pd.Timedelta(minutes=180)
    b=d.loc[(d.index>=entry)&(d.index<deadline)]
    hit=b[(b.low<=stop)|(b.high>=target)]
    if hit.empty:exit_request=deadline;reason="TIMEOUT"
    else:
        exit_request=hit.index[0]+pd.Timedelta(minutes=1)
        reason="STOP" if hit.low.iloc[0]<=stop else "TARGET"
    x2=x.loc[exit_request:]
    row.update(exit_request=exit_request,reason=reason)
    expiry=pd.to_datetime(symbol.rsplit("-",1)[1],format="%d%m%y",utc=True)+pd.Timedelta(hours=12)
    # Exit order remains pending; never use a zero-volume carried price.
    x2=x2[x2.index<expiry]
    if x2.empty:
        cursor=max(exit_request,t+pd.Timedelta(minutes=241))
        while cursor<expiry:
            end=min(cursor+pd.Timedelta(minutes=1899),expiry-pd.Timedelta(minutes=1))
            more=candles(symbol,cursor,int((end-cursor).total_seconds()/60))
            if more is not None and not more.empty:
                x2=more.loc[(more.index>=exit_request)&(more.index<expiry)]
                if not x2.empty:break
            cursor=end+pd.Timedelta(minutes=1)
    if x2.empty:
        # No verified settlement price: carry to scheduled expiry and use a separately
        # labelled zero-recovery stress scenario, never report it as a realized fill.
        return dict(row,status="EXPIRY_UNVERIFIED",exit=expiry,worst_case=-row["entry_cash"],stress_net=-row["entry_cash"])
    row["exit_delay_min"]=(x2.index[0]-exit_request).total_seconds()/60
    exit_time=x2.index[0]; ep=float(x2.open.iloc[0])
    xf=fee(float(d.loc[exit_time,"open"]),ep)
    gross=(ep-premium)*Q
    return dict(row,status="CLOSED",exit=exit_time,exit_premium=ep,exit_fee=xf,fees=ef+xf,gross=gross,net=gross-ef-xf)
def main():
    d=load()
    anchors=[("2025-05-30 05:20","C-BTC-106000-310525",-3.1797),("2025-05-31 07:35","C-BTC-103800-010625",-2.8833),("2025-07-25 11:00","C-BTC-116400-260725",-3.2819),("2025-10-21 14:50","C-BTC-110800-221025",4.3629)]
    ar=[]
    for stamp,symbol,expected in anchors:
        r=replay(d,pd.Timestamp(stamp,tz="UTC"),anchor_symbol=symbol)
        r.update(expected_net=expected,parity=abs(r.get("net",float("inf"))-expected)<.002)
        ar.append(r);print("anchor",r,flush=True)
    pd.DataFrame(ar).to_csv(OUT/"anchors.csv",index=False)
    warm=warmup();ss=signals(d,warm);ss.to_csv(OUT/"signals.csv",index=False)
    rows=[];balance=100.;peak=100.;dd=0.;last=None;unresolved=False;stress_total=0.
    for t in sorted(ss.loc[ss.status=="RETEST","entry"].dropna().unique()):
        t=pd.Timestamp(t)
        if t>=END:continue
        if last is not None and t<=last:
            rows.append(dict(entry_requested=t,status="BLOCKED_OPEN_POSITION"));continue
        r=replay(d,t,balance)
        if r["status"]=="CLOSED":
            balance+=r["net"];peak=max(peak,balance);dd=max(dd,(peak-balance)/peak);last=r["exit"]
        elif r["status"]=="EXPIRY_UNVERIFIED":
            unresolved=True;last=r["exit"];stress_total+=r["stress_net"];balance+=r["stress_net"];dd=max(dd,(peak-balance)/peak)
        rows.append(r);pd.DataFrame(rows).to_csv(OUT/"trades.csv",index=False)
        print(r,flush=True)
    trades=pd.DataFrame(rows,columns=None if rows else ["entry_requested","status","net"])
    trades.to_csv(OUT/"trades.csv",index=False)
    closed=trades[trades.status=="CLOSED"]
    net=closed.get("net",pd.Series(dtype=float)); fees=closed.get("fees",pd.Series(dtype=float))
    # Data from the original validation blocks is not fresh holdout data.
    monthly=[]
    for month in pd.period_range("2025-01","2025-12",freq="M"):
        a=closed[pd.to_datetime(closed.entry_requested,utc=True).dt.strftime("%Y-%m")==str(month)]
        u=trades[(trades.status=="EXPIRY_UNVERIFIED")&(pd.to_datetime(trades.entry_requested,utc=True).dt.strftime("%Y-%m")==str(month))]
        monthly.append(dict(month=str(month),closed=len(a),net=float(a.get("net",pd.Series(dtype=float)).sum()),unverified_expiry=len(u),stress_net=float(a.get("net",pd.Series(dtype=float)).sum()+u.get("stress_net",pd.Series(dtype=float)).sum())))
    pd.DataFrame(monthly).to_csv(OUT/"monthly.csv",index=False)
    report=dict(classification="RECONSTRUCTION_ONLY_NOT_FROZEN_V5",anchor_execution_parity=all(r["parity"] for r in ar),anchor_signal_parity=all(pd.Timestamp(a[0],tz="UTC") in set(ss.entry.dropna()) for a in anchors),start=str(START),end_exclusive=str(END),signals=len(ss),context=int(ss.context.sum()),retests=int((ss.status=="RETEST").sum()),closed=len(closed),wins=int((net>0).sum()),losses=int((net<0).sum()),gross=float(closed.get("gross",pd.Series(dtype=float)).sum()),fees=float(fees.sum()),realized_net=float(net.sum()),realized_balance=100+float(net.sum()) if not unresolved else None,scenario_balance=balance,scenario_drawdown_pct=dd*100,unverified_expiry=unresolved,zero_recovery_stress_pnl=stress_total,late_exits=int((closed.get("exit_delay_min",pd.Series(dtype=float))>5).sum()),blocked=int((trades.status=="BLOCKED_OPEN_POSITION").sum()),profit_factor=float(net[net>0].sum()/abs(net[net<0].sum())) if (net<0).any() else None,limitations=["legacy regime history window and breakout wrapper not recovered","BTCUSD futures as index-fee proxy","candle timestamps assumed open; volume-positive trade open not executable quote","retrospective candidate selection; no bid/ask or slippage","2025 historical fee schedule not attested","mixed previously explored and untested periods","exit order stays pending until next positive-volume candle or documented scheduled expiry; any unverified settlement uses separately labeled zero-recovery scenario","warmup 5m fetched directly from Delta"])
    (OUT/"summary.json").write_text(json.dumps(report,indent=2))
    print(pd.DataFrame(monthly).to_string(index=False),flush=True)
    print(json.dumps(report,indent=2))
if __name__=="__main__":main()
