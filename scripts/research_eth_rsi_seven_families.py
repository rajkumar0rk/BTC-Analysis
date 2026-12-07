"""Seven RSI families, frozen grid. Research only; no order adapter."""
import csv,json,math
from pathlib import Path
import numpy as np
from numba import njit
import research_eth_rsi14_native as data

OUT=Path("scratch/eth_rsi_seven")
FAMILIES=("rsi50_cross","rsi_momentum_range","rsi_trend_pullback","rsi_failure_swing","connors_rsi2","rsi_supertrend","rsi_extreme_reversal")
TFS=(5,15,30,60,240)
MULT=(.5,1.,1.5,2.,3.,4.)
EXITS=("1R","1.5R","2R","2.5R","3R","rsi_cross_exit","atr_trailing")
REWARDS=(1.,1.5,2.,2.5,3.,0.,0.)
FEE=.00059
Q=.05
CAP=100.
LEV=10.
# Only an indicative trade-price liquidation barrier, NOT exchange parity.
MM=.005

@njit
def smooth(x,n):
    y=np.full(len(x),np.nan)
    count=0
    accum=0.
    prev=np.nan
    for i in range(len(x)):
        if not np.isfinite(x[i]):
            count=0;accum=0.;prev=np.nan
            continue
        if count<n:
            count+=1;accum+=x[i]
            if count==n:prev=accum/n;y[i]=prev
        else:
            prev=(prev*(n-1)+x[i])/n;y[i]=prev
    return y

@njit
def rsi(c,n):
    up=np.full(len(c),np.nan);dn=up.copy()
    for i in range(1,len(c)):
        d=c[i]-c[i-1];up[i]=max(d,0.);dn[i]=max(-d,0.)
    a=smooth(up,n);b=smooth(dn,n);r=a.copy()
    for i in range(len(c)):
        if np.isfinite(a[i]) and np.isfinite(b[i]):
            r[i]=50. if a[i]+b[i]==0 else 100.*a[i]/(a[i]+b[i])
    return r

@njit
def ema(c,n):
    a=np.full(len(c),np.nan)
    if len(c)<n:return a
    a[n-1]=np.mean(c[:n])
    for i in range(n,len(c)):a[i]=a[i-1]+2./(n+1)*(c[i]-a[i-1])
    return a

@njit
def st(h,l,c,atr):
    direction=np.zeros(len(c),np.int8)
    upper=0.;lower=0.
    for i in range(len(c)):
        if not np.isfinite(atr[i]):continue
        u=(h[i]+l[i])/2+3*atr[i];v=(h[i]+l[i])/2-3*atr[i]
        if i==0 or direction[i-1]==0:
            upper=u;lower=v;direction[i]=-1
            continue
        if u<upper or c[i-1]>upper:upper=u
        if v>lower or c[i-1]<lower:lower=v
        if direction[i-1]==-1:direction[i]=1 if c[i]>upper else -1
        else:direction[i]=-1 if c[i]<lower else 1
    return direction

@njit
def signals(c,r,r2,e,sd):
    sig=np.zeros((7,len(c)),np.int8)
    bull=0;bear=0;peak=0.;trough=100.
    pullup=False;pulldown=False
    for i in range(1,len(c)):
        a,b=r[i-1],r[i]
        if not np.isfinite(a+b):continue
        up=a<=50 and b>50;dn=a>=50 and b<50
        sig[0,i]=1 if up else -1 if dn else 0
        sig[1,i]=1 if a<60 and 60<=b<=80 else -1 if a>40 and 20<=b<=40 else 0
        # EMA50 trend, observed RSI pullback, then 50 reclaim. Cancel if band fails.
        if b<40 or c[i]<=e[i]:pullup=False
        elif 40<=b<=50 and c[i]>e[i]:pullup=True
        if b>60 or c[i]>=e[i]:pulldown=False
        elif 50<=b<=60 and c[i]<e[i]:pulldown=True
        if up and pullup:sig[2,i]=1;pullup=False
        elif dn and pulldown:sig[2,i]=-1;pulldown=False
        # Wilder failure swing: oversold -> recovery peak -> higher trough -> peak break.
        if b<30:bull=1;peak=0.
        elif bull==1:bull=2;peak=b
        elif bull==2:
            if b>=a:peak=max(peak,b)
            else:bull=3
        elif bull==3 and b>peak:sig[3,i]=1;bull=0
        # mirrored bearish failure swing
        if b>70:bear=1;trough=100.
        elif bear==1:bear=2;trough=b
        elif bear==2:
            if b<=a:trough=min(trough,b)
            else:bear=3
        elif bear==3 and b<trough:sig[3,i]=-1;bear=0
        # Connors-inspired symmetric variant, not the original daily stock rule.
        sig[4,i]=1 if r2[i-1]>=10 and r2[i]<10 and c[i]>e[i] else -1 if r2[i-1]<=90 and r2[i]>90 and c[i]<e[i] else 0
        sig[5,i]=1 if up and sd[i]==1 else -1 if dn and sd[i]==-1 else 0
        sig[6,i]=1 if a<=10 and b>10 else -1 if a>=90 and b<90 else 0
    return sig

