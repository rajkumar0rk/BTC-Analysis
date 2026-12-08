"""Loss-driven exit grid on frozen combined regime winner 582."""
import argparse,sys,itertools,json,math
from pathlib import Path
import numpy as np
import pandas as pd
from numba import njit
import research_rsi_abcd_complete_months as common
from research_rsi_15m_btc_dynamic_price import prepare,replay,FEE
from research_rsi_15m_btc_regime_filters import feature_arrays
from research_rsi_15m_btc_combined_regime import FILTERS,make_configs,filter_mask

@njit
def indicators(C,n=14):
    c=C[14::15];size=len(c)
    rsi=np.full(size+1,np.nan);ema=np.full(size+1,np.nan)
    if size==0:return rsi,ema
    avg=c[0];g=l=0.
    for k in range(size):
        if k>0:
            change=c[k]-c[k-1]
            if k<=n:g+=max(change,0.);l+=max(-change,0.)
            else:g=g-g/n+max(change,0.);l=l-l/n+max(-change,0.)
            avg=avg+(2./21.)*(c[k]-avg)
        if k>=n:rsi[k+1]=100*g/(g+l) if g+l>0 else 50.
        if k>=19:ema[k+1]=avg
    return rsi,ema

@njit
def finish(ep,d,xp,remain,net):
    return net+remain*(d*(xp-ep)-(ep+xp)*FEE)

