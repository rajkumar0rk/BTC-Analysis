"""Fee sensitivity only: assumed fills at original replay execution prices, not actual maker queue simulation."""
import json,math
from pathlib import Path
import numpy as np
from numba import njit
import research_rsi14_depth_stability as b
from research_rsi14_depth_stability import y24,y25,q,candles25,checks,summarize
import research_rsi14_entry_exit_diagnostics as r
from research_rsi14_entry_exit_diagnostics import path
from research_rsi14_trade_management import ratchet
from research_rsi14_depth_stability import tighten
import research_rsi_swing_quality_combinations as frozen
import research_rsi_swing_best_frozen_2026 as data
import research_eth_rsi14_native as n
import research_eth_rsi_abcd_comparable as e
TICK=n.TICK
OUT=Path("scratch/btc_eth_abcd_maker_fees")
MODES={"taker-taker":(.00059,.00059),"maker-maker":(.000236,.000236),"maker-taker":(.000236,.00059)}
@njit
def btc_fixed(O,H,L,C,i,d,activation,be,progressive,entryfee,exitfee):
    ep=O[i];stop=ep-d*1000;act=ep+d*activation;best=ep;armed=-1
    lock=ep*(d+entryfee)/(d-exitfee)
    lock=math.ceil(lock*2)/2 if d==1 else math.floor(lock*2)/2
    distance=1000.
    mfe=mae=0.
    for j in range(i,len(O)):
        o,h,l,c=O[j],H[j],L[j],C[j]
        if d*(o-stop)<=0:
            mae=max(mae,-d*(o-ep));return j,o,2 if armed>=0 else 3 if d*(stop-ep)>=0 else 1,stop,armed,mfe,mae
        mfe=max(mfe,d*(o-ep));mae=max(mae,-d*(o-ep))
        if d*(o-best)>0:best=o
        stop=tighten(stop,best,ep,d,be,progressive,lock)
        if armed<0 and d*(o-act)>=0:armed=j
        if armed>=0 and d*(best-d*distance-stop)>0:stop=best-d*distance
        seq=(o,l,h,c) if c>o or (c==o and o-l<=h-o) else (o,h,l,c)
        for k in range(3):
            a,b=seq[k],seq[k+1]
            if d*(b-a)<0:
                if d*(a-stop)>=0 and d*(b-stop)<=0:
                    mae=max(mae,-d*(stop-ep))
                    return j,stop,2 if armed>=0 else 3 if d*(stop-ep)>=0 else 1,stop,armed,mfe,mae
                mae=max(mae,-d*(b-ep))
            elif d*(b-a)>0:
                mfe=max(mfe,d*(b-ep))
                if d*(b-best)>0:best=b
                stop=tighten(stop,best,ep,d,be,progressive,lock)
                if armed<0 and d*(b-act)>=0:armed=j
                if armed>=0 and d*(best-d*distance-stop)>0:stop=best-d*distance
    return len(O)-1,C[-1],4,stop,armed,mfe,mae

