"""Frozen swing quality winner: validation only, no tuning."""
import csv,gzip,hashlib,json,math
from datetime import datetime,timezone,timedelta
from decimal import Decimal as D
from pathlib import Path
import numpy as np
import research_rsi14_consistency_risk_2025 as risk
import research_rsi14_entry_quality_2025 as quality
import research_rsi14_simple_robustness_2025 as simple
from research_rsi14_80_20_2025 import TF,INSTRUMENT,dt,signal,Candle,IndicatorBook,spec,IndicatorRecorder,export_bundle
from research_rsi14_improvements_2025 import HOUR
ROOT=Path("data/delta_india/BTCUSD/1m")
IST=timezone.utc
START=int(datetime(2025,12,24,tzinfo=timezone.utc).timestamp())
EVAL=int(datetime(2026,1,1,tzinfo=timezone.utc).timestamp())
END=int(datetime(2026,11,27,tzinfo=timezone.utc).timestamp())
CUTOFF=int(datetime(2026,11,1,tzinfo=timezone.utc).timestamp())
MONTHS=[f"2026-{m:02d}" for m in range(1,12)]
OUT=Path("scratch/rsi_swing_best_frozen_2026")
def candles():
    meta=json.loads((ROOT/"manifest.json").read_text())
    parts=[p for p in meta["partitions"] if p["file"]=="2025-12.csv.gz" or p["file"].startswith("2026-")]
    assert len(parts)==12 and all(p["missing_minutes"]==0 for p in parts)
    expected=START
    for p in parts:
        path=ROOT/p["file"]
        assert hashlib.sha256(path.read_bytes()).hexdigest()==p["sha256_gzip"],path
        count=0;previous=-1
        with gzip.open(path,"rt") as f:
            for row in csv.DictReader(f):
                t=int(row["time"]);count+=1
                assert t%60==0 and t>previous
                previous=t
                if t<START:continue
                assert t==expected,(t,expected,path)
                expected+=60
                o,h,l,c,v=(D(row[k]) for k in ("open","high","low","close","volume"))
                assert all(x.is_finite() for x in (o,h,l,c,v))
                assert 0<l<=min(o,c)<=max(o,c)<=h and v>=0
                yield t,o,h,l,c,v
        assert count==p["observed_candles"]
    assert expected==END,(expected,END)
def load():
    # Identical indicator definitions and aggregation to the 2025 loader;
    # the last partial UTC hour is not submitted to the indicator book.
    book=IndicatorBook((spec("rsi",TF,period=14),spec("atr",TF,period=14),spec("ema",HOUR,period=50),spec("ema",TF,period=20),spec("supertrend.direction",TF,period=10,multiplier=3),spec("supertrend.line",TF,period=10,multiplier=3)),history_limit=2)
    rec=IndicatorRecorder(book)
    n=(END-START)//60;bars=np.empty((4,n),dtype=np.float64)
    signals=[];snapshots={};extra={};group=[];hour=[];prev=None;ema=None
    def val(name,tf,params):
        v=book.get(name,tf,params)[-1]
        return float(v) if v is not None else None
    for i,(t,o,h,l,c,v) in enumerate(candles()):
        bars[:,i]=[float(o),float(h),float(l),float(c)]
        group.append((o,h,l,c,v));hour.append((o,h,l,c,v));end=t+60
        if len(hour)==60:
            ca=Candle(INSTRUMENT,HOUR,dt(end-3600),dt(end),hour[0][0],max(x[1] for x in hour),min(x[2] for x in hour),hour[-1][3],sum(x[4] for x in hour))
            book.update(ca);rec.completed(ca);hour.clear();ema=val("ema",HOUR,{"period":50})
        if len(group)==15:
            ca=Candle(INSTRUMENT,TF,dt(end-900),dt(end),group[0][0],max(x[1] for x in group),min(x[2] for x in group),group[-1][3],sum(x[4] for x in group))
            book.update(ca);rec.completed(ca);group.clear();k=i+1
            r=book.get("rsi",TF,{"period":14})[-1]
            snapshots[k]=(val("atr",TF,{"period":14}),ema,float(ca.open),float(ca.close))
            extra[k]=(val("ema",TF,{"period":20}),val("supertrend.direction",TF,{"period":10,"multiplier":3}),val("supertrend.line",TF,{"period":10,"multiplier":3}),float(ca.high),float(ca.low),float(ca.close))
            d=signal(prev,r)
            if d and k<n and end>=EVAL:signals.append((k,d,float(r),float(ca.high),float(ca.low)))
            prev=r
    assert i+1==n and not group and not hour
    return bars,signals,snapshots,extra,rec