def prepare(b,tf):
    size=len(b)//tf
    if size<61:return None
    x=b[:size*tf,1:].reshape(size,tf,4)
    h=x[:,:,1].max(axis=1);l=x[:,:,2].min(axis=1);c=x[:,-1,3]
    tr=h-l;tr[1:]=np.maximum(tr[1:],np.maximum(abs(h[1:]-c[:-1]),abs(l[1:]-c[:-1])))
    at=smooth(tr,14);r=rsi(c,14)
    sig=signals(c,r,rsi(c,2),ema(c,50),st(h,l,c,smooth(tr,10)))
    idx=(np.arange(size)+1)*tf
    valid=(np.arange(size)>=59)&(idx<len(b))&np.isfinite(at)&(at>0)
    cross=np.zeros(len(b),np.int8)
    for j in np.flatnonzero(valid):
        cross[idx[j]]=1 if r[j-1]<=50<r[j] else -1 if r[j-1]>=50>r[j] else 0
    events=[]
    for s in sig:
        j=np.flatnonzero(valid&(s!=0));events.append((idx[j],s[j],at[j]))
    return events,cross

@njit
def run(o,h,l,c,months,indices,sides,atr,cross,mult,mode,reward,wallet,peak,monthly,counts,dd):
    free=0
    # monthly columns: net, gross wins, gross losses, fees, stress net
    # counts: trades,wins,liquidation proxies,boundary exits,margin rejects
    for k in range(len(indices)):
        i=indices[k];d=sides[k];entry=o[i]
        if i<free:continue
        feein=entry*Q*FEE
        if wallet<entry*Q/LEV+feein:
            counts[months[i],4]+=1;continue
        risk=math.ceil(mult*atr[k]/.05)*.05
        sl=entry-d*risk
        # indicative isolated liquidation based on assumed maintenance rate
        liq=entry*(1-d*(1/LEV-MM))
        tp=entry+d*reward*risk
        best=entry
        j=i;reason=3;exit=c[-1]
        for j in range(i,len(o)):
            # gap/open fills before indicator exits, adverse barrier before TP.
            barrier=max(sl,liq) if d==1 else min(sl,liq)
            isliq=d*(liq-sl)>=0
            if d*(o[j]-barrier)<=0:
                exit=o[j];reason=2 if d*(o[j]-liq)<=0 else 0;break
            if mode==5 and j>i and cross[j]==-d:
                exit=o[j];reason=1;break
            adverse=l[j] if d==1 else h[j]
            favorable=h[j] if d==1 else l[j]
            if d*(adverse-barrier)<=0:
                exit=barrier;reason=2 if isliq else 0;break
            if mode<5 and d*(favorable-tp)>=0:
                exit=tp;reason=1;break
            # Trail after a completed minute; never use future favorable price
            # to move stop and then fill it in the same minute.
            if mode==6:
                if d*(favorable-best)>0:best=favorable
                if d*(best-entry)>=risk:
                    candidate=best-d*risk
                    if d*(candidate-sl)>0:sl=candidate
            exit=c[j]
        free=j+1
        fee=Q*(entry+exit)*FEE
        net=Q*d*(exit-entry)-fee
        wallet+=net;peak=max(peak,wallet);dd=max(dd,peak-wallet)
        mo=months[j]
        monthly[mo,0]+=net;monthly[mo,1]+=max(net,0.);monthly[mo,2]+=max(-net,0.);monthly[mo,3]+=fee
        monthly[mo,4]+=net-Q*entry*.0005
        counts[mo,0]+=1;counts[mo,1]+=net>0;counts[mo,2]+=reason==2;counts[mo,3]+=reason==3
    return wallet,peak,dd

