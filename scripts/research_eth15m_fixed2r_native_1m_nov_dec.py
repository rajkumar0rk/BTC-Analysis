"""Native exchange 1m only. Same prepare/replay functions as 2024/25.
Do not load, aggregate, filter against, or derive signals from 5s data.
"""
import argparse,hashlib,json
from pathlib import Path
import numpy as np
import pandas as pd
from research_eth15m_fixed2r_1m import prepare,replay
PIN="bd05394361404e524ef59bbc0047a00fd7dd1b7d"
START=int(pd.Timestamp("2026-11-05T00:00:00Z").timestamp())
END=int(pd.Timestamp("2026-12-06T12:01:00Z").timestamp())
WARMUP=int(pd.Timestamp("2026-10-01T00:00:00Z").timestamp())
COLS=["time","open","high","low","close","volume"]
def normalize(d):
    d=d[COLS].apply(pd.to_numeric,errors="raise").astype("float64")
    assert np.isfinite(d.to_numpy()).all()
    assert np.equal(d.time,np.floor(d.time)).all()
    d["time"]=d.time.astype("int64")
    assert np.all(d.time%60==0) and np.all(np.diff(d.time)>0)
    assert ((d.low>0)&(d.low<=d[["open","close"]].min(axis=1))&(d.high>=d[["open","close"]].max(axis=1))&(d.volume>=0)).all()
    d.index=pd.to_datetime(d.time,unit="s",utc=True)
    return d
def main():
    ap=argparse.ArgumentParser();ap.add_argument("--data",type=Path,required=True);ap.add_argument("--out",type=Path,required=True);a=ap.parse_args();a.out.mkdir(parents=True,exist_ok=True)
    directory=a.data/"data/delta_india/ETHUSD/1m"
    m=json.loads((directory/"manifest.json").read_text())
    assert m["symbol"]=="ETHUSD" and m["resolution"]=="1m"
    frames=[]
    for z in m["partitions"]:
        if z["file"][:7] not in ("2026-10","2026-11"):continue
        p=directory/z["file"];assert hashlib.sha256(p.read_bytes()).hexdigest()==z["sha256_gzip"],p
        d=normalize(pd.read_csv(p));assert len(d)==z["observed_candles"]
        frames.append(d)
    archive=pd.concat(frames)
    warm=archive[(archive.time>=WARMUP)&(archive.time<START)]
    assert np.array_equal(warm.time.to_numpy(),np.arange(WARMUP,START,60,dtype=np.int64))
    # This is the saved native API download, NOT the aggregated dataset or
    # the intersected dataset used in the earlier resolution comparison.
    source=a.data/"analysis/eth15m_fixed2r_resolution_compare"
    meta=json.loads((source/"metadata.json").read_text())
    assert meta["native_source"]=="Delta India exchange public 1m archive and direct endpoint"
    assert meta["coverage"]["native_missing"]==meta["coverage"]["download_errors"]==0
    p=source/"native_1m.csv.gz";native=normalize(pd.read_csv(p))
    assert np.array_equal(native.time.to_numpy(),np.arange(START,END,60,dtype=np.int64))
    overlap=archive[archive.time>=START]
    assert len(overlap)==meta["coverage"]["pinned_native_minutes"]
    np.testing.assert_allclose(native.loc[overlap.index,COLS].to_numpy(),overlap[COLS].to_numpy(),rtol=0,atol=1e-8)
    full=pd.concat([warm,native])
    assert np.array_equal(full.time.to_numpy(),np.arange(WARMUP,END,60,dtype=np.int64))
    # Exact annual signal logic; pre-period minutes are warm-up only.
    # A fresh $100 wallet and flat position at START, as in yearly runs.
    events={k:v for k,v in prepare(full).items() if START<=k<END}
    metadata=dict(data_commit=PIN,native_source=meta["native_source"],native_sha256=hashlib.sha256(p.read_bytes()).hexdigest(),rows=len(native),missing=0,overlap_verified=len(overlap),warmup_rows=len(warm),start_utc=str(native.index[0]),end_exclusive_utc=str(pd.to_datetime(END,unit="s",utc=True)),entry_signals=sum(v[0] is not None for v in events.values()),entry_delay_s=60,signal_timeframe="15m",execution_timeframe="1m",used_5s_data=False,capital=100,fee_gst=.00059,slippage=0,funding="excluded",liquidation="synthetic portfolio proxy")
    print("NATIVE_1M_DATA",json.dumps(metadata),flush=True)
    summaries=[];trades=[]
    for offer in (True,False):
        for path in ("adverse_first","favorable_first"):
            s,z=replay(native,events,3.,offer,path,"R",2.,False)
            summaries.append(s);trades.extend(z)
            print("NATIVE_1M_RESULT",json.dumps(s,default=str),flush=True)
    d=pd.DataFrame(summaries)
    d.to_csv(a.out/"summary.csv",index=False)
    pd.DataFrame(trades).to_csv(a.out/"trades.csv.gz",index=False,compression="gzip")
    (a.out/"metadata.json").write_text(json.dumps(metadata,indent=2))
    (a.out/"RESEARCH_REPORT.md").write_text("# ETH Fixed 2R — independent native 1m replay\n\nSame prepare and replay functions as annual 2024/2025 test. Native 1m prices and volume only; no 5s data, intersection or shared signals. Warm-up starts October 1; fresh wallet at November 5. Exact matched end December 6 12:01 UTC exclusive. OHLC execution proxy, zero slippage, synthetic liquidation, no funding.\n\n"+d.to_markdown(index=False)+"\n")
if __name__=="__main__":main()
