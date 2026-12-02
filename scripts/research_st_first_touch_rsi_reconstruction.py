"""Independent reconstruction; not a reproduction of the unrecovered 265-case runner.
Research only. No orders. UTC 2025, completed HTF bars, intraminute Color model.
Fixed $1000 entry notional for comparable normalized P&L; no funding, slippage or liquidation.
"""
import json
from pathlib import Path
import numpy as np
import pandas as pd

OUT=Path("analysis/st_first_touch_rsi_reconstruction_2025")
OUT.mkdir(parents=True,exist_ok=True)
START=pd.Timestamp("2025-01-01",tz="UTC")
END=pd.Timestamp("2026-01-01",tz="UTC")
FEE=.00059
NOTIONAL=1000.
FILTERS=["original","A","B","C","D","E","F"]

def wilder(x,n):
    a=np.asarray(x,dtype=float)
    z=np.full(len(a),np.nan)
    good=np.flatnonzero(np.isfinite(a))
    if len(good)<n:return z
    first=good[n-1]
    z[first]=a[good[:n]].mean()
    for i in range(first+1,len(a)):
        z[i]=(z[i-1]*(n-1)+a[i])/n if np.isfinite(a[i]) else z[i-1]
    return z

def bars(f,rule):
    b=f.resample(rule,label="right",closed="left").agg({"open":"first","high":"max","low":"min","close":"last"})
    b["atr14"]=wilder(pd.concat([b.high-b.low,(b.high-b.close.shift()).abs(),(b.low-b.close.shift()).abs()],axis=1).max(axis=1),14)
    b["atr10"]=wilder(pd.concat([b.high-b.low,(b.high-b.close.shift()).abs(),(b.low-b.close.shift()).abs()],axis=1).max(axis=1),10)
    b["ema20"]=b.close.ewm(span=20,adjust=False,min_periods=20).mean()
    b["ema9"]=b.close.ewm(span=9,adjust=False,min_periods=9).mean()
    d=b.close.diff()
    up=wilder(d.clip(lower=0),14);dn=wilder(-d.clip(upper=0),14)
    b["rsi"]=np.divide(100*up,up+dn,out=np.full(len(b),50.),where=(up+dn)>0)
    b.loc[~np.isfinite(up+dn),"rsi"]=np.nan
    b["prior_rsi"]=b.rsi.shift()
    hi=(b.high+b.low)/2+3*b.atr10
    lo=(b.high+b.low)/2-3*b.atr10
    c=b.close.to_numpy()
    u=hi.to_numpy().copy();l=lo.to_numpy().copy()
    direction=np.zeros(len(b),dtype=int)
    for j in range(len(b)):
        if not np.isfinite(u[j]):continue
        if j==0 or not np.isfinite(u[j-1]):
            direction[j]=-1
            continue
        if not (u[j]<u[j-1] or c[j-1]>u[j-1]):u[j]=u[j-1]
        if not (l[j]>l[j-1] or c[j-1]<l[j-1]):l[j]=l[j-1]
        direction[j]=(1 if c[j]>u[j] else -1) if direction[j-1]<0 else (-1 if c[j]<l[j] else 1)
    b["direction"]=direction
    return b

def accepts(mode,side,r,prev):
    if mode=="original":return True
    if not np.isfinite(r) or not np.isfinite(prev):return False
    if mode=="A":return side*(r-50)>0
    if mode=="B":return r>55 if side==1 else r<45
    if mode=="C":return r>60 if side==1 else r<40
    if mode=="D":return 50<=r<=70 if side==1 else 30<=r<=50
    if mode=="E":return side*(r-prev)>0
    if mode=="F":return side*(r-50)>0 and side*(r-prev)>0
    raise ValueError(mode)

def load(symbol):
    root=Path("data/delta_india")/symbol/"1m"
    months=[str(p) for p in pd.period_range("2025-01","2025-12",freq="M")]
    files=[root/(m+".csv.gz") for m in months]
    assert all(p.exists() for p in files), "Missing 2025 partitions: "+str([str(p) for p in files if not p.exists()])
    warm=root/"2024-12.csv.gz"
    if warm.exists():files.insert(0,warm)
    f=pd.concat([pd.read_csv(p,usecols=["time","open","high","low","close"]) for p in files],ignore_index=True)
    f=f.sort_values("time")
    assert not f.time.duplicated().any(),"duplicate minute"
    assert (np.diff(f.time.to_numpy())==60).all(),"gap in archive"
    f.index=pd.to_datetime(f.time,unit="s",utc=True)
    f=f.loc[f.index<END]
    assert len(f.loc[f.index>=START])==525600,"incomplete 2025"
    return f

