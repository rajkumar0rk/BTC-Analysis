"""Compare Fixed 2R at two resolutions on the SAME pinned trade stream.
Common complete minutes and identical signal events/entry timestamps isolate
execution resolution. Original 5s +10s baseline is reported separately.
"""
import argparse,json
from pathlib import Path
import numpy as np
import pandas as pd
from research_eth15m_stop_sweep_5s_20261206 import load,prepare,DATA_COMMIT
from research_eth15m_sltp_5s_20261206 import replay as replay5
from research_eth15m_fixed2r_1m import replay as replay60

def main():
    p=argparse.ArgumentParser();p.add_argument("--data",type=Path,required=True);p.add_argument("--out",type=Path,required=True);a=p.parse_args()
    a.out.mkdir(parents=True,exist_ok=True)
    original=load(a.data)
    events_original=prepare(original)
    # Reject partial first/last minutes and internal missing 5s samples.
    grouped=original.resample("1min").agg(dict(open="first",high="max",low="min",close="last",volume="sum",time="count"))
    complete=grouped.time.eq(12)
    minute=grouped.loc[complete].copy()
    minute["time"]=np.array([int(x.timestamp()) for x in minute.index],dtype=np.int64)
    common=original.loc[original.index.floor("min").isin(minute.index)].copy()
    assert len(common)==12*len(minute)
    assert len(common)>0 and (common.time%5==0).all() and (minute.time%60==0).all()
    # Prove identical complete 15m input bars and build indicators once.
    agg=dict(open="first",high="max",low="min",close="last",volume="sum",time="count")
    b5=common.resample("15min").agg(agg)
    b60=minute.resample("15min").agg(agg)
    assert b5.time.eq(180).equals(b60.time.eq(15))
    valid=b5.time.eq(180)
    np.testing.assert_allclose(b5.loc[valid,["open","high","low","close","volume"]].to_numpy(float),b60.loc[valid,["open","high","low","close","volume"]].to_numpy(float),rtol=1e-12,atol=1e-8)
    events_common=prepare(common)
    common_times=set(minute.time)
    aligned={t+50:v for t,v in events_common.items() if t+50 in common_times}
    assert all(t%60==0 for t in aligned)
    assert len(aligned)>0
    # Same +60s entry prices at both resolutions, prior +10s event merely
    # shifted forward. No future signal is introduced.
    a5=common.set_index("time").open;a60=minute.set_index("time").open
    np.testing.assert_array_equal(a5.loc[list(aligned)].to_numpy(),a60.loc[list(aligned)].to_numpy())
    runs=[("original_5s_10s_delay",original,events_original,replay5),
          ("common_5s_10s_delay",common,events_common,replay5),
          ("aligned_5s",common,aligned,replay5),
          ("aligned_1m",minute,aligned,replay60)]
    results=[];trades=[];pairs=[]
    for offer in (True,False):
        for order in ("adverse_first","favorable_first"):
            by={}
            for name,data,events,engine in runs:
                s,z=engine(data,events,3.,offer,order,"R",2.,False)
                s.update(model=name,rows=len(data),start=str(data.index[0]),last=str(data.index[-1]),entry_signals=sum(v[0] is not None for v in events.values()))
                results.append(s);by[name]=(s,z)
                trades.extend(dict(x,model=name) for x in z)
                print("RESOLUTION_RESULT",json.dumps(s,default=str),flush=True)
            s5,t5=by["aligned_5s"];s60,t60=by["aligned_1m"]
            m5={x["entry_time"]:x for x in t5};m60={x["entry_time"]:x for x in t60}
            for ts in sorted(set(m5)|set(m60)):
                x=m5.get(ts);y=m60.get(ts)
                pairs.append(dict(offer=offer,path=order,entry_time=ts,side=(x or y)["side"],matched=x is not None and y is not None,entry_5s=x["entry"] if x else None,entry_1m=y["entry"] if y else None,exit_5s=x["exit"] if x else None,exit_1m=y["exit"] if y else None,reason_5s=x["reason"] if x else None,reason_1m=y["reason"] if y else None,exit_time_5s=x["exit_time"] if x else None,exit_time_1m=y["exit_time"] if y else None,net_5s=x["net"] if x else None,net_1m=y["net"] if y else None,delta_net=(y["net"]-x["net"]) if x and y else None))
            print("RESOLUTION_COMPARISON",json.dumps(dict(offer=offer,path=order,net_5s=s5["net"],net_1m=s60["net"],delta_net=round(s60["net"]-s5["net"],4),trades_5s=s5["trades"],trades_1m=s60["trades"],matched_entries=len(set(m5)&set(m60)),only_5s=len(set(m5)-set(m60)),only_1m=len(set(m60)-set(m5)))),flush=True)
    d=pd.DataFrame(results)
    d.to_csv(a.out/"summary.csv",index=False)
    pd.DataFrame(trades).to_csv(a.out/"trades.csv.gz",index=False,compression="gzip")
    pd.DataFrame(pairs).to_csv(a.out/"trade_comparison.csv",index=False)
    meta=dict(data_commit=DATA_COMMIT,original_5s_rows=len(original),common_5s_rows=len(common),common_1m_rows=len(minute),removed_5s_rows=len(original)-len(common),incomplete_minutes=int((~complete).sum()),start_utc=str(minute.index[0]),end_exclusive_utc=str(minute.index[-1]+pd.Timedelta(minutes=1)),aligned_events=len(aligned),aligned_signals=sum(v[0] is not None for v in aligned.values()),common_entry_delay_seconds=60,original_entry_delay_seconds=10,identical_15m_bars=True,identical_entry_prices=True,fee_gst=.00059,funding="excluded",slippage=0)
    (a.out/"metadata.json").write_text(json.dumps(meta,indent=2))
    (a.out/"RESEARCH_REPORT.md").write_text("# ETH Fixed 2R: same-period 5s vs 1m\n\nIdentical source; discard minutes missing any 5s candle from both controlled runs. Compare matched signals and identical +60s entry times, with +10s original 5s baselines separately to isolate delay effects. Both intrabar path assumptions, both fee scenarios. $100 initial capital, $10 margin sizing, 100x ceiling, 3 ATR stop, nominal 2R TP, Supertrend exit. Trade OHLC proxy for marks/fills, no spread/depth/funding/slippage. Gaps and open trades reported; no fabricated candles.\n\n"+d.to_markdown(index=False)+"\n")
    print("RESOLUTION_COMPLETE",json.dumps(meta),flush=True)
if __name__=="__main__":main()