@njit
def sim(O,H,L,C,atr,rsi,ema,i,d,protect,fee_mult,activate,momentum,cap,frac,partial_pts):
    ep=O[i];stop=ep-d*1000.;best=ep;armed=False
    lock=ep*(d+FEE)/(d-FEE)
    lock=(math.ceil(lock/.5) if d==1 else math.floor(lock/.5))*.5
    threshold=protect if fee_mult==0 else math.ceil(abs(lock-ep)*fee_mult/.5)*.5
    remain=1.;realized=0.
    for j in range(i,len(O)):
        o,h,l,c=O[j],H[j],L[j],C[j]
        if d*(o-stop)<=0:return j,finish(ep,d,o,remain,realized)
        if j>i:
            if cap>0 and j-i>=cap:return j,finish(ep,d,o,remain,realized)
            if momentum>0 and j%15==0 and j>=30:
                k=j//15
                rc=np.isfinite(rsi[k]) and np.isfinite(rsi[k-1]) and d*(rsi[k]-50)<0 and d*(rsi[k-1]-50)>=0
                ec=np.isfinite(ema[k]) and np.isfinite(ema[k-1]) and d*(C[j-1]-ema[k])<0 and d*(C[j-16]-ema[k-1])>=0
                if (momentum==1 and rc) or (momentum==2 and ec) or (momentum==3 and (rc or ec)):
                    return j,finish(ep,d,o,remain,realized)
        a=atr[j//15]
        distance=math.ceil(3*a/.5)*.5 if np.isfinite(a) and a>0 else 1000.
        seq=(o,l,h,c) if c>o or (c==o and o-l<=h-o) else (o,h,l,c)
        for k in range(4):
            z=seq[k]
            if k>0 and d*(z-seq[k-1])<0:
                if d*(z-stop)<=0:return j,finish(ep,d,stop,remain,realized)
                continue
            if frac>0 and remain==1. and d*(z-ep)>=partial_pts:
                xp=ep+d*partial_pts
                realized=frac*(d*(xp-ep)-(ep+xp)*FEE);remain=1.-frac
            if d*(z-best)>0:best=z
            if d*(best-ep)>=threshold and d*(z-lock)>=0 and d*(lock-stop)>0:stop=lock
            if d*(best-ep)>=activate:armed=True
            if armed and d*(best-d*distance-stop)>0:stop=best-d*distance
            if d*(z-stop)<=0:return j,finish(ep,d,z,remain,realized)
    return len(O)-1,finish(ep,d,C[-1],remain,realized)

@njit
def run(O,H,L,C,atr,rsi,ema,options,ids,protect,fee_mult,activate,momentum,cap,frac,partial_pts,n):
    out=np.zeros((n,6));pos=0;free=0;eq=peak=dd=0.
    while pos<len(options):
        end=pos+1
        while end<len(options) and options[end,0]==options[pos,0]:end+=1
        k=-1
        for t in range(pos,end):
            if options[t,1]>=free and options[t,2]>=free:k=t;break
        pos=end
        if k<0:continue
        i=options[k,2];d=options[k,3]
        j,net=sim(O,H,L,C,atr,rsi,ema,i,d,protect,fee_mult,activate,momentum,cap,frac,partial_pts)
        net*=.005;free=j+1;m=ids[i]
        out[m,0]+=net;out[m,1]+=1;out[m,2]+=net>0
        out[m,3]+=max(net,0);out[m,4]+=max(-net,0);out[m,5]+=net-O[i]*.0005*.005
        eq+=net;peak=max(peak,eq);dd=max(dd,peak-eq)
    return out,dd

def main():
    p=argparse.ArgumentParser();p.add_argument("--asset",required=True,choices=["BTC"]);p.add_argument("--partial",required=True,type=float,choices=[0,.25,.5,.75]);p.add_argument("--data",type=Path,required=True);p.add_argument("--source",type=Path,required=True);p.add_argument("--out",type=Path,required=True);a=p.parse_args()
    sys.path[:0]=[str(a.source.resolve()/"scripts"),str(a.source.resolve()/"src")]
    a.out.mkdir(parents=True,exist_ok=True)
    f=common.load(a.data,"BTC");groups,coverage=common.segments(f)
    months=[x["month"] for x in coverage if x["complete"]]
    protect=[(1000.,0.),(150.,0.),(200.,0.),(250.,0.),(300.,0.),(500.,0.),(750.,0.)]+[(0.,m) for m in (1.25,1.5,2.,3.)]
    plans=[(a.partial,t) for t in ([0.] if a.partial==0 else [250.,500.,750.])]
    configs=[(be,fm,act,mom,cap,frac,tp) for (be,fm),act,mom,cap,(frac,tp) in itertools.product(protect,[3000.,500.,750.,1000.,1500.],[0,1,2,3],[0,120,240,360,720,1440],plans)]
    base=(1000.,0.,3000.,0,0,0.,0.)
    if a.partial!=0:configs=[base]+configs
    sums=np.zeros((len(configs),len(months),6));dds=np.zeros(len(configs))
    ix,votes=make_configs()[582]
    assert [FILTERS[i] for i in ix]==[("CHOP",60,14,50,0),("BBW",60,20,1,0),("EMA_SLOPE",60,50,.05,0)] and votes==3
    for g in groups:
        z,start,end,ev=common.window(f,g);bars,atr,families=prepare("BTC",z,start,end,ev)
        options=families["D"];ids=np.asarray([months.index(m) if m in months else -1 for m in z.index.strftime("%Y-%m")],dtype=np.int64)
        assert np.all(ids[options[:,2]]>=0)
        vals={tf:feature_arrays(bars,tf,options) for tf in (15,30,60)}
        mask=np.asarray([filter_mask(FILTERS[i],vals,options) for i in ix],dtype=np.int8).sum(axis=0)>=votes
        options=options[mask]
        rsi,ema=indicators(bars[3])
        ref,dd0=replay(*bars,atr,options,ids,1000.,.5,0,1.,0.,3.,2,3.,False,len(months),.005)
        for k,cfg in enumerate(configs):
            x,dd=run(*bars,atr,rsi,ema,options,ids,*cfg,len(months))
            if k==0:
                assert np.allclose(x,ref,atol=1e-8,rtol=0),(x,ref)
                assert abs(dd-dd0)<1e-8
            sums[k]+=x;dds[k]=max(dds[k],dd)
        print("EXIT_SEGMENT",a.partial,str(g[0]),len(options),flush=True)
    assert len(months)==31 and abs(sums[0,:,0].sum()-221.002113675)<1e-6
    assert sums[0,:,1].sum()==143 and sum(sums[0,:,0]>0)==27
    dev=np.array([m[:4]!="2026" for m in months])
    old_loss=sums[0,:,0]<0
    rows=[];monthly=[]
    for k,(be,fm,act,mom,cap,frac,tp) in enumerate(configs):
        x=sums[k];net=x[:,0];stress=x[:,5];tot=x.sum(axis=0)
        row=dict(id=k,protection_points=be,fee_multiple=fm,trail_activation=act,momentum=["none","RSI50","EMA20","either"][mom],max_hold_hours=cap/60,partial_fraction=frac,partial_target=tp,net=float(tot[0]),trades=int(tot[1]),win=float(100*tot[2]/tot[1]) if tot[1] else None,pf=float(tot[3]/tot[4]) if tot[4] else None,positive_months=int(sum(net>0)),negative_months=int(sum(net<0)),flat_months=int(sum(net==0)),no_trade_months=int(sum(x[:,1]==0)),dev_net=float(net[dev].sum()),dev_positive=int(sum(net[dev]>0)),check_net=float(net[~dev].sum()),check_positive=int(sum(net[~dev]>0)),stress_net=float(tot[5]),stress_positive=int(sum(stress>0)),dd=float(dds[k]),old_loss_now_positive=int(sum(net[old_loss]>0)),old_loss_net=float(net[old_loss].sum()))
        for year in (2024,2025,2026):row[str(year)]=float(sum(net[j] for j,m in enumerate(months) if m.startswith(str(year))))
        rows.append(row)
        for j,m in enumerate(months):monthly.append(dict(id=k,month=m,net=float(net[j]),trades=int(x[j,1]),stress=float(stress[j])))
        if sum([be!=1000 or fm!=0,act!=3000,mom!=0,cap!=0,frac!=0])==1:
            print("EXIT_SINGLE",json.dumps(row,allow_nan=False),flush=True)
    pd.DataFrame(rows).to_csv(a.out/"summary.csv",index=False)
    pd.DataFrame(monthly).to_csv(a.out/"monthly.csv",index=False)
    pd.DataFrame(coverage).to_csv(a.out/"coverage.csv",index=False)
    pool=rows if a.partial==0 else rows[1:]
    print("EXIT_COUNT",json.dumps(dict(partial=a.partial,tested=len(pool),profitable=sum(x["net"]>0 for x in pool),all_years_positive=sum(all(x[str(y)]>0 for y in (2024,2025,2026)) for x in pool),better_months=sum(x["positive_months"]>27 for x in pool),all_months=sum(x["positive_months"]==31 for x in pool),better_stress_months=sum(x["stress_positive"]>22 for x in pool))),flush=True)
    orders={"monthly":lambda x:(x["positive_months"],x["net"]),"profit":lambda x:x["net"],"stress":lambda x:(x["stress_positive"],x["stress_net"]),"dev":lambda x:(x["dev_positive"],x["dev_net"]),"loss_recovery":lambda x:(x["old_loss_now_positive"],x["positive_months"],x["net"])}
    selected={0}
    for label,key in orders.items():
        for row in sorted(pool,key=key,reverse=True)[:8]:
            print("EXIT_TOP",label,json.dumps(row,allow_nan=False),flush=True);selected.add(row["id"])
    for k in sorted(selected):print("EXIT_MONTHLY",json.dumps(dict(id=k,months=[x for x in monthly if x["id"]==k]),allow_nan=False),flush=True)
    print("EXIT_COMPLETE",a.partial,len(pool),flush=True)
if __name__=="__main__":main()
