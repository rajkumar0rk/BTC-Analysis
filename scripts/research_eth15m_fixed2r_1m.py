"""Replay the deployed ETH Fixed 2R paper strategy on authentic Delta 1m.
No optimization; 15m causal signals, next observable minute after +10s delay.
Trade OHLC barrier proxies, both intrabar paths; fees/offer sensitivity.
"""
import argparse,hashlib,json,math,inspect
from pathlib import Path
import numpy as np
import pandas as pd
from research_eth15m_stop_sweep_5s_20261206 import indicators
from research_eth15m_sltp_5s_20261206 import replay as old_replay
PIN="059af76cb94e7b1749b948419331f0d5cc2d96a0"
# Reuse the parity-tested fixed-R engine, changing only resolution.
src=inspect.getsource(old_replay)
assert src.count('+(0 if at_open else 5)')==1 and src.count('ts-t[i-1]>5')==1
src=src.replace('+(0 if at_open else 5)','+(0 if at_open else 60)').replace('ts-t[i-1]>5','ts-t[i-1]>60')
# At the 1m resolution, a stop or liquidation on an adverse gap remains
# priced at observable open. Do not create fills inside missing minutes.
ns=dict(old_replay.__globals__)
exec(compile(src,"fixed2r_1m_replay","exec"),ns)
replay=ns["replay"]
def load(root):
    base=root/"data/delta_india";frames=[];coverage=[]
    def partition(path,sha,rows,start,end):
        assert hashlib.sha256(path.read_bytes()).hexdigest()==sha,path.name
        d=pd.read_csv(path)
        assert len(d)==rows,(path,rows,len(d))
        cols=["time","open","high","low","close","volume"]
        d=d[cols].apply(pd.to_numeric,errors="raise").astype({k:"float64" for k in cols})
        assert np.isfinite(d.to_numpy(dtype=np.float64)).all(),path.name
        assert np.equal(d.time,np.floor(d.time)).all(),path.name
        d["time"]=d.time.astype("int64")
        t=d.time.to_numpy(dtype=np.int64)
        assert np.all(t%60==0) and np.all(np.diff(t)>0)
        assert not len(t) or (t[0]>=start and t[-1]<end)
        assert np.isfinite(d.to_numpy(dtype=np.float64)).all()
        assert ((d.low>0)&(d.low<=d[["open","close"]].min(axis=1))&(d.high>=d[["open","close"]].max(axis=1))&(d.volume>=0)).all()
        return d
    for p in sorted((base/"2024_recovery_candidates/ETHUSD").glob("2024-*/manifest.json")):
        m=json.loads(p.read_text());assert m["symbol"]=="ETHUSD"
        z=next(x for x in m["series"] if x["series"]=="trade_1m")
        start=int(pd.Timestamp(z["utc_start"]).timestamp());end=int(pd.Timestamp(z["utc_end_exclusive"]).timestamp())
        d=partition(p.parent/z["file"],z["sha256"],z["observed"],start,end)
        coverage.append(dict(month=m["month"],expected=z["expected"],observed=len(d),missing=z["expected"]-len(d)))
        if len(d):frames.append(d)
    directory=base/"ETHUSD/1m";m=json.loads((directory/"manifest.json").read_text())
    assert m["symbol"]=="ETHUSD" and m["resolution"]=="1m"
    for z in m["partitions"]:
        start=int(pd.Timestamp(z["utc_start"]).timestamp());end=int(pd.Timestamp(z["utc_end_exclusive"]).timestamp())
        d=partition(directory/z["file"],z["sha256_gzip"],z["observed_candles"],start,end)
        coverage.append(dict(month=z["file"][:7],expected=z["expected_minutes"],observed=len(d),missing=z["expected_minutes"]-len(d)))
        frames.append(d)
    f=pd.concat(frames,ignore_index=True).sort_values("time").reset_index(drop=True)
    assert not f.time.duplicated().any()
    f.index=pd.to_datetime(f.time,unit="s",utc=True)
    return f,pd.DataFrame(coverage)
def prepare(f):
    bars=f.resample("15min").agg(dict(open="first",high="max",low="min",close="last",volume="sum",time="count"))
    valid=bars.time.eq(15).to_numpy();ts=np.array([int(x.timestamp()) for x in bars.index],dtype=np.int64)
    available=set(f.time.to_numpy());events={};last_bad=-1
    for j in range(len(bars)):
        if not valid[j]:last_bad=j;continue
        start=max(last_bad+1,j-999)
        if j-start+1<100:continue
        # Original bot waits 10 seconds after candle close. With 1m OHLC,
        # use the next full observable minute (+60s) rather than peek into
        # the minute containing +10s. Reject missing entry minutes.
        at=int(ts[j])+900+60
        if at not in available:continue
        v=indicators(bars.iloc[start:j+1]);x=v.iloc[-1];prev=int(v.dir.iloc[-2]);direction=int(x.dir)
        s=None
        if all(math.isfinite(float(x[k])) for k in ("ema","atr14","atr_ratio","volume_ratio")) and x.atr_ratio>=1 and x.volume_ratio>=1.5:
            side="buy" if direction==prev==-1 and x.low<=x.ema and x.close>x.ema else "sell" if direction==prev==1 and x.high>=x.ema and x.close<x.ema else None
            if side:s=dict(signal_close=float(x.close),atr14=float(x.atr14),side=side)
        events[at]=(s,prev,direction)
        if j%5000==0:print("FIXED2R_SIGNAL_PROGRESS",j,len(bars),flush=True)
    return events