def summarize(trades,cost=0):
    months={k:dict(net=0.,trades=0,wins=0) for k in MONTHS};p=[];eq=peak=dd=0.
    for t in trades:
        k=datetime.fromisoformat(t["entry_utc"]).astimezone(IST).strftime("%Y-%m")
        n=t["net_points"]-cost;p.append(n);m=months[k]
        m["net"]+=n;m["trades"]+=1;m["wins"]+=n>0
        eq+=n;peak=max(peak,eq);dd=max(dd,peak-eq)
    gain=math.fsum(max(0,n) for n in p);loss=-math.fsum(min(0,n) for n in p);wins=sum(n>0 for n in p)
    return dict(accounting="realized",open_position=None,net=math.fsum(p),trades=len(p),wins=wins,win_rate=100*wins/len(p) if p else 0,profit_factor=gain/loss if loss else None,realized_drawdown_points=dd,profitable_months=sum(m["net"]>0 for m in months.values()),monthly_entry_attribution={k:m["net"] for k,m in months.items()},month_details=months,worst_month=min(m["net"] for m in months.values()),losing_months=sum(m["net"]<0 for m in months.values()),flat_months=sum(m["net"]==0 for m in months.values()))

def run():
    global MONTHS
    import research_rsi_swing_quality_combinations as frozen
    # Exact highest-profit 18/22 candidate, fixed before opening 2026.
    flags=(False,False,False,True,True,True)
    assert frozen.key(flags)=="body-strength+4h-trend+consolidation"
    risk.checks()
    quality.candles=candles
    bars,signals,snapshots,extra,rec=load()
    ind=quality.indicators(bars,snapshots)
    OUT.mkdir(parents=True,exist_ok=True)
    all_results={}
    for label,end in (("jan-oct",CUTOFF),("jan-nov26",END)):
        MONTHS=[f"2026-{m:02d}" for m in range(1,11 if end==CUTOFF else 12)]
        n=(end-START)//60;bb=bars[:,:n]
        sig=[s for s in signals if s[0]<n]
        ii=tuple(x[:n] if k<2 else x[:n//60+1] if k==4 else x[:n//15+1] for k,x in enumerate(ind))
        atr=ii[-1];ST=np.full(len(atr),np.nan);LINE=ST.copy()
        for minute,v in extra.items():
            if minute%15==0 and minute<=n:
                if v[1] is not None:ST[minute//15]=v[1]
                if v[2] is not None:LINE[minute//15]=v[2]
        cycles=frozen.build(bb,ii,sig,snapshots,extra)
        ts=frozen.replay(bb,ii,cycles,START,end,flags,ST,LINE,snapshots)
        for t in ts:assert EVAL<=int(datetime.fromisoformat(t["entry_utc"]).timestamp())<end
        s=summarize(ts);st=summarize(ts,50)
        s["stress"]=dict(net=st["net"],pf=st["profit_factor"],months=st["profitable_months"],monthly=st["monthly_entry_attribution"],dd=st["realized_drawdown_points"])
        s["input_minutes"]=(end-EVAL)//60
        s["gross"]=math.fsum(t["gross_points"] for t in ts)
        s["fees"]=math.fsum(t["fee_points"] for t in ts)
        s["sources"]={name:sum(t["signal_context"]["entry_source"]==name for t in ts) for name in ("original","swing-breakout")}
        s["meaningful_wins_over_50"]=sum(t["net_points"]>50 for t in ts)
        s["exit_counts"]={name:sum(t["exit_reason"]==name for t in ts) for name in sorted({t["exit_reason"] for t in ts})}
        all_results[label]=dict(flags=flags,summary=s,trades=ts)
        print("VALIDATION",json.dumps(dict(period=label,key=frozen.key(flags),**s),allow_nan=False))
    (OUT/"all_results.json").write_text(json.dumps(all_results,allow_nan=False,separators=(",",":")))
if __name__=="__main__":run()
