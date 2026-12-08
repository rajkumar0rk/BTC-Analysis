"""Alternative choppy-market filters on frozen BTC RSI D."""
import argparse,json,sys,math
from pathlib import Path
import numpy as np
import pandas as pd
from numba import njit
import research_rsi_abcd_complete_months as common
from research_rsi_15m_btc_dynamic_price import prepare,replay

@njit
def wilder_adx(H,L,C,n=14):
    size=len(C);out=np.full(size,np.nan)
    if size<=2*n-1:return out
    tr=plus=minus=0.
    dxsum=0.
    for j in range(1,size):
        up=H[j]-H[j-1];down=L[j-1]-L[j]
        p=up if up>down and up>0 else 0.
        m=down if down>up and down>0 else 0.
        t=max(H[j]-L[j],abs(H[j]-C[j-1]),abs(L[j]-C[j-1]))
        if j<=n:
            tr+=t;plus+=p;minus+=m
        else:
            tr=tr-tr/n+t;plus=plus-plus/n+p;minus=minus-minus/n+m
        if j<n:continue
        # DX = 100*abs(+DI--DI)/(+DI+-DI); common TR factor cancels.
        dx=100*abs(plus-minus)/(plus+minus) if tr>0 and plus+minus>0 else 0.
        if j<=2*n-1:
            dxsum+=dx
            if j==2*n-1:out[j]=dxsum/n
        else:
            out[j]=(out[j-1]*(n-1)+dx)/n
    return out

def completed_adx(bars,tf):
    O,H,L,C=bars
    n=len(C)//tf
    hi=H[:n*tf].reshape(n,tf).max(axis=1)
    lo=L[:n*tf].reshape(n,tf).min(axis=1)
    cl=C[:n*tf].reshape(n,tf)[:,-1]
    a=wilder_adx(hi,lo,cl)
    # At minute i, only candles that ended on or before this minute are known.
    idx=np.arange(len(C))//tf-1
    level=np.full(len(C),np.nan);prev=level.copy()
    valid=idx>=0;level[valid]=a[idx[valid]]
    valid=idx>=1;prev[valid]=a[idx[valid]-1]
    return level,prev

@njit
def di_spread(H,L,C,n=14):
    out=np.full(len(C),np.nan)
    tr=p=m=0.
    for j in range(1,len(C)):
        up=H[j]-H[j-1];dn=L[j-1]-L[j]
        pp=up if up>dn and up>0 else 0.
        mm=dn if dn>up and dn>0 else 0.
        tt=max(H[j]-L[j],abs(H[j]-C[j-1]),abs(L[j]-C[j-1]))
        if j<=n:tr+=tt;p+=pp;m+=mm
        else:tr=tr-tr/n+tt;p=p-p/n+pp;m=m-m/n+mm
        if j>=n:out[j]=100*(p-m)/tr if tr>0 else 0.
    return out

def feature_arrays(bars,tf,options):
    O,H,L,C=bars
    n=len(C)//tf
    h=H[:n*tf].reshape(n,tf).max(axis=1)
    l=L[:n*tf].reshape(n,tf).min(axis=1)
    c=C[:n*tf].reshape(n,tf)[:,-1]
    H=pd.Series(h);L=pd.Series(l);C=pd.Series(c)
    tr=pd.Series(np.maximum(h-l,np.maximum(np.abs(h-np.r_[np.nan,c[:-1]]),np.abs(l-np.r_[np.nan,c[:-1]]))))
    feats={}
    for period in (14,20):
        span=H.rolling(period).max()-L.rolling(period).min()
        ratio=tr.rolling(period).sum()/span.where(span>0)
        feats[("CHOP",period)]=100*np.log10(ratio)/np.log10(period)
    for period in (10,20):
        den=C.diff().abs().rolling(period).sum()
        feats[("ER",period)]=C.diff(period).abs()/den.where(den>0)
    mean=C.rolling(20).mean()
    bw=400*C.rolling(20).std(ddof=0)/mean.where(mean>0)
    feats[("BBW",20)]=bw
    med=bw.shift(1).rolling(50).median()
    feats[("BBW_REL",20)]=bw/med.where(med>0)
    for period in (20,50):
        ema=C.ewm(span=period,adjust=False,min_periods=period).mean()
        feats[("EMA_SLOPE",period)]=100*(ema/ema.shift(3)-1)
    feats[("ADX",14)]=wilder_adx(h,l,c)
    feats[("DI",14)]=di_spread(h,l,c)
    idx=options[:,2]//tf-1
    result={}
    for key,raw in feats.items():
        raw=np.asarray(raw,float)
        v=np.full(len(idx),np.nan)
        ok=(idx>=0)&(idx<len(raw))
        v[ok]=raw[idx[ok]]
        result[key]=v
    return result

