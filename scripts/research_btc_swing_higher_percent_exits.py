"""Frozen BTC swing entry comparison: fixed points vs price percentages, no 2026 data."""
import json,math,csv
from itertools import product
from pathlib import Path
import numpy as np
import research_rsi_swing_quality_combinations as frozen
from research_eth_swing_frozen_transfer import execute_eth
from research_rsi14_depth_stability import y24,y25,q,candles25,checks,summarize,FEE,dt
OUT=Path("scratch/btc_swing_higher_percent_exits")
FACTORS=(1.,1.25,1.5)
PLAN=["literal"]+list(product(FACTORS,repeat=3))
def key(mode):return mode if isinstance(mode,str) else "/".join(f"{v:g}" for v in mode)
FLAGS=(False,False,False,True,True,True)
def replay_btc(bars,ind,cycles,start,end,flags,ST,LINE,snapshots,mode):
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
            tick=.5
            risk=math.ceil(ep*(1000/80000)*mode[0]/tick)*tick
            be=math.ceil(ep*(750/80000)*mode[1]/tick)*tick
            act=math.ceil(ep*(3000/80000)*mode[2]/tick)*tick
        j,xp,reason,stop,armed,mfe,mae,_,_=execute_eth(O,H,L,C,atr,ST,LINE,i,d,be,3.,0,0,risk,act,tick)
        free=j+1;gross=d*(xp-ep);fee=(ep+xp)*FEE
        out.append(dict(entry_utc=dt(start+i*60).isoformat(),exit_utc=dt(end if reason==4 else start+j*60).isoformat(),side=d,entry_price=ep,exit_price=float(xp),gross_points=float(gross),fee_points=float(fee),net_points=float(gross-fee),exit_reason={1:"Initial SL",2:"Trailing SL",3:"Profit protection",4:"Evaluation end"}[reason],signal_context=dict(risk_points=float(risk),entry_atr=float(atr[i//15]),mfe=float(mfe),mae=float(mae),entry_source="original" if idx==0 else "swing-breakout")))
    return out


def run():
    checks();OUT.mkdir(parents=True,exist_ok=True)
    assert frozen.key(FLAGS)=="body-strength+4h-trend+consolidation"
    results={}
    for year in (2024,2025):
        if year==2024:
            q.candles=y24.candles;bars,signals,snapshots,extra,rec=y24.load();start,end,ev=y24.START,y24.END,y24.EVAL
        else:
            q.candles=candles25;bars,signals,snapshots,extra,rec=y25.load();start,end,ev=y25.START,y25.END,y25.START
        ind=q.indicators(bars,snapshots);atr=ind[-1];ST=np.full(len(atr),np.nan);LINE=ST.copy()
        for minute,v in extra.items():
            if minute%15==0:
                if v[1] is not None:ST[minute//15]=v[1]
                if v[2] is not None:LINE[minute//15]=v[2]
        cycles=frozen.build(bars,ind,signals,snapshots,extra)
        for mode in PLAN:
            ts=replay_btc(bars,ind,cycles,start,end,FLAGS,ST,LINE,snapshots,mode)
            if mode=="literal":
                old=frozen.replay(bars,ind,cycles,start,end,FLAGS,ST,LINE,snapshots)
                assert [(t["entry_utc"],t["exit_utc"],t["net_points"]) for t in ts]==[(t["entry_utc"],t["exit_utc"],t["net_points"]) for t in old]
            ss=summarize(ts,year);st=summarize(ts,year,50)
            if mode=="literal":
                assert ss["profitable_months"]=={2024:7,2025:11}[year]
            if mode==(1.,1.,1.):
                assert math.isclose(ss["net"],{2024:10927.64297,2025:1709.237765}[year],abs_tol=1e-5)
            ss["stress"]=dict(net=st["net"],pf=st["profit_factor"],months=st["profitable_months"],monthly=st["monthly_entry_attribution"],dd=st["realized_drawdown_points"])
            ss["median_sl"]=float(np.median([t["signal_context"]["risk_points"] for t in ts]))
            ss["min_sl"]=min(t["signal_context"]["risk_points"] for t in ts)
            ss["max_sl"]=max(t["signal_context"]["risk_points"] for t in ts)
            ss["exit_counts"]={name:sum(t["exit_reason"]==name for t in ts) for name in sorted({t["exit_reason"] for t in ts})}
            ss["return_sum_pct"]=math.fsum(100*t["net_points"]/t["entry_price"] for t in ts)
            results[f"{year}-{key(mode)}"]=dict(summary=ss,trades=ts)
            print("RESULT",json.dumps(dict(year=year,mode=key(mode),**ss),allow_nan=False))
        del bars,ind,snapshots,extra,rec,cycles
    rows=[]
    for mode in PLAN:
        k=key(mode);a,b=[results[f"{y}-{k}"]["summary"] for y in (2024,2025)]
        blocks=[sum(p for mo,p in v["monthly_entry_attribution"].items() if (int(mo[-2:])>6)==bool(h)) for v in (a,b) for h in (0,1)]
        row=dict(key=k,sl_pct=None if mode=="literal" else 1.25*mode[0],protection_pct=None if mode=="literal" else .9375*mode[1],activation_pct=None if mode=="literal" else 3.75*mode[2],net24=a["net"],net25=b["net"],net=a["net"]+b["net"],months24=a["profitable_months"],months25=b["profitable_months"],months=a["profitable_months"]+b["profitable_months"],dd=max(a["realized_drawdown_points"],b["realized_drawdown_points"]),trades=a["trades"]+b["trades"],pf24=a["profit_factor"],pf25=b["profit_factor"],stress24=a["stress"]["net"],stress25=b["stress"]["net"],stress_months=a["stress"]["months"]+b["stress"]["months"],blocks=sum(p>0 for p in blocks))
        row["robust"]=row["stress24"]>0 and row["stress25"]>0 and row["blocks"]==4 and min(a["trades"],b["trades"])>=30
        rows.append(row)
    for row in rows:print("COMPARE",json.dumps(row,allow_nan=False))
    with (OUT/"results.csv").open("w",newline="") as f:
        w=csv.DictWriter(f,fieldnames=list(rows[0]));w.writeheader();w.writerows(rows)
    print("COUNTS",json.dumps(dict(total=len(rows),both_positive=sum(v["net24"]>0 and v["net25"]>0 for v in rows[1:]),robust=sum(v["robust"] for v in rows[1:]),max_months=max(v["months"] for v in rows[1:]))))
    (OUT/"all_results.json").write_text(json.dumps(results,allow_nan=False,separators=(",",":")))
if __name__=="__main__":run()
