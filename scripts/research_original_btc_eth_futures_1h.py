"""Original retired BTC/ETH 1h futures profile, independent portfolio proxy.
No orders or deployment; native Delta India 1m trade OHLC only.
"""
import argparse,hashlib,inspect,json,math
from pathlib import Path
import numpy as np
import pandas as pd
from research_eth15m_fixed2r_1m import load as load_eth, indicators,old_replay
from research_eth15m_stop_sweep_5s_20261206 import pre_liq_buffer
PIN="df4f16b5dfa81d90ce4ec8affdd69cef8038894c"
def read_partition(p,sha,n):
    assert hashlib.sha256(p.read_bytes()).hexdigest()==sha,str(p)
    f=pd.read_csv(p)[["time","open","high","low","close","volume"]]
    f=f.apply(pd.to_numeric,errors="raise")
    assert len(f)==n and np.isfinite(f.to_numpy()).all()
    assert (f.time%60==0).all() and (f.time.diff().dropna()>0).all()
    assert ((f.low>0)&(f.low<=f[["open","close"]].min(axis=1))&(f.high>=f[["open","close"]].max(axis=1))&(f.volume>=0)).all()
    f["time"]=f.time.astype("int64")
    return f
def load_btc(root):
    base=root/"data/delta_india/BTCUSD"
    archive=base/"2024_verified_archive"
    m=json.loads((archive/"manifest.json").read_text())
    parts=[read_partition(archive/"trade_1m"/(z["month"]+".csv.gz"),z["sha256"],z["observed"]) for z in m["months"] if z["series"]=="trade_1m"]
    m=json.loads((base/"1m/manifest.json").read_text())
    for z in m["partitions"]:
        parts.append(read_partition(base/"1m"/z["file"],z["sha256_gzip"],z["observed_candles"]))
    f=pd.concat(parts,ignore_index=True).sort_values("time")
    assert not f.time.duplicated().any()
    f.index=pd.to_datetime(f.time,unit="s",utc=True)
    return f
def prepare(f,weekdays=False):
    bars=f.resample("1h").agg(dict(open="first",high="max",low="min",close="last",volume="sum",time="count"))
    good=bars.time.eq(60).to_numpy();times=np.array([int(x.timestamp()) for x in bars.index]);available=set(f.time)
    events={};last_bad=-1
    for j in range(len(bars)):
        if not good[j]:last_bad=j;continue
        start=max(last_bad+1,j-999)
        if j-start+1<100:continue
        at=int(times[j])+3660
        if at not in available:continue
        v=indicators(bars.iloc[start:j+1]);x=v.iloc[-1];prev=int(v.dir.iloc[-2]);direction=int(x.dir)
        side="buy" if direction==prev==-1 and x.low<=x.ema and x.close>x.ema else "sell" if direction==prev==1 and x.high>=x.ema and x.close<x.ema else None
        s=dict(signal_close=float(x.close),atr14=float(x.atr14),side=side) if side and math.isfinite(float(x.atr14)) else None
        if weekdays and pd.Timestamp(at,unit="s",tz="UTC").tz_convert("Asia/Kolkata").weekday()>=5:s=None
        events[at]=(s,prev,direction)
    return events
def engine(asset):
    src=inspect.getsource(old_replay)
    def patch(a,b):
        nonlocal src
        assert src.count(a)==1,a
        src=src.replace(a,b)
    patch("+(0 if at_open else 5)","+(0 if at_open else 60)")
    patch("ts-t[i-1]>5","ts-t[i-1]>60")
    patch("held<=1800","held<=1620")
    patch('trailing_points("ETH",price,profile="legacy_15m")','trailing_points(ASSET,price,profile="ema20_st_1h_100_50")')
    patch("wallet<qty*price*.01+fee","wallet<11 or wallet<fee")
    patch("wallet,TICK,.20,1.","wallet,TICK,(.20 if ASSET=='ETH' else pre_liq_buffer('BTC',price,TICK,1.,80000.)),1.")
    patch("candidate=p['best']-sign*p['distance']","candidate=quantize_stop(p['best']-sign*p['distance'],TICK,'buy' if sign==1 else 'sell')") if "candidate=p['best']-sign*p['distance']" in src else patch('candidate=p["best"]-sign*p["distance"]','candidate=quantize_stop(p["best"]-sign*p["distance"],TICK,"buy" if sign==1 else "sell")')
    ns=dict(old_replay.__globals__,ASSET=asset,TICK=.5 if asset=="BTC" else .05,LOT=.001 if asset=="BTC" else .01,pre_liq_buffer=pre_liq_buffer)
    exec(compile(src,"original_hourly_replay","exec"),ns)
    return ns["replay"]