def replay(f,h,m,mode,symbol,flip_exit):
    # Completed HTF bars at their right-labelled timestamps only.
    times=f.index
    hours=h.index.get_indexer(times,method="pad")
    mins=m.index.get_indexer(times,method="pad")
    O,H,L,C=(f[k].to_numpy() for k in ["open","high","low","close"])
    hd,he,ha,hr,hp,hc,h9=(h[k].to_numpy() for k in ["direction","ema20","atr14","rsi","prior_rsi","close","ema9"])
    ma=m.atr14.to_numpy()
    start=max(times.searchsorted(START),6000)
    prevhour=hours[start-1];armed=False;side=0;entry=0.;stop=0.;peak=0.;ei=-1;bad=0;ledger=[];signals=[]
    def close(i,price,reason):
        nonlocal side
        qty=NOTIONAL/entry
        gross=side*(price-entry)*qty
        normal=gross-FEE*qty*(entry+price)
        offer=gross-FEE*qty*(entry+(price if i-ei>=30 else 0))
        ledger.append(dict(signal=str(times[ei]),side=side,entry=entry,exit=price,exit_time=str(times[i]),reason=reason,minutes=i-ei,gross=gross,normal=normal,offer=offer,rsi=float(hr[hours[ei]])))
        side=0
    for i in range(start,len(times)):
        j=hours[i];k=mins[i]
        if j<1 or k<0 or not np.isfinite(he[j]+ha[j]+ma[k]):continue
        if j!=prevhour:
            flip=hd[j]!=hd[prevhour] and hd[prevhour]!=0 and hd[j]!=0
            if flip:armed=True
            if side:
                if flip and flip_exit:close(i,O[i],"opposite_st")
                elif symbol=="ETHUSD":
                    bad=bad+1 if side*(hc[j]-h9[j])<0 else 0
                    if bad>=2:close(i,O[i],"ema9_two_closes")
            prevhour=j
        # Favorable peak only from visited points; update ATR from completed 5m.
        def update(p):
            nonlocal peak,stop
            if symbol=="BTCUSD":
                peak=max(peak,p) if side==1 else min(peak,p)
                v=peak-side*ma[k]
                stop=max(stop,v) if side==1 else min(stop,v)
        # Color: bullish O-L-H-C, bearish O-H-L-C; doji nearer extreme first.
        lowfirst=C[i]>O[i] or (C[i]==O[i] and O[i]-L[i]<=H[i]-O[i])
        path=[O[i],L[i],H[i],C[i]] if lowfirst else [O[i],H[i],L[i],C[i]]
        if side:
            if side*(O[i]-stop)<=0:close(i,O[i],"stop_gap")
            else:
                update(O[i])
                if side*(O[i]-stop)<=0:close(i,O[i],"stop")
        for a,b in zip(path,path[1:]):
            if armed and min(a,b)<=he[j]<=max(a,b):
                touch=float(he[j])
                # Advance existing trade only as far as the touch, not past it.
                if side:
                    if side*(touch-stop)<=0:close(i,stop,"stop")
                    else:update(touch)
                armed=False
                d=int(hd[j]);r=float(hr[j])
                passed=accepts(mode,d,r,float(hp[j]))
                signals.append(dict(signal=str(times[i]),side=d,rsi=r,accepted=passed,blocked=bool(side)))
                if not side and passed and d:
                    side=d;entry=touch;ei=i;bad=0;peak=entry
                    stop=entry-side*ha[j]*(2 if symbol=="BTCUSD" else 1)
                    update(entry)
            if side:
                if side*(b-stop)<=0:close(i,stop,"stop")
                else:update(b)
    if side:close(len(times)-1,C[-1],"year_end")
    return ledger,signals

def main():
    result=[]
    for symbol in ["BTCUSD","ETHUSD"]:
        f=load(symbol);h=bars(f,"1h");m=bars(f,"5min")
        for flip_exit in ([True,False] if symbol=="BTCUSD" else [True]):
            baseline=None
            for mode in FILTERS:
                trades,signals=replay(f,h,m,mode,symbol,flip_exit)
                t=pd.DataFrame(trades,columns=["signal","side","entry","exit","exit_time","reason","minutes","gross","normal","offer","rsi"])
                s=pd.DataFrame(signals)
                name=f"{symbol}_flip{int(flip_exit)}_{mode}"
                t.to_csv(OUT/(name+"_trades.csv"),index=False);s.to_csv(OUT/(name+"_signals.csv"),index=False)
                if baseline is None:baseline=t.copy()
                key=lambda df:set(zip(df.signal,df.side))
                newkeys=key(t)
                removed=baseline.loc[[(a,b) not in newkeys for a,b in zip(baseline.signal,baseline.side)]]
                added=key(t)-key(baseline)
                eq=t.offer.cumsum();dd=(eq.cummax().clip(lower=0)-eq).max() if len(t) else 0
                monthly=t.groupby(t.exit_time.str[:7]).offer.sum()
                r=dict(symbol=symbol,flip_exit=flip_exit,filter=mode,trades=len(t),wins=int((t.offer>0).sum()),losses=int((t.offer<0).sum()),breakeven=int((t.offer==0).sum()),net_normal=round(t.normal.sum(),2),net_offer=round(t.offer.sum(),2),max_closed_dd=round(float(dd),2),positive_months=int((monthly>0).sum()),removed_baseline_wins=int((removed.offer>0).sum()),removed_baseline_losses=int((removed.offer<0).sum()),new_trade_ids=len(added),rejected_touch_signals=int((~s.accepted).sum()) if len(s) else 0)
                result.append(r);print(json.dumps(r),flush=True)
    pd.DataFrame(result).to_csv(OUT/"summary.csv",index=False)
    (OUT/"assumptions.json").write_text(json.dumps(dict(model="reconstruction",notional=NOTIONAL,fee_side=FEE,offer="hypothetical exit fee waived if holding <30 min; minute-level approximation",slippage=0,funding=False,liquidation=False,warmup="100h minimum",first_touch="rejected touch consumes cycle",period="UTC 2025"),indent=2))
if __name__=="__main__":main()
