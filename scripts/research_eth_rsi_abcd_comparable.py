"""Comparable ETH A/B/C/D: native 4 ATR risk, 3R activation, no tuning."""
import json,math
from pathlib import Path
import numpy as np
import research_eth_rsi14_native as n
import research_rsi_swing_quality_combinations as frozen
OUT=Path("scratch/eth_rsi_abcd_comparable")
FLAGS=(False,False,False,True,True,True)
def swing_events(bars,start,ev):
    O,H,L,C=bars;o,h,l,c,at=n.aggregate(bars,15);_,_,_,hc,_=n.aggregate(bars,60)
    r=np.r_[np.nan,n.q.rsi(c)];atr=np.r_[np.nan,at];e=np.r_[np.nan,n.ema(hc,50)]
    snapshots={};extra={};signals=[]
    for k in range(1,len(c)+1):
        i=k*15;em=e[i//60]
        snapshots[i]=(float(atr[k]) if np.isfinite(atr[k]) else None,float(em) if np.isfinite(em) else None,float(o[k-1]),float(c[k-1]))
        extra[i]=(None,None,None,float(h[k-1]),float(l[k-1]),float(c[k-1]))
        d=1 if r[k-1]<=80<r[k] else -1 if r[k-1]>=20>r[k] else 0
        if d and i<len(O) and start+i*60>=ev:signals.append((i,d,float(r[k]),float(h[k-1]),float(l[k-1])))
    # Volume flag is frozen off. Placeholder is unused for entry selection.
    ind=(np.zeros(len(O)),None,r,None,None,atr)
    return atr,frozen.build(bars,ind,signals,snapshots,extra)
def replay_d(bars,start,end,atr,cycles):
    O,H,L,C=bars;free=0;ts=[]
    for trigger,d,rv,until,old,base,events,continuation in cycles:
        if free>=until:continue
        options=[]
        if base and base[1]>=free:options.append((base[0],0))
        for raw,ri,conditions in events:
            if raw>=free and all(not flag or ok for flag,ok in zip(FLAGS[1:],conditions)):options.append((raw,1))
        if not options:continue
        i,idx=min(options);a=float(atr[i//15])
        if not np.isfinite(a) or a<=0:continue
        ep=float(O[i]);risk=math.ceil(4*a/n.TICK)*n.TICK
        j,xp,reason,mfe,mae=n.sim(O,H,L,C,atr,i,d,risk,1)
        free=j+1;gross=d*(xp-ep);fee=(ep+xp)*n.FEE
        ts.append(dict(entry_utc=n.dt(start+i*60).isoformat(),exit_utc=n.dt(end if reason==4 else start+j*60).isoformat(),side=d,entry_price=ep,exit_price=float(xp),gross=float(gross),fee=float(fee),net=float(gross-fee),risk=float(risk),atr=a,mfe=float(mfe),mae=float(mae),reason=int(reason),source="original" if idx==0 else "swing"))
    return ts
def run():
    n.checks();OUT.mkdir(parents=True,exist_ok=True)
    months={2024:n.MONTHS24,2025:n.MONTHS25,2026:[f"2026-{m:02d}" for m in range(1,12)]}
    results={v:{y:[] for y in months} for v in "ABCD"}
    for year,ms,prior in [(2024,["2024-05"],"2024-04"),(2024,["2024-10","2024-11","2024-12"],"2024-09"),(2025,months[2025],"2024-12"),(2026,months[2026],"2025-12")]:
        bars,start,end,ev=n.segment(ms,prior);atr,events=n.entries(bars,start,ev)
        aa,cycles=swing_events(bars,start,ev)
        assert np.allclose(aa,atr,equal_nan=True)
        for v,mode in zip("ABC",("fixed","chandelier","continuation")):
            results[v][year].extend(n.replay(bars,start,end,atr,events,mode,4.))
        results["D"][year].extend(replay_d(bars,start,end,atr,cycles))
    output={}
    for v,ys in results.items():
        output[v]={}
        for year,ts in ys.items():
            s=n.summary(ts,months[year])
            s["stress_months"]=sum(x>0 for x in {mo:sum(t["net"]-t["entry_price"]*n.STRESS for t in ts if t["entry_utc"][:7]==mo) for mo in months[year]}.values())
            s["gross"]=sum(t["gross"] for t in ts);s["fees"]=sum(t["fee"] for t in ts)
            if v=="D":s["sources"]={name:sum(t["source"]==name for t in ts) for name in ("original","swing")}
            output[v][year]=dict(summary=s,trades=ts)
            print("RESULT",json.dumps(dict(version=v,year=year,**s),allow_nan=False))
    (OUT/"all_results.json").write_text(json.dumps(output,allow_nan=False,separators=(",",":")))
if __name__=="__main__":run()
