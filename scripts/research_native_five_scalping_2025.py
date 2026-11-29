"""Five frozen 2025 scalping candidates, shared native Color engine.
No optimization, no production changes. Costs/mark/funding are scenarios."""
import argparse,csv,gzip,hashlib,json
from pathlib import Path
from datetime import datetime,timedelta,timezone
from decimal import Decimal as D
from collections import deque,Counter
import numpy as np
import pandas as pd
from btc_analysis.contracts import *
from btc_analysis.backtest import BaseStrategy,run_backtest
from btc_analysis.margin import RiskBar
from btc_analysis.delta_2025 import Delta2025MarginProfile,START,END
from btc_analysis.serialization import to_wire
ROOT=Path("data/delta_india/BTCUSD")
MIN=Timeframe(60)
INST=Instrument("delta_india","BTCUSD",AssetClass.CRYPTO_PERPETUAL,"USD","USD",D(".5"),D(1),D(".001"))
Q=D(1000)  # 1000 contracts x .001 BTC = 1 BTC, points-normalized research
CAPITAL=D(1000000)
PARAMS={"ema":(3,400,250,None),"vwap":(5,300,250,None),"donchian":(3,500,250,None),"squeeze":(5,500,250,30),"sweep":(5,500,250,30)}
def digest(path):return hashlib.sha256(path.read_bytes()).hexdigest()
def dt(t):return datetime.fromtimestamp(int(t),timezone.utc)
def canon(x):return hashlib.sha256(json.dumps(x,sort_keys=True,separators=(",",":")).encode()).hexdigest()
def load(folder,step,manifest=None,series=None):
    frames=[];hashes={}
    for month in range(1,13):
        name=f"2025-{month:02d}.csv.gz";p=folder/name
        h=digest(p);hashes[name]=h
        f=pd.read_csv(p,dtype=str)
        if manifest is not None:
            row=next(x for x in manifest["partitions"] if x["file"]==name)
            assert h==row["sha256_gzip"] and len(f)==row["observed_candles"] and row["missing_minutes"]==0
        if series is not None:
            row=next(x for x in series["partitions"] if x["partition"].endswith("/"+name))
            assert len(f)==row["rows"]
        frames.append(f)
    f=pd.concat(frames,ignore_index=True);t=f.time.astype("int64").to_numpy()
    assert np.array_equal(t,np.arange(int(START.timestamp()),int(END.timestamp()),step)),str(folder)
    f.index=pd.to_datetime(t,unit="s",utc=True)
    return f,hashes
def signals(f,key,tf):
    x=f[["open","high","low","close","volume"]].astype(float)
    x["pv"]=(x.high+x.low+x.close)/3*x.volume
    b=x.resample(f"{tf}min").agg({"open":"first","high":"max","low":"min","close":"last","volume":"sum","pv":"sum"})
    c=b.close;o=b.open;h=b.high;l=b.low
    ph=h.shift(1).rolling(20).max();pl=l.shift(1).rolling(20).min()
    if key=="ema":
        e9=c.ewm(span=9,adjust=False).mean();e21=c.ewm(span=21,adjust=False).mean()
        up=(e9>e21)&(e9.shift()>e21.shift())&(c.shift()<e9.shift())&(c>e9)&(c>e21)
        dn=(e9<e21)&(e9.shift()<e21.shift())&(c.shift()>e9.shift())&(c<e9)&(c<e21)
        up.iloc[:100]=False;dn.iloc[:100]=False
    elif key=="vwap":
        day=b.index.normalize();vw=b.pv.groupby(day).cumsum()/b.volume.groupby(day).cumsum()
        same=pd.Series(day,index=b.index).eq(pd.Series(day,index=b.index).shift())
        up=same&(c.shift()<vw.shift())&(c>vw);dn=same&(c.shift()>vw.shift())&(c<vw)
    elif key=="donchian":up=c>ph;dn=c<pl
    elif key=="squeeze":
        mid=c.rolling(20).mean();sd=c.rolling(20).std(ddof=0);upper=mid+2*sd;lower=mid-2*sd
        width=(upper-lower)/mid
        # 20th smallest of the 100 widths preceding the prior width.
        cutoff=width.shift(2).rolling(100).apply(lambda a:np.partition(a,19)[19],raw=True)
        sq=width.shift()<=cutoff
        up=sq&(c>upper.shift());dn=sq&(c<lower.shift())
    elif key=="sweep":
        up=(l<pl)&(c>pl)&(c>o);dn=(h>ph)&(c<ph)&(c<o)
    else:raise ValueError(key)
    return {ts.to_pydatetime()+timedelta(minutes=tf):(1 if a else -1) for ts,a,b in zip(b.index,up,dn) if bool(a)!=bool(b) and ts.to_pydatetime()+timedelta(minutes=tf)<END}
