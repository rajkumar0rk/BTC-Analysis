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
from btc_analysis.contracts import Instrument,AssetClass
from numba import njit
from research_rsi14_trade_management import ratchet
from research_rsi14_depth_stability import FEE,tighten
import research_rsi_swing_quality_combinations as frozen
INSTRUMENT=Instrument("delta_india","ETHUSD",AssetClass.CRYPTO_PERPETUAL,"USD","USD",D("0.05"),D("1"),D("0.01"))
ROOT=Path("data/delta_india/ETHUSD/1m")
IST=timezone.utc
START=int(datetime(2025,12,24,tzinfo=timezone.utc).timestamp())
EVAL=int(datetime(2026,1,1,tzinfo=timezone.utc).timestamp())
END=int(datetime(2026,11,27,tzinfo=timezone.utc).timestamp())
CUTOFF=int(datetime(2026,11,1,tzinfo=timezone.utc).timestamp())
MONTHS=[f"2026-{m:02d}" for m in range(1,12)]
OUT=Path("scratch/eth_swing_frozen_transfer")
def candles():
    meta=json.loads((ROOT/"manifest.json").read_text())
    parts=[p for p in meta["partitions"] if datetime.fromisoformat(p["utc_end_exclusive"]).timestamp()>START and datetime.fromisoformat(p["utc_start"]).timestamp()<END]
    assert parts and all(p["missing_minutes"]==0 for p in parts)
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