def main():
    ap=argparse.ArgumentParser();ap.add_argument("--data",type=Path,required=True);ap.add_argument("--out",type=Path,required=True);a=ap.parse_args();a.out.mkdir(parents=True,exist_ok=True)
    summaries=[];trades=[];monthly=[];coverage=[]
    for asset in ("BTC","ETH"):
        f=load_btc(a.data) if asset=="BTC" else load_eth(a.data)[0]
        if asset=="ETH":
            p=a.data/"analysis/eth15m_fixed2r_resolution_compare/native_1m.csv.gz"
            m=json.loads((a.data/"analysis/eth15m_fixed2r_native_1m_nov_dec/metadata.json").read_text())
            assert not m["used_5s_data"] and hashlib.sha256(p.read_bytes()).hexdigest()==m["native_sha256"]
            n=pd.read_csv(p);n.index=pd.to_datetime(n.time,unit="s",utc=True)
            old=f.loc[f.index.isin(n.index)]
            np.testing.assert_allclose(old[["time","open","high","low","close","volume"]].to_numpy(float),n.loc[old.index,["time","open","high","low","close","volume"]].to_numpy(float),rtol=0,atol=1e-8)
            f=pd.concat([f.loc[~f.index.isin(n.index)],n]).sort_index()
        assert not f.index.duplicated().any()
        print("HOURLY_DATA",asset,len(f),str(f.index[0]),str(f.index[-1]),flush=True)
        ev=prepare(f)
        replay=engine(asset)
        periods=[("2024","2024-01-01","2025-01-01"),("2025","2025-01-01","2026-01-01"),("2026","2026-01-01","2026-12-07"),("continuous","2024-01-01","2026-12-07"),("Nov5_Dec6","2026-11-05","2026-12-07")]
        periods.extend(("fresh_"+m.strftime("%Y-%m"),m,(m+pd.offsets.MonthBegin(1))) for m in pd.date_range("2024-01-01","2026-11-01",freq="MS",tz="UTC"))
        for period,start,end in periods:
            start=pd.Timestamp(start);end=pd.Timestamp(end)
            if start.tzinfo is None:start=start.tz_localize("UTC")
            if end.tzinfo is None:end=end.tz_localize("UTC")
            z=f.loc[(f.index>=start)&(f.index<end)]
            if z.empty:continue
            missing=int((end-start).total_seconds()/60)-len(z)
            coverage.append(dict(asset=asset,period=period,rows=len(z),missing=missing,start=str(z.index[0]),last=str(z.index[-1])))
            events={k:v for k,v in ev.items() if int(z.time.iloc[0])<=k<=int(z.time.iloc[-1])}
            for weekdays in (False,True):
                e={k:(None,v[1],v[2]) if weekdays and v[0] is not None and pd.Timestamp(k,unit="s",tz="UTC").tz_convert("Asia/Kolkata").weekday()>=5 else v for k,v in events.items()}
                for offer in (True,False):
                    for path in ("adverse_first","favorable_first"):
                        s,t=replay(z,e,2.,offer,path,"none",0.,True)
                        s.update(asset=asset,period=period,weekdays_only=weekdays,missing_minutes=missing,rows=len(z),signals=sum(v[0] is not None for v in e.values()),net_including_unrealized_proxy=round(s["net"]+s["open_unrealized"],4))
                        summaries.append(s)
                        for x in t:trades.append(dict(x,asset=asset,period=period,weekdays_only=weekdays))
                        if t:
                            d=pd.DataFrame(t);d["month"]=pd.to_datetime(d.exit_time,unit="s",utc=True).dt.strftime("%Y-%m")
                            for m,g in d.groupby("month"):monthly.append(dict(asset=asset,period=period,weekdays_only=weekdays,offer=offer,path=path,month=m,trades=len(g),wins=int((g.net>0).sum()),net=g.net.sum()))
                        if not period.startswith("fresh_"):print("HOURLY_RESULT",json.dumps(s,default=str),flush=True)
    d=pd.DataFrame(summaries);d.to_csv(a.out/"summary.csv",index=False)
    pd.DataFrame(trades).to_csv(a.out/"trades.csv.gz",index=False,compression="gzip")
    pd.DataFrame(monthly).to_csv(a.out/"monthly.csv",index=False)
    pd.DataFrame(coverage).to_csv(a.out/"coverage.csv",index=False)
    rows=[]
    for key,g in d[d.period.str.startswith("fresh_")&d.missing_minutes.eq(0)].groupby(["asset","weekdays_only","offer","path"]):
        asset,wd,offer,path=key
        x=dict(asset=asset,weekdays_only=bool(wd),offer=bool(offer),path=path,months=len(g),positive_months=int((g.net_including_unrealized_proxy>0).sum()),trades=int(g.trades.sum()),net=float(g.net_including_unrealized_proxy.sum()),worst_dd=float(g.max_closed_dd_pct.max()),liquidations=int(g.liquidations.sum()))
        rows.append(x);print("HOURLY_MONTHS",json.dumps(x),flush=True)
    pd.DataFrame(rows).to_csv(a.out/"fresh_month_summary.csv",index=False)
    (a.out/"metadata.json").write_text(json.dumps(dict(data_commit=PIN,profile="ema20_st_1h_100_50",capital=100,margin=10,notional_ceiling=1000,sl_atr=2,btc_trail=[100,50],eth_trail="scaled relative to entry and 80000 reference",entry_delay_s=60,fee_gst=.00059,offer_minutes=27,funding="excluded",slippage=0,limitations="Independent single-symbol portfolio liquidation proxy; not shared wallet simulation; trade OHLC not mark or bid ask; two paths, incomplete 2024; weekends excluded only on entries in sensitivity"),indent=2))
    (a.out/"RESEARCH_REPORT.md").write_text("# Original BTC and ETH 1H profile\n\nEMA20 reclaim and stable Supertrend, no volume/ATR filter, 2 ATR stop, 100/50 trailing scaled for ETH, reversal exit, no fixed TP. 27-minute fee waiver sensitivity. 1m trade OHLC proxy, independent $100 wallets; no funding, slippage or actual liquidation evidence. Both all-days original and IST weekday entry sensitivity. Monthly resets only complete months.\n\n"+d[~d.period.str.startswith("fresh_")].to_markdown(index=False)+"\n\n"+pd.DataFrame(rows).to_markdown(index=False))
    print("HOURLY_COMPLETE",len(d),flush=True)
if __name__=="__main__":main()
