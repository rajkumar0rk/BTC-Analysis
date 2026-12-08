"""Combined completed-candle regime filters; matched RSI D baseline."""
import argparse,sys,itertools,json
from pathlib import Path
import numpy as np
import pandas as pd
import research_rsi_abcd_complete_months as common
from research_rsi_15m_btc_dynamic_price import prepare,replay
from research_rsi_15m_btc_regime_filters import feature_arrays

# Kind, timeframe, period, threshold, DI spread. First row of each family is the anchor.
FAMILIES=[
 [("CHOP",60,14,50,0),("CHOP",60,14,45,0),("CHOP",30,14,50,0),("CHOP",15,14,61.8,0)],
 [("ER",60,10,.3,0),("ER",60,10,.2,0),("ER",30,20,.3,0),("ER",15,20,.4,0)],
 [("BBW_REL",30,20,1.25,0),("BBW_REL",60,20,1,0),("BBW",60,20,1,0),("BBW_REL",15,20,1,0)],
 [("EMA_SLOPE",60,50,.05,0),("EMA_SLOPE",60,50,0,0),("EMA_SLOPE",30,50,.05,0),("EMA_SLOPE",60,20,.1,0)],
 [("ADX",30,14,20,0),("ADX_DI",60,14,15,10),("ADX",15,14,30,0),("ADX_DI",30,14,25,5)]]
FILTERS=list(itertools.chain.from_iterable(FAMILIES))
def make_configs():
    configs=[((),0)]+[((i,),1) for i in range(len(FILTERS))]
    for n in (2,3):
        for families in itertools.combinations(range(len(FAMILIES)),n):
            for ix in itertools.product(*(range(4*f,4*f+4) for f in families)):
                for votes in ([2] if n==2 else [2,3]):configs.append((ix,votes))
    for n in (4,5):
        for ix in itertools.combinations(range(0,20,4),n):
            for votes in range(2,n+1):configs.append((ix,votes))
    return configs

