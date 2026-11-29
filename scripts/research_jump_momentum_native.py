import argparse,csv,gzip,hashlib,json
from pathlib import Path
from datetime import datetime,timedelta,timezone
from decimal import Decimal as D
from collections import deque,Counter
from itertools import product
from numba import njit
import numpy as np
import pandas as pd
from btc_analysis.contracts import *
from btc_analysis.backtest import BaseStrategy,run_backtest
from btc_analysis.margin import RiskBar,MarginProfile,FundingSettlement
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

# Training uses only complete 2024 IST archive months, clipped to UTC hour grid.
# Test is calendar 2025. No 2026 files or candidate tuning on 2025.
def read_year(year):
    frames=[]; hashes={}
    if year==2024:
        folder=ROOT/"2024_verified_archive"
        manifest=json.loads((folder/"manifest.json").read_text())
        start=datetime(2024,3,1,tzinfo=timezone.utc);end=datetime(2024,12,31,18,tzinfo=timezone.utc)
        specs=[("trade_1m",60),("mark_1m",60),("funding_1h",3600)]
    else:
        start=START;end=END
        folder=ROOT
        tm=json.loads((ROOT/"1m/manifest.json").read_text())
        hm=json.loads((ROOT/"institutional/history_manifest.json").read_text())["series"]
        specs=[("1m",60),("institutional/history/mark_1m",60),("institutional/history/funding_1h",3600)]
    for path,step in specs:
        fs=[];hs={}
        for month in range(3 if year==2024 else 1,13):
            name=f"{year}-{month:02d}.csv.gz";p=folder/path/name
            h=digest(p);hs[name]=h;f=pd.read_csv(p,dtype=str)
            if year==2024:
                row=next(x for x in manifest["months"] if x["series"]==path and x["month"]==name[:7])
                assert row["missing"]==0 and len(f)==row["observed"] and h==row["sha256"],str(p)
            elif path=="1m":
                row=next(x for x in tm["partitions"] if x["file"]==name)
                assert h==row["sha256_gzip"] and row["missing_minutes"]==0 and len(f)==row["observed_candles"]
            else:
                row=next(x for x in hm[path.split("/")[-1]]["partitions"] if x["partition"].endswith("/"+name))
                assert len(f)==row["rows"]
            fs.append(f)
        f=pd.concat(fs,ignore_index=True);t=f.time.astype("int64")
        f=f[(t>=int(start.timestamp()))&(t<int(end.timestamp()))].reset_index(drop=True)
        t=f.time.astype("int64").to_numpy()
        assert np.array_equal(t,np.arange(int(start.timestamp()),int(end.timestamp()),step)),(year,path)
        f.index=pd.to_datetime(t,unit="s",utc=True);frames.append(f);hashes[path]=hs
    return start,end,*frames,hashes

def build_signals(f,tf,family,threshold):
    x=f[["open","high","low","close","volume"]].astype(float)
    b=x.resample(f"{tf}min").agg({"open":"first","high":"max","low":"min","close":"last","volume":"sum"})
    # Log close-to-close returns standardized using PREVIOUS 100 complete returns.
    ret=np.log(b.close/b.close.shift());sd=ret.shift().rolling(100).std(ddof=0)
    z=(ret/sd).where(sd>0)
    if family=="jump_reversal": s=-np.sign(z).where(z.abs()>=threshold,0)
    elif family=="jump_continuation": s=np.sign(z).where(z.abs()>=threshold,0)
    elif family=="volume_momentum":
        # Directional 3-bar return; above-average current volume (previous 100).
        mom=np.log(b.close/b.close.shift(3));ratio=b.volume/b.volume.shift().rolling(100).mean()
        s=np.sign(mom).where((ratio>=threshold)&(np.sign(ret)==np.sign(mom)),0)
    elif family=="volatility_momentum":
        mom=np.log(b.close/b.close.shift(3));short=ret.shift().rolling(10).std(ddof=0)
        s=np.sign(mom).where((short>=threshold*sd)&(np.sign(ret)==np.sign(mom)),0)
    else:raise ValueError(family)
    sig=np.zeros(len(f),dtype=np.int8)
    for ts,v in s.dropna().items():
        i=int((ts-f.index[0]).total_seconds())//60+tf
        if v and 0<=i<len(f):sig[i]=int(v)
    return sig

