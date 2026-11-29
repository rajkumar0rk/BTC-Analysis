"""Paper-inspired stochastic screen; research only, fixed unit exposure."""
from pathlib import Path
import numpy as np
import pandas as pd
from numba import njit
import json
ROOT=Path("data/delta_india")
OUT=Path("analysis/fems2022_stochastic_2024_corrected")
@njit
def replay(o,h,l,c,signals,atr,opp,sl,rr):
    rows=[]
    side=0
    start=0
    entry=0.0
    stop=0.0
    target=0.0
    for i in range(len(o)):
        if side and opp[i]==-side:
            rows.append((start,i,side,entry,o[i],side*(o[i]-entry)-.00059*(entry+o[i])))
            side=0
        if not side and signals[i]!=0 and atr[i]>0:
            side=signals[i];start=i;entry=o[i];stop=entry-side*sl*atr[i];target=entry+side*sl*atr[i]*rr
        if side:
            bullish=c[i]>o[i] or (c[i]==o[i] and o[i]-l[i]<=h[i]-o[i])
            first=l[i] if bullish else h[i];second=h[i] if bullish else l[i]
            exit=0.
            if side*(o[i]-stop)<=0 or side*(o[i]-target)>=0:exit=o[i]
            else:
                for v in (first,second,c[i]):
                    if side*(v-stop)<=0:exit=stop;break
                    if side*(v-target)>=0:exit=target;break
            if exit>0 or i==len(o)-1:
                if exit==0:exit=c[i]
                rows.append((start,i,side,entry,exit,side*(exit-entry)-.00059*(entry+exit)))
                side=0
    return rows
def load(sym):
    import hashlib
    source=ROOT/sym/"2024_verified_archive"
    manifest=json.loads((source/"manifest.json").read_text())
    assert manifest["synthetic_rows"]==0
    pieces=[]
    for meta in manifest["months"]:
        if meta["series"]!="trade_1m":continue
        p=source/"trade_1m"/(meta["month"]+".csv.gz")
        assert hashlib.sha256(p.read_bytes()).hexdigest()==meta["sha256"]
        d=pd.read_csv(p)
        assert len(d)==meta["observed"]
        pieces.append(d)
    raw=pd.concat(pieces,ignore_index=True)
    raw.index=pd.to_datetime(raw.time,unit="s",utc=True).astype("datetime64[ns, UTC]")
    assert raw.index.is_unique and raw.index.is_monotonic_increasing
    parts=[]
    for m in range(1,13):
        key=f"2024-{m:02d}"
        a=pd.Timestamp(key+"-01",tz="UTC");b=a+pd.offsets.MonthBegin()
        expected=pd.date_range(a,b,freq="min",inclusive="left").astype("datetime64[ns, UTC]")
        d=raw.loc[(raw.index>=a)&(raw.index<b)]
        p=ROOT/"2024_recovery_candidates"/sym/key/"trade_1m.csv.gz"
        if p.exists():
            meta=next(x for x in json.loads((p.parent/"manifest.json").read_text())["series"] if x["series"]=="trade_1m")
            assert hashlib.sha256(p.read_bytes()).hexdigest()==meta["sha256"]
            q=pd.read_csv(p)
            q.index=pd.to_datetime(q.time,unit="s",utc=True).astype("datetime64[ns, UTC]")
            if np.array_equal(q.index.asi8,expected.asi8):d=q
        d=d[["open","high","low","close"]]
        if not np.array_equal(d.index.asi8,expected.asi8) or not np.isfinite(d.to_numpy()).all() or (d.low<=0).any() or (d.high<d[["open","close"]].max(axis=1)).any() or (d.low>d[["open","close"]].min(axis=1)).any():
            print("SKIP incomplete/invalid",sym,key, "observed",len(d),"expected",len(expected),flush=True);continue
        print("ACCEPT",sym,key,len(d),flush=True)
        parts.append(d)
    if not parts:raise RuntimeError("No complete months")
    return pd.concat(parts)
