"""Matched 15m BTC exit grid with dynamic entry-price scaling."""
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
        if cont and armed and j>i and j%15==0 and j>=30:
            adverse=np.min(L[j-30:j-15]) if d==1 else np.max(H[j-30:j-15])
            if d*(C[j-1]-adverse)<0:return j,o
        distance=risk*dist
        if mode==2:
            a=atr[j//15]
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
def replay(O,H,L,C,atr,options,month_idx,risk_value,tick,unit,protect,tp,activate,mode,dist,cont,n_months,qty):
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
        r=O[i]/80000.
        factor=1.
        if unit==1:factor=r
        elif unit==2:factor=math.sqrt(r)
        elif unit==3:factor=(1+r)/2
        elif unit==4:factor=min(1.5,max(.5,r))
        elif unit==5:
            v=atr[i//15]
            if not np.isfinite(v) or v<=0:continue
            factor=min(1.5,max(.5,(r+v/250.)/2))
        elif unit==6:factor=max(.25,math.floor(r*4+.5)/4)
        risk=risk_value*factor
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
            v=snapshots[(i//15)*15][1]
            return v is not None and d*(C[i-1]-v)>0
        original=[]
        for first,d,r,trigger,level,pull,depth,until,_ in setups:
            if depth<.25 or not allowed(first,d):continue
            i=retest(bars,first,d,level,until)
            if i<0 or i>=until or not allowed(i,d):continue
            if np.any(d*(rs[trigger//15:i//15+1]-50)<=0):continue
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
    p=argparse.ArgumentParser();p.add_argument("--asset",required=True,choices=["BTC"]);p.add_argument("--unit",required=True,choices=["fixed","linear","sqrt","hybrid","bounded","price_ATR","bands"]);p.add_argument("--data",type=Path,required=True);p.add_argument("--source",type=Path,required=True);p.add_argument("--out",type=Path,required=True);a=p.parse_args()
    sys.path[:0]=[str(a.source.resolve()/"scripts"),str(a.source.resolve()/"src")]
    a.out.mkdir(parents=True,exist_ok=True)
    f=common.load(a.data,a.asset);groups,coverage=common.segments(f)
    months=[x["month"] for x in coverage if x["complete"]]
    qty=.005;tick=.5
    units={"fixed":0,"linear":1,"sqrt":2,"hybrid":3,"bounded":4,"price_ATR":5,"bands":6}
    unit=units[a.unit]
    risks=[500,750,1000,1500,2000]
    protects=[0,500,750,1000]
    activations=[1500,2000,3000,4000]
    distances=[250,500,750,1000]
    tps=[500,1000,1500,2000,3000]
    configs=set()
    for risk,be in itertools.product(risks,protects):
        for tp in tps:configs.add((risk,be/risk,tp/risk,0,0,0,False))
        for act,dist,cont in itertools.product(activations,distances,[False,True]):
            configs.add((risk,be/risk,0,act/risk,1,dist/risk,cont))
        for act,dist,cont in itertools.product(activations,[2,3,4],[False,True]):
            configs.add((risk,be/risk,0,act/risk,2,dist,cont))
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
                x,dd=replay(*bars,atr,options,ids,risk,tick,unit,protect,tp,act,mode,dist,cont,len(months),qty)
                sums[family][k]+=x;dds[family][k]=max(dds[family][k],dd)
    rows=[];monthly=[]
    dev=np.array([m[:4]!="2026" for m in months])
    for family,values in sums.items():
        for k,(risk,protect,tp,act,mode,dist,cont) in enumerate(configs):
            x=values[k];p=x[:,0];tot=x.sum(axis=0)
            row=dict(asset=a.asset,entry=family,id=k,risk=risk,risk_unit=a.unit,protect_R=protect,tp_R=tp,activate_R=act,trail_mode=["none","fixed_R","current_ATR"][mode],trail_distance=dist,continuation=cont,net=float(tot[0]),trades=int(tot[1]),win=100*tot[2]/tot[1] if tot[1] else 0.,pf=tot[3]/tot[4] if tot[4] else None,positive_months=int(sum(p>0)),months=len(months),dev_net=float(p[dev].sum()),dev_positive=int(sum(p[dev]>0)),check_net=float(p[~dev].sum()),check_positive=int(sum(p[~dev]>0)),stress_net=float(tot[5]),stress_positive=int(sum(x[:,5]>0)),max_segment_realized_dd=float(dds[family][k]))
            row.update(protect_value=round(risk*protect,8),tp_value=round(risk*tp,8),activate_value=round(risk*act,8),trail_value=round(risk*dist,8) if mode==1 else dist,trail_unit="current_ATR" if mode==2 else "base_points")
            for year in (2024,2025,2026):row[str(year)]=float(sum(p[j] for j,m in enumerate(months) if m.startswith(str(year))))
            rows.append(row)
            for j,m in enumerate(months):monthly.append(dict(entry=family,id=k,month=m,net=p[j],trades=int(x[j,1]),stress=x[j,5]))
    pd.DataFrame(rows).to_csv(a.out/"summary.csv",index=False);pd.DataFrame(monthly).to_csv(a.out/"monthly.csv",index=False);pd.DataFrame(coverage).to_csv(a.out/"coverage.csv",index=False)
    print("GRID_COUNT",a.asset,len(rows),flush=True)
    for label,key in [("dev",lambda x:(x["dev_positive"],x["dev_net"])),("all",lambda x:(x["positive_months"],x["net"])),("profit",lambda x:x["net"])]:
        for row in sorted(rows,key=key,reverse=True)[:10]:print("GRID_TOP",label,json.dumps(row,allow_nan=False),flush=True)
    for family in ["ABC","D"]:
        subset=[x for x in rows if x["entry"]==family]
        print("UNIT_FAMILY",a.unit,family,len(subset),sum(x["net"]>0 for x in subset),sum(all(x[str(y)]>0 for y in (2024,2025,2026)) for x in subset),flush=True)
    robust=[x for x in rows if all(x[str(y)]>0 for y in (2024,2025,2026)) and x["stress_net"]>0]
    for row in sorted(robust,key=lambda x:(x["positive_months"],x["net"]),reverse=True)[:10]:print("UNIT_ROBUST",json.dumps(row,allow_nan=False),flush=True)
    for row in sorted(rows,key=lambda x:(x["dev_positive"],x["dev_net"]),reverse=True)[:3]:print("UNIT_DEV_SELECTED",json.dumps(row,allow_nan=False),flush=True)
    anchors=[("balanced",(1000,.75,0,3,1,.25,False)),("original_D",(1000,.75,0,3,2,3,False)),("highest_point_profit",(750,0,0,4000/750,1,250/750,False)),("monthly_point",(1000,1,0,3,2,3,False))]
    for name,cfg in anchors:
        k=configs.index(cfg)
        for row in rows:
            if row["id"]==k and row["entry"]=="D":print("DYNAMIC_ANCHOR",name,json.dumps(row,allow_nan=False),flush=True)
    print("GRID_PASS",a.asset,json.dumps(dict(profitable=sum(x["net"]>0 for x in rows),all_years_positive=sum(all(x[str(y)]>0 for y in (2024,2025,2026)) for x in rows),dev_check_stress_positive=sum(x["dev_net"]>0 and x["check_net"]>0 and x["stress_net"]>0 for x in rows))),flush=True)
if __name__=="__main__":main()