def rates_for(start,mark,fund,year):
    # Causal prior completed hourly close; first hour uses opening observation.
    raw=fund.close.astype(float).to_numpy()/100
    rate=np.zeros(len(mark));event=np.zeros(len(mark),dtype=np.bool_)
    for i,t in enumerate(mark.index):
        if year==2024 or t<pd.Timestamp("2025-09-08T12:00:00Z"):
            event[i]=True
            rate[i]=(float(fund.open.iloc[0])/100 if i//60==0 else raw[i//60-1])/480
        elif t.hour%8==0 and t.minute==0:
            event[i]=True;rate[i]=raw[i//60-1]
    return rate,event

@njit
def screen(tr,ma,rate,sig,months,tp,sl,hold):
    # Independent accelerated screening approximation. Shared native engine
    # must confirm the frozen winner; no offer and all-taker-equivalent fees.
    n=len(tr);i=0;net=0.;wins=0;count=0;gross=0.;fees=0.;funding=0.
    mon=np.zeros(12);pos=0
    while i<n:
        if sig[i]==0:i+=1;continue
        side=int(sig[i]);entry=tr[i,0]
        entry=np.ceil(entry*2)/2 if side>0 else np.floor(entry*2)/2
        stop=entry-side*sl;target=entry+side*tp;f=0.;exitp=0.;closed=False;j=i
        while j<n:
            if j>i:f+=side*rate[j]*ma[j,0]
            a=tr[j,0];m=ma[j,0]
            if j>i and hold>0 and j-i>=hold:exitp=a;closed=True
            elif side*(m-stop)<=0:exitp=a;closed=True
            elif side*(a-target)>=0:exitp=target;closed=True
            if not closed:
                lowfirst=tr[j,3]>a or (tr[j,3]==a and a-tr[j,2]<=tr[j,1]-a)
                first=2 if lowfirst else 1;second=1 if lowfirst else 2
                for k in (first,second,3):
                    b=tr[j,k];m1=ma[j,k]
                    fs=2.;ft=2.
                    if side*(m1-stop)<=0 and side*(m-stop)>0 and m1!=m:fs=(stop-m)/(m1-m)
                    if side*(b-target)>=0 and side*(a-target)<0 and b!=a:ft=(target-a)/(b-a)
                    if fs<=1 and fs<=ft:exitp=a+(b-a)*fs;closed=True;break
                    if ft<=1:exitp=target;closed=True;break
                    a=b;m=m1
            if closed:break
            j+=1
        if not closed:
            j=n-1;exitp=ma[j,3]
        exitp=np.floor(exitp*2)/2 if side>0 else np.ceil(exitp*2)/2
        g=side*(exitp-entry);fee=(entry+exitp)*.00059
        p=g-fee-f;gross+=g;fees+=fee;funding+=f;net+=p;mon[months[j]]+=p
        if closed:count+=1;wins+=p>0
        i=j+1
    return net,count,wins,gross,fees,funding,mon

def candles(f):
    for row in f[["time","open","high","low","close","volume"]].itertuples(index=False,name=None):
        when=dt(row[0]);yield Candle(INST,MIN,when,when+timedelta(minutes=1),*(D(v) for v in row[1:]))
def marks(f):
    for row in f[["time","open","high","low","close"]].itertuples(index=False,name=None):
        when=dt(row[0]);yield Candle(INST,MIN,when,when+timedelta(minutes=1),*(D(v) for v in row[1:]),D(0))

def native(year,data,family,tf,threshold,tp,sl,hold,offer=False):
    start,end,trade,mark,fund,hashes=data
    sig=build_signals(trade,tf,family,threshold)
    rate,event=rates_for(start,mark,fund,year)
    if year==2025:
        profile=Delta2025MarginProfile("dated-2025",INST,start,end,"Illustrative 1x cross collateral",D(".1"),D(".05"),D(1000000),D(25),scalp_window_seconds=900 if offer else 0,scalp_effective_start=start if offer else None,scalp_effective_end=end if offer else None)
    else:
        profile=MarginProfile("minute-2024",INST,start,end,"Illustrative 1x cross; minute funding estimate; no waiver",D(".1"),D(".05"),D(1000000),D(25),60)
    def risk():
        for i,m in enumerate(marks(mark)):
            f=FundingSettlement(m.open_utc,D(str(rate[i])).quantize(D("0.000000000000000001")),m.open,"estimate:prior-hour-percent-mark-open") if event[i] else None
            yield RiskBar(m,f)
    class Strategy(BaseStrategy):
        fixed_point_bracket=(D(sl),D(tp))
        def on_signal(self,c):
            i=int((c.now_utc-start).total_seconds())//60
            s=sig[i] if i<len(sig) else 0
            if s and not c.position_quantity:
                c.submit(OrderIntent("entry-"+str(i),INST,c.now_utc,Side.BUY if s>0 else Side.SELL,OrderType.MARKET,Q,"signal-"+family))
        def on_execution(self,c):
            if hold and c.position_quantity and c.position_holding_minutes>=hold:
                c.submit(OrderIntent("time-"+str(int(c.now_utc.timestamp())),INST,c.now_utc,Side.SELL if c.position_quantity>0 else Side.BUY,OrderType.MARKET,abs(c.position_quantity),"time_exit",reduce_only=True))
    refs=(DatasetRef("trade",INST,DataKind.OHLCV,MIN,start,end,canon(hashes),"Gap-checked Delta trade archive",0,True),
          DatasetRef("mark",INST,DataKind.MARK,MIN,start,end,canon({"mark":hashes}),"Gap-checked mark archive",0,True),
          DatasetRef("funding-estimate",INST,DataKind.FUNDING,None,start,end,canon({"fund":hashes,"method":"prior-hour-percent-mark-open"}),"Estimated funding, not actual settlement evidence",0,True))
    cfg=BacktestConfig(StrategyRef(family,"v1",digest(Path(__file__)),canon([tf,threshold,tp,sl,hold,offer])),INST,refs,start,end,Timeframe(tf*60),MIN,CAPITAL,"USD",D(1),MarginMode.CROSS,CostModel(D(5),D(5),D(".18"),D(0),True,False,True,"all-taker-equivalent"),IntrabarPolicy.COLOR,"UTC","crypto-24x7")
    r=run_backtest(cfg,Strategy,lambda:candles(trade),linear_contract=True,dataset_manifest_sha256=refs[0].manifest_sha256,margin_profile=profile,risk_factory=risk,risk_manifest_sha256s=tuple(x.manifest_sha256 for x in refs[1:])).scenarios[0]
    trades=r.closed_trades;wins=sum(t.net_pnl>0 for t in trades);g=sum((t.net_pnl for t in trades if t.net_pnl>0),D(0));loss=-sum((t.net_pnl for t in trades if t.net_pnl<0),D(0))
    summary=dict(year=year,family=family,tf=tf,threshold=threshold,tp=tp,sl=sl,hold=hold,offer=offer,bars=r.bars,signals=int(np.count_nonzero(sig)),trades=len(trades),win_rate=round(100*wins/len(trades),2) if trades else None,net=str(r.net_pnl),gross=str(r.gross_realized_pnl),fees=str(r.fees+r.taxes),funding=str(r.funding_paid),pf=str(g/loss) if loss else None,dd=str(r.max_event_drawdown_pct),positive_months=sum(m.pnl>0 for m in r.monthly),months=len(r.monthly),monthly=[str(m.pnl) for m in r.monthly],open_qty=str(r.open_quantity),liquidations=len(r.liquidations),observed_sha=r.observed_candle_sha256,risk_sha=r.risk_stream_sha256,start=start.isoformat(),end=end.isoformat())
    print("NATIVE_RESULT "+json.dumps(summary,separators=(",",":")),flush=True)
    return summary,to_wire(trades)
def main():
    ap=argparse.ArgumentParser();ap.add_argument("--family",required=True);ap.add_argument("--tf",required=True,type=int);a=ap.parse_args()
    d=read_year(2024);start,end,tr,ma,fu,hashes=d;rate,_=rates_for(start,ma,fu,2024)
    t=tr[["open","high","low","close"]].astype(float).to_numpy();m=ma[["open","high","low","close"]].astype(float).to_numpy()
    months=tr.index.month.to_numpy(dtype=np.int64)-1
    thresholds=(3,4,5,6) if a.family.startswith("jump_") else (1.5,2,3) if a.family=="volume_momentum" else (1.25,1.5,2)
    grid=[]
    for z in thresholds:
        sig=build_signals(tr,a.tf,a.family,z)
        for tp,sl,hold in product((200,300,400,500),(150,250,500),(a.tf,0)):
            r=screen(t,m,rate,sig,months,tp,sl,hold)
            grid.append(dict(threshold=z,tp=tp,sl=sl,hold=hold,net=float(r[0]),trades=int(r[1]),win_rate=100*int(r[2])/int(r[1]) if r[1] else None,gross=float(r[3]),fees=float(r[4]),funding=float(r[5]),positive_months=int(np.sum(r[6]>0)),monthly=r[6].tolist()))
    eligible=[x for x in grid if x["trades"]>=100]
    # Predeclared minimum 100 training trades; rank by net only, not month count.
    best=max(eligible or grid,key=lambda x:(x["net"],x["trades"]))
    print("SCREEN_RESULT "+json.dumps(dict(family=a.family,tf=a.tf,combinations=len(grid),eligible=len(eligible),profitable=sum(x["net"]>0 for x in grid),best=best)),flush=True)
    out=Path("jump-output");out.mkdir(exist_ok=True)
    (out/"screen.json").write_text(json.dumps(grid))
    summaries=[]
    for year,data,offer in [(2024,d,False),(2025,read_year(2025),False)]:
        s,trades=native(year,data,a.family,a.tf,best["threshold"],best["tp"],best["sl"],best["hold"],offer)
        summaries.append(s);(out/f"trades-{year}.json").write_text(json.dumps(trades))
    (out/"summary.json").write_text(json.dumps(summaries,indent=2))
if __name__=="__main__":main()
