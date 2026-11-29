import itertools as it
from pathlib import Path
import numpy as np
import pandas as pd
P=Path("data/delta_india/BTCUSD/2024_verified_archive/trade_1m")
files=[P/f"2024-{i:02}.csv.gz" for i in range(3,13)]
assert all(f.exists() for f in files)
d=pd.concat([pd.read_csv(f) for f in files],ignore_index=True)
d["time"]=pd.to_datetime(d.time.astype("int64"),unit="s",utc=True).dt.tz_convert("Asia/Kolkata")
d=d.set_index("time").sort_index()
assert len(d)>0 and not d.index.has_duplicates and d.index.to_series().diff().iloc[1:].eq(pd.Timedelta(minutes=1)).all()
assert not d[["open","high","low","close","volume"]].isna().any().any()
print("COVERAGE",len(d),d.index[0],d.index[-1])
# Exclude partial IST days at dataset edges.
first=d.index[0].normalize()+pd.DateOffset(days=int(d.index[0]!=d.index[0].normalize()))
last=d.index[-1].normalize()+pd.DateOffset(days=int(d.index[-1].hour==23 and d.index[-1].minute==59))
d=d[(d.index>=first)&(d.index<last)]
h=d.resample("1h").agg(dict(open="first",high="max",low="min",close="last",volume="sum"))
h=h[d.close.resample("1h").count()==60].copy()
day=h.index.normalize()
h["vw"]=(((h.high+h.low+h.close)/3*h.volume).groupby(day).cumsum()/h.volume.groupby(day).cumsum().replace(0,np.nan))
tr=pd.concat([h.high-h.low,(h.high-h.close.shift()).abs(),(h.low-h.close.shift()).abs()],axis=1).max(axis=1)
atr=tr.ewm(alpha=1/14,adjust=False,min_periods=14).mean()
h["vr"]=h.volume/h.volume.rolling(20).mean().shift().replace(0,np.nan)
h["ar"]=atr/atr.rolling(20).mean().shift().replace(0,np.nan)
a=d[["open","high","low","close"]].to_numpy()
dates=d.index.normalize()
# Each entry is at the next hour open, after all required confirmation bars close.
# Session VWAP uses IST midnight and HLC3 on completed hourly bars.
side=np.sign(h.close-h.vw).fillna(0).astype(int)
wick=((side==1)&(h.low>h.vw))|((side==-1)&(h.high<h.vw))
tps=[100,200,300,400,500]; sls=[100,200,300,400,500,800,1000]
# Maker 0.02% assumed, GST 18%; offer waives exit fee strictly below 30 min.
# Also report mixed maker/taker and no-offer sensitivity for each candidate.
maker=.0002*1.18; taker=.0005*1.18
cache={}
def replay(pos,s,tp,sl):
 key=(pos,s,tp,sl)
 if key in cache:return cache[key]
 entry=a[pos,0]; end=dates.searchsorted(dates[pos]+pd.DateOffset(days=1))
 exit=a[end-1,3]; held=end-pos; reason="eod"
 stop=entry-s*sl; target=entry+s*tp
 for j in range(pos,end):
  o,hi,lo,c=a[j]
  if s*(o-stop)<=0:exit=o;reason="sl";held=j-pos+1;break
  if s*(o-target)>=0:exit=target;reason="tp";held=j-pos+1;break
  sh=lo<=stop if s==1 else hi>=stop
  th=hi>=target if s==1 else lo<=target
  if sh or th:
   firstlow=c>o or (c==o and o-lo<=hi-o)
   stopfirst=firstlow if s==1 else not firstlow
   reason="sl" if sh and (not th or stopfirst) else "tp"
   exit=stop if reason=="sl" else target;held=j-pos+1;break
 gross=s*(exit-entry)
 fee=maker*entry+(0 if held<30 else maker*exit)
 mixed=maker*entry+(0 if held<30 else (maker if reason=="tp" else taker)*exit)
 result=(gross-fee,gross-maker*(entry+exit),gross-mixed,gross-taker*(entry+exit),gross)
 cache[key]=result
 return result
rows=[]; months=[]
candidates=[(3,False,"weekday",0,1.25,500,1000),(3,False,"weekday",2,0,500,300),(2,True,"weekday",1,.75,400,1000),(2,True,"weekday",1,.75,500,800),(2,False,"weekday",2,1.25,200,300),(2,False,"weekday",1.25,1.5,100,800),(3,False,"weekend",1.5,.75,100,800)]
for n,w,week,vr,ar,tp0,sl0 in candidates:
 mask=side.ne(0)
 if n==3:
  mask &= side.eq(side.shift()) & pd.Series(day,index=h.index).eq(pd.Series(day,index=h.index).shift())
 if w:mask &= wick
 if vr:mask &= h.vr.ge(vr)
 if ar:mask &= h.ar.ge(ar)
 entries=[]; seen=set()
 for t in h.index[mask]:
  at=t+pd.Timedelta(hours=1)
  if at.normalize()!=t.normalize() or at.year!=2024 or (at.dayofweek<5)!=(week=="weekday") or at.date() in seen or at not in d.index:continue
  seen.add(at.date());entries.append((d.index.get_loc(at),int(side.loc[t]),at.strftime("%Y-%m")))
 for tp,sl in [(tp0,sl0)]:
  vals=np.array([replay(p,s,tp,sl) for p,s,m in entries]).reshape(-1,5)
  v=vals[:,0]; equity=np.r_[0,np.cumsum(v)]
  monthly={m:0. for m in [f"2024-{i:02}" for i in range(3,13)]}
  for (_,_,m),x in zip(entries,v):monthly[m]+=x
  wins=v[v>0].sum(); losses=-v[v<0].sum()
  r=dict(entry=n,wick=w,days=week,volume_ratio=vr,atr_ratio=ar,tp=tp,sl=sl,trades=len(v),net=round(v.sum(),2),win_rate=round(100*(v>0).mean(),2) if len(v) else 0,pf=round(wins/losses,4) if losses else None,dd=round((np.maximum.accumulate(equity)-equity).max(),2),positive_months=sum(x>0 for x in monthly.values()),maker_no_offer=round(vals[:,1].sum(),2),mixed_offer=round(vals[:,2].sum(),2),taker_no_offer=round(vals[:,3].sum(),2),gross=round(vals[:,4].sum(),2))
  rows.append(r); months.append({**r,**{k:round(v,2) for k,v in monthly.items()}})
out=Path("analysis/vwap_filter_2024");out.mkdir(parents=True,exist_ok=True)
res=pd.DataFrame(rows);assert len(res)==len(candidates)
res.to_csv(out/"summary.csv",index=False)
pd.DataFrame(months).to_csv(out/"monthly.csv",index=False)
print("FROZEN CANDIDATES 2024")
print(res.to_string(index=False))
print("MONTHLY")
print(pd.DataFrame(months).to_string(index=False))
