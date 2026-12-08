"""Fixed 5m entry families, exit-only grid. Native 1m Color, one position."""
import argparse,sys,itertools,json,math
from pathlib import Path
from decimal import Decimal as D
import numpy as np
import pandas as pd
from numba import njit
import research_rsi_abcd_complete_months as common

FEE=.00059
@njit
def simulate(O,H,L,C,atr,i,d,risk,tick,protect,tp,activate,mode,dist,cont):
    ep=O[i]; stop=ep-d*risk; best=ep; armed=False
    lock=ep*(d+FEE)/(d-FEE)
    lock=(math.ceil(lock/tick) if d==1 else math.floor(lock/tick))*tick
    target=ep+d*tp*risk
    for j in range(i,len(O)):
        o,h,l,c=O[j],H[j],L[j],C[j]
        if d*(o-stop)<=0:return j,o
        if tp>0 and d*(o-target)>=0:return j,target
        if cont and armed and j>i and j%5==0 and j>=10:
            adverse=np.min(L[j-10:j-5]) if d==1 else np.max(H[j-10:j-5])
            if d*(C[j-1]-adverse)<0:return j,o
        distance=risk*dist
        if mode==2:
            a=atr[j//5]
            if np.isfinite(a) and a>0:distance=math.ceil(dist*a/tick)*tick
            else:distance=risk
        seq=(o,l,h,c) if c>o or (c==o and o-l<=h-o) else (o,h,l,c)
        for k in range(4):
            z=seq[k]
            if k>0 and d*(z-seq[k-1])<0:
                if d*(z-stop)<=0:return j,stop
                continue
            if tp>0 and d*(z-target)>=0:return j,target
            if d*(z-best)>0:best=z
            if protect>0 and d*(best-ep)>=protect*risk and d*(z-lock)>=0 and d*(lock-stop)>0:stop=lock
            if mode>0 and d*(best-ep)>=activate*risk:armed=True
            if armed and d*(best-d*distance-stop)>0:stop=best-d*distance
            if d*(z-stop)<=0:return j,z
    return len(O)-1,C[-1]

# Each row is (cycle, earliest allowed flat index, entry, direction).
# Group options by threshold cycle; choose first eligible original/swing option.
@njit
def replay(O,H,L,C,atr,options,month_idx,risk_value,tick,atr_risk,protect,tp,activate,mode,dist,cont,n_months,qty):
    result=np.zeros((n_months,6)); free=0; pos=0; equity=0.;peak=0.;dd=0.
    while pos<len(options):
        end=pos+1
        while end<len(options) and options[end,0]==options[pos,0]:end+=1
        chosen=-1
        for k in range(pos,end):
            if options[k,1]>=free and options[k,2]>=free:
                chosen=k;break
        pos=end
        if chosen<0:continue
        i=options[chosen,2];d=options[chosen,3]
        risk=risk_value
        if atr_risk:
            a=atr[i//5]
            if not np.isfinite(a) or a<=0:continue
            risk=math.ceil(risk_value*a/tick)*tick
        j,xp=simulate(O,H,L,C,atr,i,d,risk,tick,protect,tp,activate,mode,dist,cont)
        free=j+1;ep=O[i];net=(d*(xp-ep)-(ep+xp)*FEE)*qty
        m=month_idx[i]
        result[m,0]+=net;result[m,1]+=1;result[m,2]+=net>0
        result[m,3]+=max(net,0);result[m,4]+=max(-net,0);result[m,5]+=net-ep*.0005*qty
        equity+=net;peak=max(peak,equity);dd=max(dd,peak-equity)
    return result,dd

def prepare(asset,z,start,end,ev):
    import research_rsi_swing_quality_combinations as frozen
    from research_rsi14_depth_stability import q
    from research_rsi14_consistency_risk_2025 import retest
    if asset=="BTC":
        import research_rsi_swing_best_frozen_2026 as data
        data.START=start;data.END=end;data.EVAL=ev
        def candles():
            for t,o,h,l,c,v in z[["time","open","high","low","close","volume"]].itertuples(index=False,name=None):
                yield int(t),*(D(str(x)) for x in (o,h,l,c,v))
        data.candles=candles;q.candles=candles
        bars,signals,snapshots,extra,_=data.load()
        ind=q.indicators(bars,snapshots);atr=ind[-1];rs=ind[2];C=bars[3]
        setups=q.setup_rows(bars,signals,snapshots,extra)
        def allowed(i,d):
            v=snapshots[(i//5)*5][1]
            return v is not None and d*(C[i-1]-v)>0
        original=[]
        for first,d,r,trigger,level,pull,depth,until,_ in setups:
            if depth<.25 or not allowed(first,d):continue
            i=retest(bars,first,d,level,until)
            if i<0 or i>=until or not allowed(i,d):continue
            if np.any(d*(rs[trigger//5:i//5+1]-50)<=0):continue
            original.append((trigger,first,i,d))
        cycles=frozen.build(bars,ind,signals,snapshots,extra)
    else:
        import research_eth_rsi14_native as n
        import research_eth_rsi_abcd_comparable as e
        bars=z[["open","high","low","close"]].to_numpy(float).T.copy()
        atr,events=n.entries(bars,start,ev)
        aa,cycles=e.swing_events(bars,start,ev);assert np.allclose(aa,atr,equal_nan=True)
        original=[(trigger,first,i,d) for first,i,d,trigger,level,depth,a in events]
    swing=[]
    flags=(False,False,False,True,True,True)
    for trigger,d,rv,until,old,base,events,continuation in cycles:
        if base:swing.append((trigger,base[1],base[0],d))
        for raw,ri,conditions in events:
            if all(not f or ok for f,ok in zip(flags[1:],conditions)):
                swing.append((trigger,raw,raw,d))
    def arr(v):
        v=sorted(v,key=lambda x:(x[0],x[2],x[1]))
        return np.asarray(v,dtype=np.int64).reshape(-1,4)
    return np.asarray(bars),atr,{"ABC":arr(original),"D":arr(swing)}

def main():
    p=argparse.ArgumentParser();p.add_argument("--asset",required=True,choices=["BTC","ETH"]);p.add_argument("--data",type=Path,required=True);p.add_argument("--source",type=Path,required=True);p.add_argument("--out",type=Path,required=True);a=p.parse_args()
    sys.path[:0]=[str(a.source.resolve()/"scripts"),str(a.source.resolve()/"src")]
    a.out.mkdir(parents=True,exist_ok=True)
    f=common.load(a.data,a.asset);groups,coverage=common.segments(f)
    months=[x["month"] for x in coverage if x["complete"]]
    risk_values=[250,500,750,1000,1500] if a.asset=="BTC" else [1,2,3,4,6]
    qty=.005 if a.asset=="BTC" else .05;tick=.5 if a.asset=="BTC" else .05
    assert a.asset=="BTC"
    configs=set()
    for risk,protect in itertools.product([100,150,200,250,300,400,500,750,1000,1500],[0,.5,.75,1]):
        configs.add((risk,protect,200/risk,0,0,0,False))
        if risk==200:
            for tp_points in [100,150,200,250,300,400,500,600,800,1000]:
                configs.add((risk,protect,tp_points/risk,0,0,0,False))
        for act_points,cont in itertools.product([200,300,400,600],[False,True]):
            for dist_points in ([100,200,300] if risk==200 else [200]):
                configs.add((risk,protect,0,act_points/risk,1,dist_points/risk,cont))
    configs=sorted(configs)
    sums={family:np.zeros((len(configs),len(months),6)) for family in ["ABC","D"]}
    dds={family:np.zeros(len(configs)) for family in sums}
    for g in groups:
        z,start,end,ev=common.window(f,g)
        bars,atr,families=prepare(a.asset,z,start,end,ev)
        ids=np.asarray([months.index(m) if m in months else -1 for m in z.index.strftime("%Y-%m")],dtype=np.int64)
        for family,options in families.items():
            assert np.all(ids[options[:,2]]>=0)
            print("GRID_WINDOW",a.asset,family,[m.strftime("%Y-%m") for m in g],len(options),flush=True)
            for k,cfg in enumerate(configs):
                risk,protect,tp,act,mode,dist,cont=cfg
                x,dd=replay(*bars,atr,options,ids,risk,tick,a.asset=="ETH",protect,tp,act,mode,dist,cont,len(months),qty)
                sums[family][k]+=x;dds[family][k]=max(dds[family][k],dd)
    rows=[];monthly=[]
    dev=np.array([m[:4]!="2026" for m in months])
    for family,values in sums.items():
        for k,(risk,protect,tp,act,mode,dist,cont) in enumerate(configs):
            x=values[k];p=x[:,0];tot=x.sum(axis=0)
            row=dict(asset=a.asset,entry=family,id=k,risk=risk,risk_unit="points" if a.asset=="BTC" else "entry_ATR",protect_R=protect,tp_R=tp,activate_R=act,trail_mode=["none","fixed_R","current_ATR"][mode],trail_distance=dist,continuation=cont,net=float(tot[0]),trades=int(tot[1]),win=100*tot[2]/tot[1] if tot[1] else 0.,pf=tot[3]/tot[4] if tot[4] else None,positive_months=int(sum(p>0)),months=len(months),dev_net=float(p[dev].sum()),dev_positive=int(sum(p[dev]>0)),check_net=float(p[~dev].sum()),check_positive=int(sum(p[~dev]>0)),stress_net=float(tot[5]),stress_positive=int(sum(x[:,5]>0)),max_segment_realized_dd=float(dds[family][k]))
            row.update(tp_points=round(risk*tp,8),activate_points=round(risk*act,8),trail_points=round(risk*dist,8))
            for year in (2024,2025,2026):row[str(year)]=float(sum(p[j] for j,m in enumerate(months) if m.startswith(str(year))))
            rows.append(row)
            for j,m in enumerate(months):monthly.append(dict(entry=family,id=k,month=m,net=p[j],trades=int(x[j,1]),stress=x[j,5]))
    pd.DataFrame(rows).to_csv(a.out/"summary.csv",index=False);pd.DataFrame(monthly).to_csv(a.out/"monthly.csv",index=False);pd.DataFrame(coverage).to_csv(a.out/"coverage.csv",index=False)
    print("GRID_COUNT",a.asset,len(rows),flush=True)
    for label,key in [("dev",lambda x:(x["dev_positive"],x["dev_net"])),("all",lambda x:(x["positive_months"],x["net"])),("profit",lambda x:x["net"])]:
        for row in sorted(rows,key=key,reverse=True)[:10]:print("GRID_TOP",label,json.dumps(row,allow_nan=False),flush=True)
    for label,subset in [("TP200",[x for x in rows if abs(x["tp_points"]-200)<1e-7]),("SL200",[x for x in rows if x["risk"]==200]),("TRAIL200",[x for x in rows if abs(x["trail_points"]-200)<1e-7])]:
        print("POINT200_COUNTS",label,len(subset),sum(x["net"]>0 for x in subset),sum(all(x[str(y)]>0 for y in (2024,2025,2026)) for x in subset),flush=True)
        for row in sorted(subset,key=lambda x:(x["positive_months"],x["net"]),reverse=True)[:5]:print("POINT200_TOP_MONTHS",label,json.dumps(row,allow_nan=False),flush=True)
        for row in sorted(subset,key=lambda x:x["net"],reverse=True)[:5]:print("POINT200_TOP_PROFIT",label,json.dumps(row,allow_nan=False),flush=True)
    print("GRID_PASS",a.asset,json.dumps(dict(profitable=sum(x["net"]>0 for x in rows),all_years_positive=sum(all(x[str(y)]>0 for y in (2024,2025,2026)) for x in rows),dev_check_stress_positive=sum(x["dev_net"]>0 and x["check_net"]>0 and x["stress_net"]>0 for x in rows))),flush=True)
if __name__=="__main__":main()
