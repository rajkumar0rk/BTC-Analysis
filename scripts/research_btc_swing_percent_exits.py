"""Frozen BTC swing entry comparison: fixed points vs price percentages, no 2026 data."""
import json,math
from pathlib import Path
import numpy as np
import research_rsi_swing_quality_combinations as frozen
from research_eth_swing_frozen_transfer import execute_eth
from research_rsi14_depth_stability import y24,y25,q,candles25,checks,summarize,FEE,dt
OUT=Path("scratch/btc_swing_percent_exits")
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
            risk=math.ceil(ep*(1000/80000)/tick)*tick
            be=math.ceil(ep*(750/80000)/tick)*tick
            act=math.ceil(ep*(3000/80000)/tick)*tick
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
        for mode in ("literal","percent-scaled"):
            ts=replay_btc(bars,ind,cycles,start,end,FLAGS,ST,LINE,snapshots,mode)
            if mode=="literal":
                old=frozen.replay(bars,ind,cycles,start,end,FLAGS,ST,LINE,snapshots)
                assert [(t["entry_utc"],t["exit_utc"],t["net_points"]) for t in ts]==[(t["entry_utc"],t["exit_utc"],t["net_points"]) for t in old]
            ss=summarize(ts,year);st=summarize(ts,year,50)
            if mode=="literal":
                assert ss["profitable_months"]=={2024:7,2025:11}[year]
            ss["stress"]=dict(net=st["net"],pf=st["profit_factor"],months=st["profitable_months"],monthly=st["monthly_entry_attribution"],dd=st["realized_drawdown_points"])
            ss["median_sl"]=float(np.median([t["signal_context"]["risk_points"] for t in ts]))
            ss["min_sl"]=min(t["signal_context"]["risk_points"] for t in ts)
            ss["max_sl"]=max(t["signal_context"]["risk_points"] for t in ts)
            ss["exit_counts"]={name:sum(t["exit_reason"]==name for t in ts) for name in sorted({t["exit_reason"] for t in ts})}
            ss["return_sum_pct"]=math.fsum(100*t["net_points"]/t["entry_price"] for t in ts)
            results[f"{year}-{mode}"]=dict(summary=ss,trades=ts)
            print("RESULT",json.dumps(dict(year=year,mode=mode,**ss),allow_nan=False))
        del bars,ind,snapshots,extra,rec,cycles
    (OUT/"all_results.json").write_text(json.dumps(results,allow_nan=False,separators=(",",":")))
if __name__=="__main__":run()
