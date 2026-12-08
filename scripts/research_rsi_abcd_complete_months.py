"""Frozen BTC and ETH RSI A-D; complete UTC months only, native Delta trade 1m.
Run each asset in a separate process with its pinned original research source.
"""
import argparse,hashlib,json,math,sys
from pathlib import Path
from decimal import Decimal as D
import numpy as np
import pandas as pd

def read(p,sha,count):
    assert hashlib.sha256(p.read_bytes()).hexdigest()==sha,p
    d=pd.read_csv(p)[["time","open","high","low","close","volume"]].apply(pd.to_numeric,errors="raise").astype("float64")
    assert len(d)==count and np.isfinite(d.to_numpy(dtype=np.float64)).all()
    assert (d.time%60==0).all() and (d.time.diff().dropna()>0).all()
    assert ((d.low>0)&(d.low<=d[["open","close"]].min(axis=1))&(d.high>=d[["open","close"]].max(axis=1))&(d.volume>=0)).all()
    d["time"]=d.time.astype("int64")
    return d

def load(root,asset):
    base=root/"data/delta_india";parts=[]
    if asset=="BTC":
        p=base/"BTCUSD/2024_verified_archive"
        m=json.loads((p/"manifest.json").read_text())
        for z in m["months"]:
            if z["series"]=="trade_1m":
                parts.append(read(p/"trade_1m"/(z["month"]+".csv.gz"),z["sha256"],z["observed"]))
    else:
        for p in sorted((base/"2024_recovery_candidates/ETHUSD").glob("2024-*/manifest.json")):
            m=json.loads(p.read_text());assert m["symbol"]=="ETHUSD"
            z=next(x for x in m["series"] if x["series"]=="trade_1m")
            assert z["synthetic_rows"]==0
            parts.append(read(p.parent/z["file"],z["sha256"],z["observed"]))
    p=base/(asset+"USD")/"1m";m=json.loads((p/"manifest.json").read_text())
    assert m["symbol"]==asset+"USD" and m["resolution"]=="1m"
    for z in m["partitions"]:
        parts.append(read(p/z["file"],z["sha256_gzip"],z["observed_candles"]))
    f=pd.concat(parts,ignore_index=True).sort_values("time");assert not f.time.duplicated().any()
    if asset=="ETH":
        p=root/"analysis/eth15m_fixed2r_resolution_compare/native_1m.csv.gz"
        m=json.loads((root/"analysis/eth15m_fixed2r_native_1m_nov_dec/metadata.json").read_text())
        assert m["used_5s_data"] is False and hashlib.sha256(p.read_bytes()).hexdigest()==m["native_sha256"]
        n=pd.read_csv(p)[list(f.columns)]
        old=f[f.time.isin(n.time)].set_index("time")
        np.testing.assert_allclose(old.to_numpy(float),n.set_index("time").loc[old.index].to_numpy(float),rtol=0,atol=1e-8)
        f=pd.concat([f[~f.time.isin(n.time)],n]).sort_values("time")
    assert not f.time.duplicated().any()
    f.index=pd.to_datetime(f.time,unit="s",utc=True)
    return f

def segments(f):
    complete=[];coverage=[]
    for m in pd.date_range("2024-01-01","2026-12-01",freq="MS",tz="UTC"):
        e=m+pd.offsets.MonthBegin(1);n=int((e-m).total_seconds()/60)
        z=f.loc[(f.index>=m)&(f.index<e)]
        ok=len(z)==n
        if ok:
            assert int(z.time.iloc[0])==int(m.timestamp()) and int(z.time.iloc[-1])==int(e.timestamp())-60 and (z.time.diff().dropna()==60).all()
            complete.append(m)
        coverage.append(dict(month=m.strftime("%Y-%m"),expected=n,observed=len(z),missing=n-len(z),complete=ok))
    groups=[]
    for m in complete:
        if groups and groups[-1][-1].year==m.year and groups[-1][-1]+pd.offsets.MonthBegin(1)==m:groups[-1].append(m)
        else:groups.append([m])
    return groups,coverage