def candles(f):
    for row in f[["time","open","high","low","close","volume"]].itertuples(index=False,name=None):
        when=dt(row[0]);yield Candle(INST,MIN,when,when+timedelta(minutes=1),*(D(v) for v in row[1:]))
def marks(f):
    for row in f[["time","open","high","low","close"]].itertuples(index=False,name=None):
        when=dt(row[0]);yield Candle(INST,MIN,when,when+timedelta(minutes=1),*(D(v) for v in row[1:]),D(0))
def main():
    ap=argparse.ArgumentParser();ap.add_argument("--strategy",choices=PARAMS,required=True);ap.add_argument("--offer",choices=("dated","none"),default="dated");a=ap.parse_args()
    tf,tp,sl,hold=PARAMS[a.strategy]
    tm=json.loads((ROOT/"1m/manifest.json").read_text());hm=json.loads((ROOT/"institutional/history_manifest.json").read_text())["series"]
    trade,th=load(ROOT/"1m",60,manifest=tm)
    mark,mh=load(ROOT/"institutional/history/mark_1m",60,series=hm["mark_1m"])
    fund,fh=load(ROOT/"institutional/history/funding_1h",3600,series=hm["funding_1h"])
    raw=[D(v) for v in fund.close]
    # Explicit research convention, not authenticated settlement records.
    # The series is treated as percent units, 8-hour quote, using last completed
    # hourly close; first hour uses its opening observation (not same-hour close).
    print("FUNDING_RAW",json.dumps({"min":str(min(raw)),"max":str(max(raw)),"sample":[str(v) for v in raw[:12]],"unit_assumption":"percent"}),flush=True)
    sig=signals(trade,a.strategy,tf)
    print("INPUT",json.dumps({"strategy":a.strategy,"offer":a.offer,"signals":len(sig),"trade":len(trade),"mark":len(mark),"funding_hours":len(fund)}),flush=True)
    profile=Delta2025MarginProfile("2025-dated-research",INST,START,END,"Explicit scenario: 1x cross collateral; not historical margin attestation",D(".1"),D(".05"),D(1000000),D(25),scalp_window_seconds=900 if a.offer=="dated" else 0,scalp_effective_start=START if a.offer=="dated" else None,scalp_effective_end=END if a.offer=="dated" else None)
    def risk():
        for m in marks(mark):
            when=m.open_utc;f=None
            if profile.is_funding_time(when):
                hour=int((when-START).total_seconds())//3600
                rate=(D(fund.open.iloc[0]) if hour==0 else raw[hour-1])/100
                f=profile.funding_from_rate(when,rate,m.open,"prior-hour-percent-mark-open",evidence="estimate")
                # Finite precision for repeating minute fractions; record actual used value.
                from dataclasses import replace
                f=replace(f,rate=f.rate.quantize(D("0.000000000000000001")))
            yield RiskBar(m,f)
    class Strategy(BaseStrategy):
        fixed_point_bracket=(D(sl),D(tp))
        def on_signal(self,c):
            s=sig.get(c.now_utc)
            if s and not c.position_quantity:
                c.submit(OrderIntent("entry-"+str(int(c.now_utc.timestamp())),INST,c.now_utc,Side.BUY if s>0 else Side.SELL,OrderType.MARKET,Q,"signal-"+a.strategy))
        def on_execution(self,c):
            if hold is not None and c.position_quantity and c.position_holding_minutes>=hold:
                c.submit(OrderIntent("time-"+str(int(c.now_utc.timestamp())),INST,c.now_utc,Side.SELL if c.position_quantity>0 else Side.BUY,OrderType.MARKET,abs(c.position_quantity),"time_exit",reduce_only=True))
    refs=(DatasetRef("trade-2025",INST,DataKind.OHLCV,MIN,START,END,canon(th),"Delta archived trade bars; hashed and gap checked",0,True),
          DatasetRef("mark-2025",INST,DataKind.MARK,MIN,START,END,canon(mh),"Delta archived mark bars; hashed and gap checked",0,True),
          DatasetRef("funding-estimate-2025",INST,DataKind.FUNDING,None,START,END,canon({"funding":fh,"mark":mh,"method":"previous-hour-close-percent/mark-open/dated/18dp"}),"Estimated prior-hour close, assumed percent and mark-open index proxy",0,True))
    cfg=BacktestConfig(StrategyRef(a.strategy,"frozen-five-v1",digest(Path(__file__)),canon({"tf":tf,"tp":tp,"sl":sl,"hold":hold,"offer":a.offer})),INST,refs,START,END,Timeframe(tf*60),MIN,CAPITAL,"USD",D(1),MarginMode.CROSS,CostModel(D(5),D(5),D(".18"),D(0),True,False,True,"all-taker-equivalent"),IntrabarPolicy.COLOR,"UTC","crypto-24x7")
    result=run_backtest(cfg,Strategy,lambda:candles(trade),linear_contract=True,dataset_manifest_sha256=refs[0].manifest_sha256,margin_profile=profile,risk_factory=risk,risk_manifest_sha256s=tuple(x.manifest_sha256 for x in refs[1:]))
    r=result.scenarios[0];trades=r.closed_trades
    wins=sum(t.net_pnl>0 for t in trades);g=sum((t.net_pnl for t in trades if t.net_pnl>0),D(0));loss=-sum((t.net_pnl for t in trades if t.net_pnl<0),D(0))
    summary=dict(strategy=a.strategy,offer=a.offer,signal_minutes=tf,tp=tp,sl=sl,hold=hold,engine=result.engine_version,bars=r.bars,signals=len(sig),trades=len(trades),wins=wins,win_rate=round(100*wins/len(trades),2) if trades else None,net=str(r.net_pnl),gross=str(r.gross_realized_pnl),fees_gst=str(r.fees+r.taxes),funding=str(r.funding_paid),pf=str(g/loss) if loss else None,drawdown_pct=str(r.max_event_drawdown_pct),positive_months=sum(m.pnl>0 for m in r.monthly),monthly=[str(m.pnl) for m in r.monthly],open_qty=str(r.open_quantity),liquidations=len(r.liquidations),funding_events=len(r.funding_records),exits=dict(Counter(t.exit_reason for t in trades)),observed_sha=r.observed_candle_sha256,risk_sha=r.risk_stream_sha256,initial_equity=str(CAPITAL),funding_estimate=True,limitations=result.limitations,source_hashes={"trade":th,"mark":mh,"funding":fh})
    assert r.bars==525600 and len(r.monthly)==12
    out=Path("native-five-output");out.mkdir(exist_ok=True)
    (out/"summary.json").write_text(json.dumps(summary,indent=2))
    (out/"closed-trades.json").write_text(json.dumps(to_wire(trades),separators=(",",":")))
    print("NATIVE_RESULT "+json.dumps({k:v for k,v in summary.items() if k not in ("source_hashes","limitations")},separators=(",",":")),flush=True)
if __name__=="__main__":main()