def configs_all():
    c=[("BASE",0,0,0.,0.),("ADX",30,14,20.,0.)]
    for tf in (15,30,60):
        for n in (14,20):
            for th in (38.2,45,50,61.8):c.append(("CHOP",tf,n,th,0.))
        for n in (10,20):
            for th in (.2,.3,.4,.5):c.append(("ER",tf,n,th,0.))
        for th in (.5,1,1.5,2,3):c.append(("BBW",tf,20,th,0.))
        for th in (.75,1,1.25):c.append(("BBW_REL",tf,20,th,0.))
        for n in (20,50):
            for th in (0,.05,.1,.2):c.append(("EMA_SLOPE",tf,n,th,0.))
        for adx in (0,15,20,25):
            for spread in (0,5,10):c.append(("ADX_DI",tf,14,adx,spread))
    return c

def main():
    p=argparse.ArgumentParser();p.add_argument("--asset",required=True,choices=["BTC"]);p.add_argument("--data",type=Path,required=True);p.add_argument("--source",type=Path,required=True);p.add_argument("--out",type=Path,required=True);a=p.parse_args()
    sys.path[:0]=[str(a.source.resolve()/"scripts"),str(a.source.resolve()/"src")]
    a.out.mkdir(parents=True,exist_ok=True)
    f=common.load(a.data,"BTC");groups,coverage=common.segments(f)
    months=[x["month"] for x in coverage if x["complete"]]
    configs=configs_all()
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
        for k,(kind,tf,period,th,spread) in enumerate(configs):
            if kind=="BASE":
                filtered=options
            else:
                v=vals[tf]
                if kind=="ADX_DI":
                    direction=options[:,3]*v[("DI",14)]
                    mask=np.isfinite(direction)&(direction>spread)
                    if th>0:
                        ax=v[("ADX",14)];mask &= np.isfinite(ax)&(ax>=th)
                else:
                    x=v[(kind,period)]
                    if kind=="EMA_SLOPE":x=x*options[:,3]
                    mask=np.isfinite(x)
                    if kind=="CHOP":mask &= x<=th
                    elif kind=="EMA_SLOPE":mask &= x>th
                    else:mask &= x>=th
                filtered=options[mask]
            candidates[k]+=[len(options),len(filtered)]
            x,dd=replay(*bars,atr,filtered,ids,1000.,.5,0,1.,0.,3.,2,3.,False,len(months),.005)
            sums[k]+=x;dds[k]=max(dds[k],dd)
    assert len(months)==31
    assert abs(sums[0,:,0].sum()-169.684018475)<1e-6,("baseline net mismatch",sums[0,:,0].sum())
    assert sums[0,:,1].sum()==153 and sum(sums[0,:,0]>0)==27
    assert abs(sums[1,:,0].sum()-186.146309875)<1e-5,("ADX control mismatch",sums[1,:,0].sum())
    rows=[];monthly=[]
    dev=np.array([m[:4]!="2026" for m in months])
    for k,(kind,tf,period,th,spread) in enumerate(configs):
        x=sums[k];n=x[:,0];tot=x.sum(axis=0);stress=x[:,5]
        row=dict(id=k,kind=kind,tf=tf,period=period,threshold=th,di_spread=spread,net=float(tot[0]),trades=int(tot[1]),win=float(100*tot[2]/tot[1]) if tot[1] else None,pf=float(tot[3]/tot[4]) if tot[4] else None,positive_months=int(sum(n>0)),negative_months=int(sum(n<0)),flat_months=int(sum(n==0)),no_trade_months=int(sum(x[:,1]==0)),months=len(months),dev_net=float(n[dev].sum()),dev_positive=int(sum(n[dev]>0)),check_net=float(n[~dev].sum()),check_positive=int(sum(n[~dev]>0)),stress_net=float(tot[5]),stress_positive=int(sum(stress>0)),dd=float(dds[k]),candidate_options=int(candidates[k,0]),retained_options=int(candidates[k,1]))
        for year in (2024,2025,2026):row[str(year)]=float(sum(n[j] for j,m in enumerate(months) if m.startswith(str(year))))
        rows.append(row)
        details=[]
        for j,m in enumerate(months):
            detail=dict(id=k,month=m,net=float(n[j]),trades=int(x[j,1]),stress=float(stress[j]))
            monthly.append(detail);details.append(detail)
        print("REGIME_RESULT",json.dumps(row,allow_nan=False),flush=True)
        print("REGIME_MONTHLY",json.dumps(dict(id=k,months=details),allow_nan=False),flush=True)
    pd.DataFrame(rows).to_csv(a.out/"summary.csv",index=False)
    pd.DataFrame(monthly).to_csv(a.out/"monthly.csv",index=False)
    pd.DataFrame(coverage).to_csv(a.out/"coverage.csv",index=False)
    print("REGIME_COMPLETE",len(rows),flush=True)
if __name__=="__main__":main()