def run(sym,d):
    results=[];monthly=[];coverage=sorted(set(d.index.strftime("%Y-%m")))
    # Reset at actual gaps, not month boundaries; no crossing missing intervals.
    blocks=[g for _,g in d.groupby(d.index.to_series().diff().ne(pd.Timedelta(minutes=1)).cumsum())]
    for tf in (1440,):
        prepared=[]
        for g in blocks:
            bars=g.resample(f"{tf}min").agg({"open":"first","high":"max","low":"min","close":"last"})
            bars=bars[g.close.resample(f"{tf}min").count()==tf]
            c=bars.close;lo=bars.low.rolling(14).min();hi=bars.high.rolling(14).max()
            rsv=100*(c-lo)/(hi-lo).replace(0,np.nan)
            k=rsv.ewm(alpha=1/3,adjust=False).mean();dd=k.ewm(alpha=1/3,adjust=False).mean()
            up=(k>dd)&(k.shift()<=dd.shift());dn=(k<dd)&(k.shift()>=dd.shift())
            delta=c.diff();gain=delta.clip(lower=0).rolling(14).sum();loss=(-delta.clip(upper=0)).rolling(14).sum()
            rsi=100*gain/(gain+loss).replace(0,np.nan)
            slope=c.pct_change(5);change=c.pct_change()
            tr=pd.concat([bars.high-bars.low,(bars.high-c.shift()).abs(),(bars.low-c.shift()).abs()],axis=1).max(axis=1)
            atr=tr.ewm(alpha=1/14,adjust=False,min_periods=14).mean()
            def align(x):
                x=x.copy();x.index+=pd.Timedelta(minutes=tf)
                return x.reindex(g.index,fill_value=0).fillna(0).to_numpy()
            opp=align(up.astype(int)-dn.astype(int))
            variants={"A":(up,dn),"B":(up&(rsi<30),dn&(rsi>70)),"C":(up&(slope>0),dn&(slope<0)),"D":(up&(rsi<30)&(slope>0),dn&(rsi>70)&(slope<0)),"E":(up&(rsi<30)&(slope>0)&(change>=-.016),dn&(rsi>70)&(slope<0)&(change<=.016))}
            prepared.append((g,align(atr),opp,{v:align(a.astype(int)-b.astype(int)) for v,(a,b) in variants.items()}))
        for v in "AC":
            for sl in (2,):
                for rr in (1,):
                    trades=[]
                    for g,atr,opp,sigs in prepared:
                        for a,b,s,e,x,n in replay(*(g[col].to_numpy(dtype=float) for col in ("open","high","low","close")),sigs[v],atr,opp,sl,rr):
                            trades.append((g.index[int(b)],n,n/e))
                    z=pd.DataFrame(trades,columns=["exit","points","return"])
                    z['exit']=pd.to_datetime(z['exit'],utc=True)
                    z['points']=z['points'].astype(float)
                    net=z["return"].to_numpy(dtype=float)
                    equity=np.r_[0,np.cumsum(net)]
                    wins=net[net>0].sum();loss=-net[net<0].sum()
                    mon=z.groupby(z.exit.dt.strftime("%Y-%m"))["return"].sum() if len(z) else pd.Series(dtype=float)
                    mon=mon.reindex(coverage,fill_value=0)
                    row=dict(symbol=sym,tf=tf,variant=v,sl_atr=sl,rr=rr,trades=len(z),win_pct=100*np.mean(net>0) if len(net) else 0,net_pct=100*net.sum(),net_points=z.points.sum(),pf=wins/loss if loss else (np.inf if wins else np.nan),closed_trade_dd_pct=100*np.max(np.maximum.accumulate(equity)-equity),positive_months=int((mon>0).sum()),negative_months=int((mon<0).sum()),months=len(mon))
                    results.append(row)
                    monthly.extend(dict(symbol=sym,tf=tf,variant=v,sl_atr=sl,rr=rr,month=m,net_pct=100*n) for m,n in mon.items())
    return results,monthly,coverage
def main():
    OUT.mkdir(parents=True,exist_ok=True)
    rows=[];months=[];cov={}
    for sym in ("BTCUSD",):
        d=load(sym);r,m,c=run(sym,d);rows+=r;months+=m;cov[sym]=c
    f=pd.DataFrame(rows);f.to_csv(OUT/"summary.csv",index=False);pd.DataFrame(months).to_csv(OUT/"monthly.csv",index=False)
    (OUT/"coverage.json").write_text(json.dumps(cov,indent=2))
    (OUT/"README.md").write_text("Independent trade-price Color screening, not native engine; fixed noncompounded normalized notional; 0.05% taker per side plus GST; no funding, mark, liquidation, slippage or scalper waiver. RSI simple 14, KD 14 with 1/3 smoothing, slope five bars (proxy for unspecified Lipschitz), E entry-day adverse change gate only, not paper's exact allocation. Opposite KD or ATR bracket exits; full closed-trade DD only. 2024 corrected coverage only: frozen BTC daily A and C, 2 ATR stop, 1R target. Original retained IST partitions normalized to UTC; complete recovered UTC partitions preferred. No fabricated candles. Cold start at each contiguous block. No parameter changes. Missing months excluded. Timestamp open-label assumption. No live validation.\n")
    print(f.sort_values("net_pct",ascending=False).head(20).to_string(index=False))
def smoke():
    o=np.array([100.,100.,100.]); h=np.array([104.,104.,104.]); l=np.array([96.,96.,96.])
    c=np.array([101.,99.,100.]); zero=np.zeros(3,dtype=np.int64)
    assert len(replay(o,h,l,c,zero,np.ones(3),zero,1,1))==0
    sig=np.array([1,0,0],dtype=np.int64)
    r=replay(o,h,l,c,sig,np.ones(3),zero,1,1)
    assert len(r)==1 and r[0][4]==99.
    sig=np.array([0,1,0],dtype=np.int64)
    r=replay(o,h,l,c,sig,np.ones(3),zero,1,1)
    assert len(r)==1 and r[0][4]==101.
    print("Color smoke tests passed",flush=True)
if __name__=="__main__":
    smoke()
    main()