def window(f,group):
    ev=int(group[0].timestamp());end=int((group[-1]+pd.offsets.MonthBegin(1)).timestamp())
    z=f.loc[(f.time>=ev-7*86400)&(f.time<end)]
    t=z.time.to_numpy(np.int64);gaps=np.flatnonzero(np.diff(t)!=60)
    if len(gaps):z=z.iloc[gaps[-1]+1:]
    start=int(z.time.iloc[0]);start=((start+3599)//3600)*3600
    z=z[z.time>=start]
    assert start<=ev and len(z)==(end-start)//60 and (z.time.diff().dropna()==60).all()
    return z,start,end,ev

def btc(z,start,end,ev,months):
    import research_rsi_swing_best_frozen_2026 as data
    import research_rsi14_entry_exit_diagnostics as r
    import research_rsi_swing_quality_combinations as frozen
    from research_rsi14_depth_stability import q
    data.START=start;data.END=end;data.EVAL=ev;data.MONTHS=months
    def candles():
        for t,o,h,l,c,v in z[["time","open","high","low","close","volume"]].itertuples(index=False,name=None):
            yield int(t),*(D(str(x)) for x in (o,h,l,c,v))
    data.candles=candles;q.candles=candles
    bars,signals,snapshots,extra,rec=data.load()
    ind=q.indicators(bars,snapshots);atr=ind[-1]
    ST=np.full(len(atr),np.nan);LINE=ST.copy();avg=ST.copy()
    for k in range(20,len(atr)):avg[k]=np.mean(atr[k-20:k])
    for minute,v in extra.items():
        if minute%15==0:
            if v[1] is not None:ST[minute//15]=v[1]
            if v[2] is not None:LINE[minute//15]=v[2]
    setups=q.setup_rows(bars,signals,snapshots,extra)
    out={}
    for name,base,idea in (("A","80-retest-invalidation","baseline"),("B","80-chandelier","baseline"),("C","80-retest-invalidation","continuation-exit"),("D",None,None)):
        if name=="D":ts=frozen.replay(bars,ind,frozen.build(bars,ind,signals,snapshots,extra),start,end,(False,False,False,True,True,True),ST,LINE,snapshots)
        else:ts=r.replay(bars,ind,setups,start,end,base,idea,snapshots,extra,avg,ST,LINE,None,None)
        out[name]=ts
    return out

def eth(z,start,end,ev,months):
    import research_eth_rsi14_native as n
    import research_eth_rsi_abcd_comparable as original
    bars=z[["open","high","low","close"]].to_numpy(float).T.copy()
    atr,events=n.entries(bars,start,ev)
    aa,cycles=original.swing_events(bars,start,ev);assert np.allclose(aa,atr,equal_nan=True)
    out={v:n.replay(bars,start,end,atr,events,mode,4.) for v,mode in zip("ABC",("fixed","chandelier","continuation"))}
    out["D"]=original.replay_d(bars,start,end,atr,cycles)
    return out

def main():
    ap=argparse.ArgumentParser();ap.add_argument("--asset",choices=("BTC","ETH"),required=True);ap.add_argument("--data",type=Path,required=True);ap.add_argument("--source",type=Path,required=True);ap.add_argument("--out",type=Path,required=True);a=ap.parse_args()
    sys.path.insert(0,str(a.source.resolve()/"scripts"))
    sys.path.insert(0,str(a.source.resolve()/"src"))
    a.out.mkdir(parents=True,exist_ok=True)
    f=load(a.data,a.asset);groups,coverage=segments(f)
    print("RSI_COVERAGE",json.dumps(dict(asset=a.asset,months=coverage)),flush=True)
    trades=[];windows=[]
    for g in groups:
        months=[m.strftime("%Y-%m") for m in g];z,start,end,ev=window(f,g)
        windows.append(dict(months=months,start=start,end=end,eval_start=ev,warmup_minutes=(ev-start)//60))
        print("RSI_WINDOW",json.dumps(dict(asset=a.asset,**windows[-1])),flush=True)
        results=(btc if a.asset=="BTC" else eth)(z,start,end,ev,months)
        for version,ts in results.items():
            for t in ts:
                assert ev<=pd.Timestamp(t["entry_utc"]).timestamp()<end
                trades.append(dict(t,asset=a.asset,version=version,year=g[0].year,month=t["entry_utc"][:7],net_points=float(t.get("net_points",t.get("net"))),boundary_exit=t.get("exit_reason")=="Evaluation end" or t.get("reason")==4))
    summaries=[];monthly=[]
    qty=.005 if a.asset=="BTC" else .05
    for year in (2024,2025,2026,"all"):
        months=[x["month"] for x in coverage if x["complete"] and (year=="all" or x["month"].startswith(str(year)))]
        for v in "ABCD":
            ts=[t for t in trades if t["version"]==v and t["month"] in months]
            nets=[t["net_points"] for t in ts]
            p=sum(n for n in nets if n>0);loss=-sum(n for n in nets if n<0);wins=sum(n>0 for n in nets)
            eq=peak=dd=0.
            for n in nets:eq+=n;peak=max(eq,peak);dd=max(dd,peak-eq)
            ms={m:sum(t["net_points"] for t in ts if t["month"]==m) for m in months}
            row=dict(asset=a.asset,version=v,year=year,months=len(months),positive_months=sum(n>0 for n in ms.values()),negative_months=sum(n<0 for n in ms.values()),flat_months=sum(n==0 for n in ms.values()),trades=len(ts),wins=wins,win_rate=100*wins/len(ts) if ts else None,net_points=sum(nets),net_usd=sum(nets)*qty,pf=p/loss if loss else None,drawdown_points=dd,boundary_exits=sum(t["boundary_exit"] for t in ts))
            summaries.append(row);print("RSI_COMPLETE_RESULT",json.dumps(row,allow_nan=False),flush=True)
            if year!="all":
                monthly.extend(dict(asset=a.asset,version=v,month=m,net_points=n,net_usd=n*qty,trades=sum(t["month"]==m for t in ts)) for m,n in ms.items())
    pd.DataFrame(summaries).to_csv(a.out/"summary.csv",index=False)
    pd.DataFrame(monthly).to_csv(a.out/"monthly.csv",index=False)
    pd.DataFrame(coverage).to_csv(a.out/"coverage.csv",index=False)
    (a.out/"trades.json").write_text(json.dumps(trades,allow_nan=False))
    (a.out/"metadata.json").write_text(json.dumps(dict(asset=a.asset,windows=windows,calendar="UTC",native_1m=True,quantity=qty,fee_gst_per_side=.00059,monthly_attribution="entry month, same original methodology",boundary_policy="Original evaluation-end close proxy at end of each contiguous gap-free block/year; no position carried across missing month",funding="excluded",slippage="excluded",capital_constraints="not modeled; fixed quantity points conversion"),indent=2))
    print("RSI_COMPLETE_MONTHS_DONE",a.asset,len(summaries),flush=True)
if __name__=="__main__":main()