def blocks(year):
    ms=[f"{year}-{m:02d}" for m in range(2 if year==2024 else 1,13)]
    x=np.concatenate([data.loadmonth(m) for m in ms])
    assert np.all(np.diff(x[:,0])>0)
    coverage={m:0 for m in ms}
    result=[]
    for z in np.split(x,np.flatnonzero(np.diff(x[:,0])!=60)+1):
        if not len(z):continue
        start=((int(z[0,0])+14399)//14400)*14400
        z=z[z[:,0]>=start]
        if len(z)<301:continue
        assert np.all(np.diff(z[:,0])==60)
        mo=np.array([data.dt(int(t)).month-1 for t in z[:,0]],np.int64)
        for m,v in zip(*np.unique(mo,return_counts=True)):
            coverage[f"{year}-{m+1:02d}"]+=int(v)
        result.append((z,mo))
    return result,coverage

def writecsv(path,rows):
    with path.open("w",newline="") as f:
        w=csv.DictWriter(f,fieldnames=list(rows[0]));w.writeheader();w.writerows(rows)

def main():
    OUT.mkdir(parents=True,exist_ok=True)
    models=[(tf,k,m,e) for tf in TFS for k in range(7) for m in MULT for e in range(7)]
    records={};coverage={}
    for year in (2024,2025):
        bs,coverage[year]=blocks(year)
        # Independent $100 wallet per year; carry across observed contiguous blocks.
        states={model:[CAP,CAP,0.,np.zeros((12,5)),np.zeros((12,5),np.int64)] for model in models}
        for b,mo in bs:
            o,h,l,c=b[:,1:].T.copy()
            for tf in TFS:
                prepared=prepare(b,tf)
                if prepared is None:continue
                events,cross=prepared
                for k,(idx,side,at) in enumerate(events):
                    for m in MULT:
                        for e in range(7):
                            state=states[(tf,k,m,e)]
                            state[:3]=run(o,h,l,c,mo,idx,side,at,cross,mult=m,mode=e,reward=REWARDS[e],wallet=state[0],peak=state[1],monthly=state[3],counts=state[4],dd=state[2])
        records[year]=states
        print("YEAR_DONE",year,"blocks",len(bs),"models",len(models),flush=True)
    rows=[];months=[]
    for tf,k,m,e in models:
        model=(tf,k,m,e);a,b=(records[y][model] for y in (2024,2025))
        key=dict(family=FAMILIES[k],tf=tf,sl_atr=m,exit=EXITS[e])
        s=dict(key)
        for year,state in ((2024,a),(2025,b)):
            x=state[3];n=state[4];v=x[:,0];t=int(n[:,0].sum())
            s.update({f"net_{year}":float(v.sum()),f"positive_{year}":int((v>0).sum()),f"negative_{year}":int((v<0).sum()),f"trades_{year}":t,f"winrate_{year}":float(n[:,1].sum()/t*100) if t else 0.,f"pf_{year}":float(x[:,1].sum()/x[:,2].sum()) if x[:,2].sum()>0 else None,f"dd_{year}":state[2],f"stress_{year}":float(x[:,4].sum()),f"liq_proxy_{year}":int(n[:,2].sum()),f"boundary_{year}":int(n[:,3].sum()),f"reject_{year}":int(n[:,4].sum())})
            for i in range(1 if year==2024 else 0,12):
                months.append(dict(key,month=f"{year}-{i+1:02d}",net=float(v[i]),trades=int(n[i,0]),wins=int(n[i,1]),fees=float(x[i,3]),stress_net=float(x[i,4]),boundary_exits=int(n[i,3]),liquidation_proxy=int(n[i,2])))
        rows.append(s)
    # Freeze one candidate per family on 2024 only; 2025 is report-only validation.
    def train(s):
        return (s["liq_proxy_2024"]==0,s["trades_2024"]>=20,s["stress_2024"]>0,s["positive_2024"],s["stress_2024"],-s["dd_2024"])
    selected=[max((s for s in rows if s["family"]==f),key=train) for f in FAMILIES]
    writecsv(OUT/"all_models.csv",rows);writecsv(OUT/"monthly.csv",months);writecsv(OUT/"frozen_2024_selection.csv",selected)
    (OUT/"coverage.json").write_text(json.dumps(coverage,indent=2))
    (OUT/"assumptions.json").write_text(json.dumps(dict(capital=CAP,quantity=Q,leverage=LEV,fee_gst=FEE,slippage=0,stress_extra_roundtrip=.0005,margin="fixed qty entry margin check, illustrative trade-price liquidation at 9.5% adverse move, not real mark liquidation",funding="excluded",gap_policy="force exit at last observed close, reset indicators and 60 completed signal bars after each gap; boundary exits flagged; no fills across missing minutes",monthly="UTC realized P&L by exit month, no mark to market",selection="2024 only, 2025 validation; both periods previously explored"),indent=2))
    print("COVERAGE",json.dumps(coverage),flush=True)
    for s in selected:print("FROZEN",json.dumps(s,allow_nan=False),flush=True)
    print("COUNTS",json.dumps(dict(models=len(rows),both_positive=sum(s["net_2024"]>0 and s["net_2025"]>0 for s in rows),both_stress_positive=sum(s["stress_2024"]>0 and s["stress_2025"]>0 for s in rows),max_positive_months=max(s["positive_2024"]+s["positive_2025"] for s in rows))),flush=True)

if __name__=="__main__":main()
