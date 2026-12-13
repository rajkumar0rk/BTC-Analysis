"""Execution sensitivity of archived 15m EMA20/Supertrend entry, BTC and ETH.
Same signals and nominal trailing thresholds; conservative 1m stop-first,
trailing moves effective next minute. Fixed $10 margin, 100x notional ceiling,
$100 wallet; approximate preliquidation protection, no actual mark/funding.
January 2025 through October 2026 UTC, common archive window.
"""
from pathlib import Path
import json, hashlib, math
import numpy as np
import pandas as pd

def rma(s,n):
 v=s.to_numpy(dtype=float);out=np.full(len(v),np.nan)
 valid=np.flatnonzero(~np.isnan(v));seed=valid[n-1]
 out[seed]=np.mean(v[valid[:n]])
 for i in range(seed+1,len(v)):
  out[i]=(out[i-1]*(n-1)+v[i])/n
 return pd.Series(out,index=s.index)

def indicators(x):
 prev=x.close.shift(1)
 tr=pd.concat([x.high-x.low,(x.high-prev).abs(),(x.low-prev).abs()],axis=1).max(axis=1)
 atr10=rma(tr,10);atr14=rma(tr,14)
 ema=x.close.ewm(alpha=2/21,adjust=False).mean()
 mid=(x.high+x.low)/2
 ub=(mid+3*atr10).to_numpy();lb=(mid-3*atr10).to_numpy()
 close=x.close.to_numpy();final_up=np.full(len(x),np.nan);final_lo=np.full(len(x),np.nan)
 direction=np.full(len(x),0,dtype=np.int8);st=np.full(len(x),np.nan)
 for i in range(len(x)):
  if np.isnan(ub[i]):continue
  if i==0 or np.isnan(final_up[i-1]):
   final_up[i]=ub[i];final_lo[i]=lb[i];direction[i]=1;st[i]=final_up[i];continue
  pu=final_up[i-1];pl=final_lo[i-1]
  final_up[i]=ub[i] if (ub[i]<pu or close[i-1]>pu) else pu
  final_lo[i]=lb[i] if (lb[i]>pl or close[i-1]<pl) else pl
  if direction[i-1]==1:direction[i]= -1 if close[i]>final_up[i] else 1
  else:direction[i]=1 if close[i]<final_lo[i] else -1
  st[i]=final_lo[i] if direction[i]==-1 else final_up[i]
 x=x.copy()
 x['ema']=ema;x['atr14']=atr14;x['st']=st;x['dir']=direction
 x['atr_ratio']=atr14/atr14.shift(1).rolling(20,min_periods=20).mean()
 x['volume_ratio']=x.volume/x.volume.shift(1).rolling(20,min_periods=20).mean()
 return x


OUT=Path("analysis/positive_strategies_recheck")
FEE=.00059
def load(asset):
    root=Path("data/delta_india")/asset/"1m"
    manifest=json.loads((root/"manifest.json").read_text())
    frames=[]
    for p in manifest["partitions"]:
        if not "2025-01"<=p["file"][:7]<="2026-10":continue
        f=root/p["file"];assert hashlib.sha256(f.read_bytes()).hexdigest()==p["sha256_gzip"]
        a=pd.read_csv(f);assert len(a)==p["observed_candles"]
        frames.append(a[["time","open","high","low","close","volume"]])
    d=pd.concat(frames,ignore_index=True).sort_values("time")
    assert not d.time.duplicated().any()
    d.index=pd.to_datetime(d.time,unit="s",utc=True)
    return d

