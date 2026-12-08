"""Trace frozen combined winner 582 and original control; no new exit tuning."""
import argparse,sys,json,math
from pathlib import Path
import numpy as np
import pandas as pd
from numba import njit
import research_rsi_abcd_complete_months as common
from research_rsi_15m_btc_dynamic_price import prepare,replay,simulate,FEE
from research_rsi_15m_btc_regime_filters import feature_arrays
from research_rsi_15m_btc_combined_regime import FILTERS,make_configs,filter_mask

@njit
def trace(O,H,L,C,atr,i,d):
    ep=O[i];stop=ep-d*1000.;best=ep;armed=False
    lock=ep*(d+FEE)/(d-FEE)
    lock=(math.ceil(lock/.5) if d==1 else math.floor(lock/.5))*.5
    mfe=mae=0.;state=0;protection_min=-1;arm_min=-1
    for j in range(i,len(O)):
        o,h,l,c=O[j],H[j],L[j],C[j]
        if d*(o-stop)<=0:
            mfe=max(mfe,d*(o-ep));mae=max(mae,-d*(o-ep))
            return j,o,mfe,mae,state,protection_min,arm_min
        a=atr[j//15]
        distance=math.ceil(3*a/.5)*.5 if np.isfinite(a) and a>0 else 1000.
        seq=(o,l,h,c) if c>o or (c==o and o-l<=h-o) else (o,h,l,c)
        for k in range(4):
            z=seq[k]
            if k>0 and d*(z-seq[k-1])<0:
                if d*(z-stop)<=0:
                    mae=max(mae,-d*(stop-ep));mfe=max(mfe,d*(stop-ep))
                    return j,stop,mfe,mae,state,protection_min,arm_min
                mae=max(mae,-d*(z-ep));mfe=max(mfe,d*(z-ep))
                continue
            mfe=max(mfe,d*(z-ep));mae=max(mae,-d*(z-ep))
            if d*(z-best)>0:best=z
            if d*(best-ep)>=1000 and d*(z-lock)>=0 and d*(lock-stop)>0:
                stop=lock;state=1
                if protection_min<0:protection_min=j-i
            if d*(best-ep)>=3000:
                armed=True
                if arm_min<0:arm_min=j-i
            if armed and d*(best-d*distance-stop)>0:
                stop=best-d*distance;state=2
            if d*(z-stop)<=0:return j,z,mfe,mae,state,protection_min,arm_min
    return len(O)-1,C[-1],mfe,mae,3,protection_min,arm_min

def safe(x):
    return float(x) if np.isfinite(x) else None

def run_trace(bars,atr,options,mask,ids,months,vals,start,label):
    O,H,L,C=bars
    idx=np.flatnonzero(mask)
    free=0;pos=0;out=[];equity=peak=dd=0.
    chosen_options=options[idx]
    while pos<len(idx):
        end=pos+1
        while end<len(idx) and chosen_options[end,0]==chosen_options[pos,0]:end+=1
        k=-1
        for t in range(pos,end):
            if chosen_options[t,1]>=free and chosen_options[t,2]>=free:k=int(idx[t]);break
        pos=end
        if k<0:continue
        trigger,first,i,d=map(int,options[k])
        j,xp,mfe,mae,state,prot,arm=trace(*bars,atr,i,d)
        jj,xx=simulate(*bars,atr,i,d,1000.,.5,1.,0.,3.,2,3.,False)
        assert j==jj and abs(xp-xx)<1e-8,(j,jj,xp,xx)
        ep=O[i];gross=d*(xp-ep);fee=(ep+xp)*FEE;net=(gross-fee)*.005
        free=j+1;equity+=net;peak=max(equity,peak);dd=max(dd,peak-equity)
        q=min(j+241,len(O));future=None
        if q>j+1:future=float(max(0.,np.max(H[j+1:q])-ep if d==1 else ep-np.min(L[j+1:q])))
        row=dict(strategy=label,month=months[ids[i]],entry=pd.Timestamp(start+i*60,unit="s",tz="UTC").isoformat(),exit=pd.Timestamp(start+j*60,unit="s",tz="UTC").isoformat(),side="LONG" if d==1 else "SHORT",entry_price=float(ep),exit_price=float(xp),gross_points=float(gross),fee_points=float(fee),net=float(net),mfe=float(mfe),mae=float(mae),hold_min=int(j-i),signal_age_min=i-trigger,exit_reason=["initial_stop","fee_lock","trailing_stop","segment_end"][state],protection_min=int(prot),arm_min=int(arm),atr15=safe(atr[i//15]),post_exit_4h_mfe=future,post_exit_4h_complete=q==j+241)
        for tf in (15,30,60):
            for (name,n),arr in vals[tf].items():
                val=arr[k]
                if name in ("DI","EMA_SLOPE"):val*=d
                row[f"{name}{n}_{tf}"]=safe(val)
        out.append(row)
    ref,refdd=replay(*bars,atr,chosen_options,ids,1000.,.5,0,1.,0.,3.,2,3.,False,len(months),.005)
    agg=np.zeros_like(ref)
    for t in out:
        m=months.index(t["month"]);net=t["net"]
        agg[m]+=[net,1,int(net>0),max(net,0),max(-net,0),net-t["entry_price"]*.0005*.005]
    assert np.allclose(agg,ref,atol=1e-8,rtol=0)
    assert abs(dd-refdd)<1e-8
    return out

def summary(ts):
    wins=[t for t in ts if t["net"]>0];loss=[t for t in ts if t["net"]<0];flat=[t for t in ts if t["net"]==0]
    def counts(group):
        return dict(n=len(group),net=sum(t["net"] for t in group),gross_usd=sum(t["gross_points"]*.005 for t in group),fees_usd=sum(t["fee_points"]*.005 for t in group))
    s=dict(total=counts(ts),wins=counts(wins),losses=counts(loss),flat=counts(flat))
    s["loss_mfe_buckets"]=[dict(lo=lo,hi=hi,**counts([t for t in loss if t["mfe"]>=lo and (hi is None or t["mfe"]<hi)])) for lo,hi in [(0,100),(100,250),(250,500),(500,750),(750,1000),(1000,1500),(1500,3000),(3000,None)]]
    s["loss_mfe_reach"]={str(th):counts([t for t in loss if t["mfe"]>=th]) for th in (100,200,250,500,750,1000,1500,2000,3000)}
    s["loss_reached_fee_points"]=counts([t for t in loss if t["mfe"]>=t["entry_price"]*2*FEE/(1-FEE if t["side"]=="LONG" else 1+FEE)])
    s["loss_exit_reason"]={reason:counts([t for t in loss if t["exit_reason"]==reason]) for reason in ("initial_stop","fee_lock","trailing_stop","segment_end")}
    s["loss_time"]=[dict(lo=lo,hi=hi,**counts([t for t in loss if t["hold_min"]>=lo and (hi is None or t["hold_min"]<hi)])) for lo,hi in [(0,15),(15,60),(60,240),(240,720),(720,1440),(1440,None)]]
    s["directions"]={side:dict(total=counts([t for t in ts if t["side"]==side]),loss=counts([t for t in loss if t["side"]==side])) for side in ("LONG","SHORT")}
    s["loss_post_exit_reach"]={str(th):counts([t for t in loss if t["post_exit_4h_complete"] and t["post_exit_4h_mfe"] is not None and t["post_exit_4h_mfe"]>=th]) for th in (500,1000,3000)}
    s["loss_post_exit_complete"]=sum(t["post_exit_4h_complete"] for t in loss)
    s["features"]={}
    for key in ("atr15","ADX14_15","ADX14_60","DI14_60","CHOP14_60","ER10_60","BBW20_60","BBW_REL20_60","EMA_SLOPE50_60","signal_age_min","hold_min","mfe"):
        s["features"][key]={name:float(np.median([t[key] for t in g if t[key] is not None])) if any(t[key] is not None for t in g) else None for name,g in (("win",wins),("loss",loss))}
    return s

def main():
    p=argparse.ArgumentParser();p.add_argument("--asset",required=True,choices=["BTC"]);p.add_argument("--data",type=Path,required=True);p.add_argument("--source",type=Path,required=True);p.add_argument("--out",type=Path,required=True);a=p.parse_args()
    sys.path[:0]=[str(a.source.resolve()/"scripts"),str(a.source.resolve()/"src")]
    a.out.mkdir(parents=True,exist_ok=True)
    f=common.load(a.data,"BTC");groups,coverage=common.segments(f)
    months=[x["month"] for x in coverage if x["complete"]]
    ix,votes=make_configs()[582]
    assert [FILTERS[i] for i in ix]==[("CHOP",60,14,50,0),("BBW",60,20,1,0),("EMA_SLOPE",60,50,.05,0)] and votes==3
    out={"base":[],"combined":[]}
    for g in groups:
        z,start,end,ev=common.window(f,g);bars,atr,families=prepare("BTC",z,start,end,ev)
        options=families["D"];ids=np.asarray([months.index(m) if m in months else -1 for m in z.index.strftime("%Y-%m")],dtype=np.int64)
        assert np.all(ids[options[:,2]]>=0)
        vals={tf:feature_arrays(bars,tf,options) for tf in (15,30,60)}
        mask=np.asarray([filter_mask(FILTERS[i],vals,options) for i in ix],dtype=np.int8).sum(axis=0)>=votes
        for label,m in [("base",np.ones(len(options),bool)),("combined",mask)]:
            out[label].extend(run_trace(bars,atr,options,m,ids,months,vals,start,label))
    for label,expected,n in [("base",169.684018475,153),("combined",221.002113675,143)]:
        ts=out[label];assert len(ts)==n and abs(sum(t["net"] for t in ts)-expected)<1e-6
        print("LOSS_SUMMARY",label,json.dumps(summary(ts),allow_nan=False),flush=True)
        for m in months:
            group=[t for t in ts if t["month"]==m]
            if sum(t["net"] for t in group)<0:
                print("LOSS_MONTH",label,m,json.dumps(summary(group),allow_nan=False),flush=True)
                for t in group:print("MONTH_TRADE",label,json.dumps(t,allow_nan=False),flush=True)
        for t in ts:
            if t["net"]<0:print("LOSS_TRADE",label,json.dumps(t,allow_nan=False),flush=True)
    pd.DataFrame(out["base"]+out["combined"]).to_csv(a.out/"trades.csv",index=False)
    (a.out/"summary.json").write_text(json.dumps({k:summary(v) for k,v in out.items()},indent=2,allow_nan=False))
    print("LOSS_TRACE_COMPLETE",flush=True)
if __name__=="__main__":main()