def filter_mask(spec,vals,options):
    kind,tf,period,th,spread=spec
    v=vals[tf]
    if kind=="ADX_DI":
        direction=options[:,3]*v[("DI",14)]
        adx=v[("ADX",14)]
        return np.isfinite(direction)&(direction>spread)&np.isfinite(adx)&(adx>=th)
    x=v[(kind,period)]
    if kind=="EMA_SLOPE":x=x*options[:,3]
    if kind=="CHOP":return np.isfinite(x)&(x<=th)
    if kind=="EMA_SLOPE":return np.isfinite(x)&(x>th)
    return np.isfinite(x)&(x>=th)

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--asset",required=True,choices=["BTC"])
    p.add_argument("--data",type=Path,required=True)
    p.add_argument("--source",type=Path,required=True)
    p.add_argument("--out",type=Path,required=True)
    a=p.parse_args()
    sys.path[:0]=[str(a.source.resolve()/"scripts"),str(a.source.resolve()/"src")]
    a.out.mkdir(parents=True,exist_ok=True)
    f=common.load(a.data,"BTC");groups,coverage=common.segments(f)
    months=[x["month"] for x in coverage if x["complete"]]
    configs=make_configs()
    assert len(configs)==1480
    sums=np.zeros((len(configs),len(months),6));dds=np.zeros(len(configs))
    candidates=np.zeros((len(configs),2),dtype=int)
    for g in groups:
        z,start,end,ev=common.window(f,g)
        assert start%3600==0
        bars,atr,families=prepare("BTC",z,start,end,ev)
        options=families["D"]
        ids=np.asarray([months.index(m) if m in months else -1 for m in z.index.strftime("%Y-%m")],dtype=np.int64)
        assert np.all(ids[options[:,2]]>=0)
        vals={tf:feature_arrays(bars,tf,options) for tf in (15,30,60)}
        masks=np.asarray([filter_mask(spec,vals,options) for spec in FILTERS],dtype=np.int8)
        # Cache identical candidate masks within each segment; replay is deterministic.
        cache={}
        for k,(ix,votes) in enumerate(configs):
            mask=np.ones(len(options),dtype=bool) if not ix else masks[list(ix)].sum(axis=0)>=votes
            candidates[k]+=[len(options),int(mask.sum())]
            key=np.packbits(mask).tobytes()
            if key not in cache:
                cache[key]=replay(*bars,atr,options[mask],ids,1000.,.5,0,1.,0.,3.,2,3.,False,len(months),.005)
            x,dd=cache[key]
            sums[k]+=x;dds[k]=max(dds[k],dd)
        print("COMBO_SEGMENT",str(g[0]),len(options),len(cache),flush=True)
    assert len(months)==31
    assert abs(sums[0,:,0].sum()-169.684018475)<1e-6
    assert sums[0,:,1].sum()==153 and sum(sums[0,:,0]>0)==27
    for i,net in [(0,186.247359175),(4,180.7862897),(8,197.141902875),(12,198.96655795),(16,186.146309875)]:
        assert abs(sums[1+i,:,0].sum()-net)<1e-6,(i,sums[1+i,:,0].sum(),net)
    rows=[];monthly=[]
    dev=np.array([m[:4]!="2026" for m in months])
    loss=sums[0,:,0]<0
    for k,(ix,votes) in enumerate(configs):
        x=sums[k];n=x[:,0];tot=x.sum(axis=0);stress=x[:,5]
        row=dict(id=k,filters=[FILTERS[i] for i in ix],n_filters=len(ix),votes=votes,net=float(tot[0]),trades=int(tot[1]),win=float(100*tot[2]/tot[1]) if tot[1] else None,pf=float(tot[3]/tot[4]) if tot[4] else None,positive_months=int(sum(n>0)),negative_months=int(sum(n<0)),flat_months=int(sum(n==0)),no_trade_months=int(sum(x[:,1]==0)),months=len(months),dev_net=float(n[dev].sum()),dev_positive=int(sum(n[dev]>0)),check_net=float(n[~dev].sum()),check_positive=int(sum(n[~dev]>0)),stress_net=float(tot[5]),stress_positive=int(sum(stress>0)),dd=float(dds[k]),candidate_options=int(candidates[k,0]),retained_options=int(candidates[k,1]),old_loss_months_now_positive=int(sum(n[loss]>0)),old_loss_months_net=float(n[loss].sum()),old_loss_months_flat=int(sum(n[loss]==0)))
        for year in (2024,2025,2026):row[str(year)]=float(sum(n[j] for j,m in enumerate(months) if m.startswith(str(year))))
        rows.append(row)
        for j,m in enumerate(months):monthly.append(dict(id=k,month=m,net=float(n[j]),trades=int(x[j,1]),stress=float(stress[j])))
    pd.DataFrame(rows).to_csv(a.out/"summary.csv",index=False)
    pd.DataFrame(monthly).to_csv(a.out/"monthly.csv",index=False)
    pd.DataFrame(coverage).to_csv(a.out/"coverage.csv",index=False)
    combo=[x for x in rows if x["n_filters"]>=2]
    print("COMBO_COUNTS",json.dumps(dict(tested=len(rows),combinations=len(combo),profitable=sum(x["net"]>0 for x in combo),all_years_positive=sum(all(x[str(y)]>0 for y in (2024,2025,2026)) for x in combo),better_months=sum(x["positive_months"]>27 for x in combo),at_least_27=sum(x["positive_months"]>=27 for x in combo),better_stress_months=sum(x["stress_positive"]>23 for x in combo))),flush=True)
    orders={"monthly":lambda x:(x["positive_months"],x["net"]),"profit":lambda x:x["net"],"stress":lambda x:(x["stress_positive"],x["stress_net"]),"dev":lambda x:(x["dev_positive"],x["dev_net"]),"loss_recovery":lambda x:(x["old_loss_months_now_positive"],x["positive_months"],x["net"])}
    selected={0,13,9}
    for label,key in orders.items():
        for row in sorted(combo,key=key,reverse=True)[:5]:
            print("COMBO_TOP",label,json.dumps(row,allow_nan=False),flush=True)
            selected.add(row["id"])
    for n in (2,3,4,5):
        for votes in range(2,n+1):
            pool=[x for x in combo if x["n_filters"]==n and x["votes"]==votes]
            if pool:print("COMBO_GROUP",json.dumps(max(pool,key=orders["monthly"]),allow_nan=False),flush=True)
    for k in sorted(selected):
        print("COMBO_MONTHLY",json.dumps(dict(id=k,months=[x for x in monthly if x["id"]==k]),allow_nan=False),flush=True)
    print("COMBO_COMPLETE",len(rows),flush=True)
if __name__=="__main__":main()