def main():
    p=argparse.ArgumentParser();p.add_argument("--data",type=Path,required=True);p.add_argument("--out",type=Path,required=True);a=p.parse_args()
    a.out.mkdir(parents=True,exist_ok=True)
    f,coverage=load(a.data);coverage.to_csv(a.out/"coverage.csv",index=False)
    print("FIXED2R_DATA",json.dumps(dict(rows=len(f),first=str(f.index[0]),last=str(f.index[-1]),missing=int(coverage.missing.sum()))),flush=True)
    events=prepare(f)
    summary=[];trades=[];monthly=[]
    for period,start,end in (("2024","2024-01-01","2025-01-01"),("2025","2025-01-01","2026-01-01"),("2024_2025","2024-01-01","2026-01-01"),("2026_partial","2026-01-01","2027-01-01")):
        z=f.loc[(f.index>=pd.Timestamp(start,tz="UTC"))&(f.index<pd.Timestamp(end,tz="UTC"))]
        ev={k:v for k,v in events.items() if int(z.time.iloc[0])<=k<=int(z.time.iloc[-1])}
        for offer in (True,False):
            for order in ("adverse_first","favorable_first"):
                s,t=replay(z,ev,3.,offer,order,"R",2.,False)
                assert s["trailing"] is False
                s.update(period=period,rows=len(z),start=str(z.index[0]),last=str(z.index[-1]),entry_signals=sum(v[0] is not None for v in ev.values()))
                df=pd.DataFrame(t)
                if len(df):
                    df["period"]=period;df["month"]=pd.to_datetime(df.exit_time,unit="s",utc=True).dt.strftime("%Y-%m")
                    for month,g in df.groupby("month"):
                        monthly.append(dict(period=period,offer=offer,path=order,month=month,trades=len(g),wins=int((g.net>0).sum()),net=g.net.sum(),fees=g.fees.sum(),gap_trades=int(g.uncertain_gap.sum())))
                    s["positive_months"]=int((df.groupby("month").net.sum()>0).sum())
                    s["traded_months"]=df.month.nunique()
                    s["gap_affected_trades"]=int(df.uncertain_gap.sum())
                    trades.extend(df.to_dict("records"))
                else:s.update(positive_months=0,traded_months=0,gap_affected_trades=0)
                summary.append(s);print("FIXED2R_RESULT",json.dumps(s,default=str),flush=True)
    d=pd.DataFrame(summary);d.to_csv(a.out/"summary.csv",index=False)
    pd.DataFrame(trades).to_csv(a.out/"trades.csv.gz",index=False,compression="gzip")
    pd.DataFrame(monthly).to_csv(a.out/"monthly.csv",index=False)
    (a.out/"metadata.json").write_text(json.dumps(dict(data_commit=PIN,capital=100,margin=10,leverage_ceiling=100,sl_atr=3,tp_R=2,fee_gst_each_side=.00059,funding="excluded matches paper bot",slippage=0,entry_delay_s=60,execution_proxy="trade OHLC, not historical mark/BBO",gap_policy="no fabricated candles; exposed trades flagged; indicators reset after gaps"),indent=2))
    (a.out/"RESEARCH_REPORT.md").write_text("# ETH Futures 15M Fixed 2R — 1m execution\n\nPinned Delta India trade OHLCV. 15m completed bars, EMA20 reclaim with same Supertrend direction, ATR ratio >=1 and volume ratio >=1.5. 3 ATR14 stop, 2R target from nominal stop, Supertrend reversal, no trailing. $100 paper wallet, $10 sizing margin, 100x ceiling; synthetic portfolio risk, not actual liquidation. Fees include GST, offer scenario assumes exit waiver within 30 minutes. Entry next full minute after the bot's 10s finalization delay. Both intraminute path orders, no funding (matches deployed bot), no actual bid/ask, spread, slippage or depth. 2024 incomplete; gaps and exposed trades flagged. 2026 partial. Independent starting wallet per period; continuous 2024–25 also shown.\n\n"+d.to_markdown(index=False)+"\n")
if __name__=="__main__":main()