@njit
def btc_cont(O,H,L,C,atr,i,d,ep,be,trail_mult,activation,limit_fill,continuation,entryfee,exitfee):
    stop=ep-d*1000;act=ep+d*activation;best=ep;armed=-1;mfe=mae=0.
    lock=ep*(d+entryfee)/(d-exitfee)
    lock=math.ceil(lock*2)/2 if d==1 else math.floor(lock*2)/2
    for j in range(i,len(O)):
        o,h,l,c=O[j],H[j],L[j],C[j]
        seq=path(o,h,l,c);a0=o;k0=0
        if j==i and limit_fill and d*(o-ep)>0:
            # Limit was resting before this minute. Ignore the path before
            # the first adverse crossing of the limit.
            hit=False
            for k in range(3):
                if d*(seq[k]-ep)>0 and d*(seq[k+1]-ep)<=0:
                    a0=ep;k0=k;hit=True;break
            if not hit:raise ValueError("limit not crossed")
        if d*(a0-stop)<=0:
            mae=max(mae,-d*(a0-ep));return j,a0,2 if armed>=0 else 3 if d*(stop-ep)>=0 else 1,stop,armed,mfe,mae
        if continuation and armed>=0 and j>i and j%15==0 and j>=30:
            adverse=np.min(L[j-30:j-15]) if d==1 else np.max(H[j-30:j-15])
            if d*(C[j-1]-adverse)<0:return j,o,5,stop,armed,mfe,mae
        distance=1000.
        if trail_mult>0 and np.isfinite(atr[j//15]) and atr[j//15]>0:distance=math.ceil(trail_mult*atr[j//15]*2)/2
        mfe=max(mfe,d*(a0-ep));mae=max(mae,-d*(a0-ep))
        if d*(a0-best)>0:best=a0
        stop=b.tighten(stop,best,ep,d,be,False,lock)
        if armed<0 and d*(a0-act)>=0:armed=j
        if armed>=0 and d*(best-d*distance-stop)>0:stop=best-d*distance
        if d*(a0-stop)<=0:return j,a0,2 if armed>=0 else 3,stop,armed,mfe,mae
        for k in range(k0,3):
            a=a0 if k==k0 else seq[k];z=seq[k+1]
            if d*(z-a)<0:
                if d*(a-stop)>=0 and d*(z-stop)<=0:
                    mae=max(mae,-d*(stop-ep));return j,stop,2 if armed>=0 else 3 if d*(stop-ep)>=0 else 1,stop,armed,mfe,mae
                mae=max(mae,-d*(z-ep))
            elif d*(z-a)>0:
                mfe=max(mfe,d*(z-ep))
                if d*(z-best)>0:best=z
                stop=b.tighten(stop,best,ep,d,be,False,lock)
                if armed<0 and d*(z-act)>=0:armed=j
                if armed>=0 and d*(best-d*distance-stop)>0:stop=best-d*distance
    return len(O)-1,C[-1],4,stop,armed,mfe,mae

@njit
def btc_chand(O,H,L,C,atr,ST,LINE,i,d,be,trail_mult,style,mode,entryfee,exitfee):
    ep=O[i];stop=ep-d*1000;act=ep+d*3000;best=ep;armed=-1;partial=0.;part_j=-1
    due=((i+14)//15)*15+120
    lock=ep*(d+entryfee)/(d-exitfee)
    lock=math.ceil(lock*2)/2 if d==1 else math.floor(lock*2)/2
    mfe=mae=0.
    for j in range(i,len(O)):
        o,h,l,c=O[j],H[j],L[j],C[j]
        if d*(o-stop)<=0:
            mae=max(mae,-d*(o-ep));return j,o,2 if armed>=0 else 3 if d*(stop-ep)>=0 else 1,stop,armed,mfe,mae,partial,part_j
        if j==due:
            if mode==1 and max(mfe,d*(o-ep))<500:return j,o,5,stop,armed,mfe,mae,partial,part_j
            if mode==2 and d*(o-ep)<0:partial=o;part_j=j
        k=j//15;distance=1000.
        if trail_mult>0 and np.isfinite(atr[k]) and atr[k]>0:distance=math.ceil(trail_mult*atr[k]*2)/2
        mfe=max(mfe,d*(o-ep));mae=max(mae,-d*(o-ep))
        if d*(o-best)>0:best=o
        stop=b.tighten(stop,best,ep,d,be,False,lock)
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
                stop=b.tighten(stop,best,ep,d,be,False,lock)
                if armed<0 and d*(z-act)>=0:armed=j
                if armed>=0:stop=ratchet(stop,best,d,distance,style,ST[k],LINE[k])
    return len(O)-1,C[-1],4,stop,armed,mfe,mae,partial,part_j

@njit
def eth_sim(O,H,L,C,atr,i,d,risk,style,entryfee,exitfee):
    ep=O[i];stop=ep-d*risk;act=ep+d*3*risk;best=ep;armed=False;mfe=mae=0.
    lock=ep*(d+entryfee)/(d-exitfee)
    lock=math.ceil(lock/TICK)*TICK if d==1 else math.floor(lock/TICK)*TICK
    for j in range(i,len(O)):
        o,h,l,c=O[j],H[j],L[j],C[j]
        if d*(o-stop)<=0:return j,o,2 if armed else 1,mfe,max(mae,-d*(o-ep))
        if style==2 and armed and j>i and j%15==0 and j>=30:
            adverse=np.min(L[j-30:j-15]) if d==1 else np.max(H[j-30:j-15])
            if d*(C[j-1]-adverse)<0:return j,o,3,mfe,mae
        dist=risk
        if style==1 and np.isfinite(atr[j//15]) and atr[j//15]>0:dist=math.ceil(3*atr[j//15]/TICK)*TICK
        mfe=max(mfe,d*(o-ep));mae=max(mae,-d*(o-ep))
        if d*(o-best)>0:best=o
        if d*(best-ep)>=.75*risk and d*(best-lock)>=0 and d*(lock-stop)>0:stop=lock
        if d*(best-act)>=0:armed=True
        if armed and d*(best-d*dist-stop)>0:stop=best-d*dist
        if d*(o-stop)<=0:return j,o,2 if armed else 1,mfe,mae
        seq=(o,l,h,c) if c>o or (c==o and o-l<=h-o) else (o,h,l,c)
        for k in range(3):
            a,z=seq[k],seq[k+1]
            if d*(z-a)<0:
                if d*(z-stop)<=0:return j,stop,2 if armed else 1,mfe,max(mae,-d*(stop-ep))
                mae=max(mae,-d*(z-ep))
            elif d*(z-a)>0:
                mfe=max(mfe,d*(z-ep))
                if d*(z-best)>0:best=z
                if d*(best-ep)>=.75*risk and d*(best-lock)>=0 and d*(lock-stop)>0:stop=lock
                if d*(best-act)>=0:armed=True
                if armed and d*(best-d*dist-stop)>0:stop=best-d*dist
    return len(O)-1,C[-1],4,mfe,mae
def configure(f1,f2):
    b.trade=lambda *args:btc_fixed(*args,f1,f2)
    r.sim=lambda *args:btc_cont(*args,f1,f2)
    r.reference_execute=lambda *args:btc_chand(*args,f1,f2)
    n.sim=lambda *args:eth_sim(*args,f1,f2)
def btc_reprice(ts,f1,f2):
    for t in ts:
        fee=t["entry_price"]*f1+t["exit_price"]*f2
        t["fee_points"]=fee;t["net_points"]=t["gross_points"]-fee
    return ts
def eth_reprice(ts,f1,f2):
    for t in ts:
        fee=t["entry_price"]*f1+t["exit_price"]*f2
        t["fee"]=fee;t["net"]=t["gross"]-fee
    return ts
BTC_REF={2024:[10619.81256,9644.735195,11211.696845,12959.84804],2025:[13943.95523,12787.68496,15782.86963,15717.053155],2026:[7221.28426,7709.41642,9974.4678,10661.23388]}
ETH_REF={2024:[430.722888,153.0320405,141.593575,410.7121605],2025:[1630.7610765,1916.8164845,1380.763665,1356.63117],2026:[553.5826075,645.7842915,616.938274,322.4120235]}
def run():
    checks();OUT.mkdir(parents=True,exist_ok=True);output={}
    for year in (2024,2025,2026):
        if year==2024:
            q.candles=y24.candles;bars,signals,snapshots,extra,rec=y24.load();start,end=y24.START,y24.END
        elif year==2025:
            q.candles=candles25;bars,signals,snapshots,extra,rec=y25.load();start,end=y25.START,y25.END
        else:
            q.candles=data.candles;bars,signals,snapshots,extra,rec=data.load();start,end=data.START,data.END
        ind=q.indicators(bars,snapshots);atr=ind[-1];ST=np.full(len(atr),np.nan);LINE=ST.copy();avg=ST.copy()
        for k in range(20,len(atr)):avg[k]=np.mean(atr[k-20:k])
        for minute,v in extra.items():
            if minute%15==0:
                if v[1] is not None:ST[minute//15]=v[1]
                if v[2] is not None:LINE[minute//15]=v[2]
        setups=q.setup_rows(bars,signals,snapshots,extra);cycles=frozen.build(bars,ind,signals,snapshots,extra)
        for mode,(f1,f2) in MODES.items():
            configure(f1,f2)
            for ix,(v,base,idea) in enumerate((("A","80-retest-invalidation","baseline"),("B","80-chandelier","baseline"),("C","80-retest-invalidation","continuation-exit"),("D",None,None))):
                if v=="D":ts=frozen.replay(bars,ind,cycles,start,end,e.FLAGS,ST,LINE,snapshots)
                else:ts=r.replay(bars,ind,setups,start,end,base,idea,snapshots,extra,avg,ST,LINE,None,None)
                ts=btc_reprice(ts,f1,f2);s=data.summarize(ts) if year==2026 else summarize(ts,year)
                if mode=="taker-taker":assert math.isclose(s["net"],BTC_REF[year][ix],abs_tol=1e-5),(year,v,s["net"])
                row=dict(asset="BTC",year=year,version=v,mode=mode,net=s["net"],months=s["profitable_months"],trades=s["trades"],pf=s["profit_factor"],dd=s["realized_drawdown_points"],win=s["win_rate"],fees=sum(t["fee_points"] for t in ts))
                print("RESULT",json.dumps(row,allow_nan=False));output[f"BTC-{year}-{v}-{mode}"]=dict(summary=row,trades=ts)
        del bars,ind,snapshots,extra,rec,cycles,setups
    months={2024:n.MONTHS24,2025:n.MONTHS25,2026:[f"2026-{m:02d}" for m in range(1,12)]}
    results={(v,y,mode):[] for v in "ABCD" for y in months for mode in MODES}
    for year,ms,prior in [(2024,["2024-05"],"2024-04"),(2024,["2024-10","2024-11","2024-12"],"2024-09"),(2025,months[2025],"2024-12"),(2026,months[2026],"2025-12")]:
        bars,start,end,ev=n.segment(ms,prior);atr,events=n.entries(bars,start,ev);aa,cycles=e.swing_events(bars,start,ev)
        assert np.allclose(aa,atr,equal_nan=True)
        for mode,(f1,f2) in MODES.items():
            configure(f1,f2)
            for v,style in zip("ABC",("fixed","chandelier","continuation")):
                results[v,year,mode].extend(eth_reprice(n.replay(bars,start,end,atr,events,style,4.),f1,f2))
            results["D",year,mode].extend(eth_reprice(e.replay_d(bars,start,end,atr,cycles),f1,f2))
    for (v,year,mode),ts in results.items():
        s=n.summary(ts,months[year])
        if mode=="taker-taker":assert math.isclose(s["net"],ETH_REF[year]["ABCD".index(v)],abs_tol=1e-5),(year,v,s["net"])
        row=dict(asset="ETH",year=year,version=v,mode=mode,net=s["net"],months=s["months"],trades=s["trades"],pf=s["pf"],dd=s["dd"],win=s["win"],fees=sum(t["fee"] for t in ts))
        print("RESULT",json.dumps(row,allow_nan=False));output[f"ETH-{year}-{v}-{mode}"]=dict(summary=row,trades=ts)
    (OUT/"all_results.json").write_text(json.dumps(output,allow_nan=False,separators=(",",":")))
if __name__=="__main__":run()