def replay(d,asset,offer):
    tick=.5 if asset=="BTCUSD" else .05
    lot=.001 if asset=="BTCUSD" else .01
    slip=5. if asset=="BTCUSD" else .2
    t=d.time.to_numpy(np.int64);o=d.open.to_numpy(float);h=d.high.to_numpy(float);l=d.low.to_numpy(float);c=d.close.to_numpy(float)
    b=d.resample("15min").agg(dict(open="first",high="max",low="min",close="last",volume="sum",time="count"))
    valid=b.time.eq(15);b=b[valid].copy()
    # Restart indicators across missing 15m bars; no fabricated data.
    groups=(b.index.to_series().diff()!=pd.Timedelta(minutes=15)).cumsum()
    enriched=[]
    for _,z in b.groupby(groups):
        if len(z)>=36:enriched.append(indicators(z))
    x=pd.concat(enriched);x["prevdir"]=x.dir.shift(1)
    x["contiguous"]=x.index.to_series().diff()==pd.Timedelta(minutes=15)
    signals={}
    for r in x.itertuples():
        if not r.contiguous or not (r.atr_ratio>=1 and r.volume_ratio>=1.5):continue
        s=1 if r.dir==r.prevdir==-1 and r.low<=r.ema<r.close else -1 if r.dir==r.prevdir==1 and r.high>=r.ema>r.close else 0
        if s:signals[int(r.Index.timestamp())+900]=(s,float(r.atr14))
    flips={int(r.Index.timestamp())+900:int(r.dir) for r in x.itertuples() if r.contiguous and r.dir!=r.prevdir and r.dir in (-1,1)}
    cash=100.;pos=None;rows=[];skips=0;peak=100.;dd=0.
    def close(j,px,reason):
        nonlocal cash,pos,peak,dd
        s,q,ep,opened,sl,best,activated,ef,margin,liq=pos
        xp=px-s*slip;fee=0. if offer and t[j]+60-opened<=1800 else q*xp*FEE
        net=s*q*(xp-ep)-ef-fee;cash+=net
        peak=max(peak,cash);dd=max(dd,(peak-cash)/peak*100)
        rows.append(dict(entry=int(opened),exit=int(t[j]),side=s,net=net,reason=reason,fees=ef+fee,equity=cash));pos=None
    for j,ts in enumerate(t):
        exited=False
        if pos and (j>0 and ts-t[j-1]>60):
            close(j,o[j],"gap");exited=True
        if pos and flips.get(ts)==pos[0]:
            close(j,o[j],"flip");exited=True
        if pos is None and not exited and ts in signals:
            s,a=signals[ts];ep=o[j]+s*slip;q=math.floor(1000/(ep*lot)+1e-10)*lot
            margin=q*ep/100;ef=q*ep*FEE
            if q<=0 or cash<margin+ef:skips+=1
            else:
                liq=(ep-ep/100)/(1-.0025) if s==1 else (ep+ep/100)/(1+.0025)
                buffer=max(tick,ep/80000)
                sl=ep-s*max(tick,round(2*a/tick)*tick)
                sl=max(sl,liq+buffer) if s==1 else min(sl,liq-buffer)
                pos=[s,q,ep,int(ts),sl,ep,False,ef,margin,liq]
        if not pos:continue
        s,q,ep,opened,sl,best,activated,ef,margin,liq=pos
        # Existing stop is checked before observing this minute's favorable extreme.
        hit=l[j]<=sl if s==1 else h[j]>=sl
        if hit:
            px=min(o[j],sl) if s==1 else max(o[j],sl)
            close(j,px,"trail" if activated else "stop");continue
        best=max(best,h[j]) if s==1 else min(best,l[j])
        act=150. if asset=="BTCUSD" else max(tick,round(ep*150/80000/tick)*tick)
        dist=50. if asset=="BTCUSD" else max(tick,round(ep*50/80000/tick)*tick)
        if s*(best-ep)>=act:
            activated=True;sl=max(sl,best-dist) if s==1 else min(sl,best+dist)
        pos=[s,q,ep,opened,sl,best,activated,ef,margin,liq]
    if pos:close(len(t)-1,c[-1],"cutoff")
    tr=pd.DataFrame(rows)
    if tr.empty:return dict(asset=asset,offer=offer,trades=0),tr
    tr["month"]=pd.to_datetime(tr.exit,unit="s",utc=True).dt.strftime("%Y-%m")
    v=tr.net;monthly=v.groupby(tr.month).sum().reindex(pd.period_range("2025-01","2026-10",freq="M").astype(str),fill_value=0)
    summary=dict(asset=asset,offer=offer,first=str(d.index[0]),last=str(d.index[-1]),candles=len(d),missing_minutes=int((t[-1]-t[0])//60+1-len(t)),signals=len(signals),trades=len(tr),wins=int((v>0).sum()),win_pct=round(100*(v>0).mean(),2),net_usd=round(v.sum(),4),end_cash=round(cash,4),pf=round(v[v>0].sum()/-v[v<0].sum(),4) if (v<0).any() else None,max_closed_dd_pct=round(dd,2),positive_months=int((monthly>0).sum()),negative_months=int((monthly<0).sum()),flat_months=int((monthly==0).sum()),skipped_wallet=skips,fees=round(tr.fees.sum(),4),monthly={k:round(float(v),4) for k,v in monthly.items()})
    return summary,tr

def main():
    OUT.mkdir(parents=True,exist_ok=True);summaries=[]
    for asset in ("BTCUSD","ETHUSD"):
        d=load(asset)
        for offer in (False,True):
            s,tr=replay(d,asset,offer);summaries.append(s);tr.to_csv(OUT/f"{asset}_{offer}.csv",index=False)
            print("RECHECK "+json.dumps(s),flush=True)
    (OUT/"summary.json").write_text(json.dumps(summaries,indent=2))
if __name__=="__main__":main()