@njit
def execute_eth(O,H,L,C,atr,ST,LINE,i,d,be,trail_mult,style,mode,risk_points,activation,tick):
    ep=O[i];stop=ep-d*risk_points;act=ep+d*activation;best=ep;armed=-1;partial=0.;part_j=-1
    due=((i+14)//15)*15+120
    lock=ep*(d+FEE)/(d-FEE)
    lock=math.ceil(lock/tick)*tick if d==1 else math.floor(lock/tick)*tick
    mfe=mae=0.
    for j in range(i,len(O)):
        o,h,l,c=O[j],H[j],L[j],C[j]
        if d*(o-stop)<=0:
            mae=max(mae,-d*(o-ep));return j,o,2 if armed>=0 else 3 if d*(stop-ep)>=0 else 1,stop,armed,mfe,mae,partial,part_j
        if j==due:
            if mode==1 and max(mfe,d*(o-ep))<500:return j,o,5,stop,armed,mfe,mae,partial,part_j
            if mode==2 and d*(o-ep)<0:partial=o;part_j=j
        k=j//15;distance=risk_points
        if trail_mult>0 and np.isfinite(atr[k]) and atr[k]>0:distance=math.ceil(trail_mult*atr[k]/tick)*tick
        mfe=max(mfe,d*(o-ep));mae=max(mae,-d*(o-ep))
        if d*(o-best)>0:best=o
        stop=tighten(stop,best,ep,d,be,False,lock)
        if armed<0 and d*(o-act)>=0:armed=j
        if armed>=0:stop=ratchet(stop,best,d,distance,style,ST[k],LINE[k])
        if d*(o-stop)<=0:return j,o,2 if armed>=0 else 3,stop,armed,mfe,mae,partial,part_j
        seq=(o,l,h,c) if c>o or (c==o and o-l<=h-o) else (o,h,l,c)
        for k2 in range(3):
            a,z=seq[k2],seq[k2+1]
            if d*(z-a)<0:
                if d*(a-stop)>=0 and d*(z-stop)<=0:
                    mae=max(mae,-d*(stop-ep))
                    return j,stop,2 if armed>=0 else 3 if d*(stop-ep)>=0 else 1,stop,armed,mfe,mae,partial,part_j
                mae=max(mae,-d*(z-ep))
            elif d*(z-a)>0:
                mfe=max(mfe,d*(z-ep))
                if d*(z-best)>0:best=z
                stop=tighten(stop,best,ep,d,be,False,lock)
                if armed<0 and d*(z-act)>=0:armed=j
                if armed>=0:stop=ratchet(stop,best,d,distance,style,ST[k],LINE[k])
    return len(O)-1,C[-1],4,stop,armed,mfe,mae,partial,part_j

def replay_eth(bars,ind,cycles,start,end,flags,ST,LINE,snapshots,mode):
    O,H,L,C=bars;atr=ind[-1];out=[];free=0
    for trigger,d,rv,until,old,base,events,continuation in cycles:
        if free>=until:continue
        options=[]
        if base and base[1]>=free:options.append((base[0],0))
        for raw,ri,conditions in events:
            if raw<free or not all(not flag or ok for flag,ok in zip(flags[1:],conditions)):continue
            i=ri if flags[0] else raw
            if i>=free:options.append((i,1))
        if not options:continue
        i,idx=min(options);ep=float(O[i])
        if mode=="literal":
            risk,be,act,tick=1000.,750.,3000.,.5
        else:
            tick=.05
            risk=math.ceil(ep*(1000/80000)/tick)*tick
            be=math.ceil(ep*(750/80000)/tick)*tick
            act=math.ceil(ep*(3000/80000)/tick)*tick
        j,xp,reason,stop,armed,mfe,mae,_,_=execute_eth(O,H,L,C,atr,ST,LINE,i,d,be,3.,0,0,risk,act,tick)
        free=j+1;gross=d*(xp-ep);fee=(ep+xp)*FEE
        out.append(dict(entry_utc=dt(start+i*60).isoformat(),exit_utc=dt(end if reason==4 else start+j*60).isoformat(),side=d,entry_price=ep,exit_price=float(xp),gross_points=float(gross),fee_points=float(fee),net_points=float(gross-fee),exit_reason={1:"Initial SL",2:"Trailing SL",3:"Profit protection",4:"Evaluation end"}[reason],signal_context=dict(risk_points=float(risk),entry_atr=float(atr[i//15]),mfe=float(mfe),mae=float(mae),entry_source="original" if idx==0 else "swing-breakout")))
    return out

def run():
    global START,EVAL,END,MONTHS
    flags=(False,False,False,True,True,True)
    assert frozen.key(flags)=="body-strength+4h-trend+consolidation"
    risk.checks();OUT.mkdir(parents=True,exist_ok=True)
    results={}
    for year in (2025,2026):
        START=int(datetime(2025,1,1,tzinfo=timezone.utc).timestamp()) if year==2025 else int(datetime(2025,12,24,tzinfo=timezone.utc).timestamp())
        EVAL=int(datetime(year,1,1,tzinfo=timezone.utc).timestamp())
        END=int(datetime(2026,1,1,tzinfo=timezone.utc).timestamp()) if year==2025 else int(datetime(2026,11,18,tzinfo=timezone.utc).timestamp())
        MONTHS=[f"{year}-{m:02d}" for m in range(1,13 if year==2025 else 12)]
        quality.candles=candles
        bars,signals,snapshots,extra,rec=load();ind=quality.indicators(bars,snapshots)
        atr=ind[-1];ST=np.full(len(atr),np.nan);LINE=ST.copy()
        for minute,v in extra.items():
            if minute%15==0:
                if v[1] is not None:ST[minute//15]=v[1]
                if v[2] is not None:LINE[minute//15]=v[2]
        cycles=frozen.build(bars,ind,signals,snapshots,extra)
        for mode in ("literal","percent-scaled"):
            ts=replay_eth(bars,ind,cycles,START,END,flags,ST,LINE,snapshots,mode)
            if mode=="literal":
                old=frozen.replay(bars,ind,cycles,START,END,flags,ST,LINE,snapshots)
                assert [(t["entry_utc"],t["exit_utc"],t["net_points"]) for t in ts]==[(t["entry_utc"],t["exit_utc"],t["net_points"]) for t in old]
            assert all(EVAL<=int(datetime.fromisoformat(t["entry_utc"]).timestamp())<END for t in ts)
            ss=summarize(ts);st=summarize([dict(t,net_points=t["net_points"]-t["entry_price"]*50/80000) for t in ts])
            ss["stress"]=dict(net=st["net"],pf=st["profit_factor"],months=st["profitable_months"],monthly=st["monthly_entry_attribution"],dd=st["realized_drawdown_points"])
            ss["input_minutes"]=(END-EVAL)//60;ss["gross"]=math.fsum(t["gross_points"] for t in ts);ss["fees"]=math.fsum(t["fee_points"] for t in ts)
            ss["median_sl"]=float(np.median([t["signal_context"]["risk_points"] for t in ts])) if ts else None
            ss["sources"]={name:sum(t["signal_context"]["entry_source"]==name for t in ts) for name in ("original","swing-breakout")}
            ss["exit_counts"]={name:sum(t["exit_reason"]==name for t in ts) for name in sorted({t["exit_reason"] for t in ts})}
            results[f"{year}-{mode}"]=dict(flags=flags,summary=ss,trades=ts)
            print("RESULT",json.dumps(dict(year=year,mode=mode,**ss),allow_nan=False))
        del bars,ind,snapshots,extra,rec,cycles
    (OUT/"all_results.json").write_text(json.dumps(results,allow_nan=False,separators=(",",":")))
if __name__=="__main__":run()
