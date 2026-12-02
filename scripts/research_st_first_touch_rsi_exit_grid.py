"""Research sweep on the previous reconstructed first-touch entry; no orders.
Completed HTF indicators; same Color path, same entry/fee model, UTC 2025.
"""
import json, itertools
from pathlib import Path
import numpy as np
import pandas as pd
from numba import njit
from research_st_first_touch_rsi_reconstruction import load,bars,accepts,START,FEE,NOTIONAL,FILTERS

OUT=Path("analysis/st_first_touch_rsi_exit_grid_2025")
OUT.mkdir(parents=True,exist_ok=True)

# Units: 0 absent, 1 fixed price points, 2 fraction of entry, 3 1H ATR.
# Exit modes: 0 bracket only, 1 ST flip, 2 EMA9, 3 EMA20.
# Trailing units: 0 none, 1 points, 2 fraction of entry, 3 current 5m ATR, 4 current 1h ATR.
def grid(symbol):
    pts=[100,200,300,500,1000,2000] if symbol=="BTCUSD" else [5,10,15,25,50,100]
    a=[]
    def add(family,slunit,sl,tpunit=0,tp=0,trailunit=0,trail=0,act=0,mode=1,closes=1,be=0):
        a.append(dict(family=family,slunit=slunit,sl=sl,tpunit=tpunit,tp=tp,trailunit=trailunit,trail=trail,act=act,mode=mode,closes=closes,be=be))
    if symbol=="BTCUSD":add("previous",3,2,trailunit=3,trail=1)
    else:add("previous",3,1,mode=2,closes=2)
    for sl,tp in itertools.product(pts,pts):
        add("fixed_points",1,sl,1,tp)
    for sl,tp in itertools.product([.0025,.005,.01,.015,.02],[.0025,.005,.01,.02,.03,.04]):
        add("fixed_pct",2,sl,2,tp)
    for sl,tp in itertools.product([.5,1,1.5,2,3],[.5,1,1.5,2,3,4]):
        add("atr_bracket",3,sl,3,tp)
    for sl,trail,act in itertools.product([1,2,3],[.5,1,2],[0,1,2]):
        add("atr5_trailing",3,sl,trailunit=3,trail=trail,act=act)
    for sl,trail,act in itertools.product([1,2,3],[1,2,3],[0,1,2]):
        add("atr60_trailing",3,sl,trailunit=4,trail=trail,act=act)
    for sl,trail,act in itertools.product([pts[1],pts[3],pts[4]],[pts[0],pts[1],pts[2]],[0,1,2]):
        add("fixed_trailing",1,sl,trailunit=1,trail=trail,act=act)
    for sl,trail,act in itertools.product([.005,.01,.02],[.0025,.005,.01],[0,1,2]):
        add("pct_trailing",2,sl,trailunit=2,trail=trail,act=act)
    for sl,mode,closes in itertools.product([.5,1,2,3],[2,3],[1,2]):
        add("ema_exit",3,sl,mode=mode,closes=closes)
    for sl in [.5,1,1.5,2,3]:
        add("st_exit",3,sl,mode=1)
    for sl,tp,be in itertools.product([1,2],[2,3,4],[1,1.5]):
        add("atr_breakeven",3,sl,3,tp,be=be)
    # Compare pure bracket versus ST protective exit on a compact RR grid.
    for sl,tp in itertools.product([.5,1,2],[1,2,3,4]):
        add("atr_bracket_only",3,sl,3,tp,mode=0)
    # Explicit R multiples; both pure brackets and ST-protected brackets.
    for unit,levels,label in [(1,pts,"points"),(2,[.0025,.005,.01,.015,.02],"pct"),(3,[.5,1,1.5,2,3],"atr")]:
        for sl,rr,mode in itertools.product(levels,[.5,1,1.5,2,2.5,3,4,5],[0,1]):
            add("rr_"+label+("_st" if mode else "_only"),unit,sl,unit,sl*rr,mode=mode)
            a[-1]["rr"]=rr
    # Report all named test rows, including overlapping parameter tuples.
    return a

@njit
def distance(unit,val,entry,atr):
    if unit==1:return val
    if unit==2:return val*entry
    if unit==3:return val*atr
    return np.inf

@njit
def tighten(side,entry,peak,stop,risk,trailunit,trail,act,be,a5,a60):
    if side==1:gain=peak-entry
    else:gain=entry-peak
    if be>0 and gain>=be*risk:
        # Raw entry-price breakeven, not fee-adjusted.
        stop=max(stop,entry) if side==1 else min(stop,entry)
    if trailunit and gain>=act*risk:
        d=trail if trailunit==1 else (trail*entry if trailunit==2 else (trail*a5 if trailunit==3 else trail*a60))
        v=peak-side*d
        stop=max(stop,v) if side==1 else min(stop,v)
    return stop

@njit
def advance(side,entry,peak,stop,target,risk,p,trailunit,trail,act,be,a5,a60):
    # Each segment is monotonic. Test existing barriers before updating the peak.
    if side*(p-stop)<=0:return peak,stop,stop,1
    if side*(p-target)>=0:return peak,stop,target,2
    peak=max(peak,p) if side==1 else min(peak,p)
    stop=tighten(side,entry,peak,stop,risk,trailunit,trail,act,be,a5,a60)
    return peak,stop,0.,0

@njit
def run(O,H,L,C,hour,minute,hd,he,ha,hc,h9,h20,ma,touch_i,touch_seg,touch_side,allowed,slunit,sl,tpunit,tp,trailunit,trail,act,mode,closes,be):
    n=len(O); cap=len(touch_i)+1
    out=np.zeros((cap,8)); count=0
    cursor=0;side=0;entry=0.;peak=0.;stop=0.;target=0.;risk=0.;ei=0;sid=0;bad=0
    i=touch_i[0] if len(touch_i) else n
    while i<n:
        if not side:
            while cursor<len(touch_i) and (touch_i[cursor]<i or not allowed[cursor]):
                cursor+=1
            if cursor==len(touch_i):break
            i=touch_i[cursor]
        j=hour[i]; k=minute[i];a5=ma[k];a60=ha[j]
        if side:
            why=0; price=0.
            if i>ei and hour[i]!=hour[i-1]:
                flip=hd[j]!=hd[hour[i-1]] and hd[j]!=0 and hd[hour[i-1]]!=0
                if mode!=0 and flip:why=3;price=O[i]
                elif mode>=2:
                    e=h9[j] if mode==2 else h20[j]
                    bad=bad+1 if side*(hc[j]-e)<0 else 0
                    if bad>=closes:why=4;price=O[i]
            if not why:
                if side*(O[i]-stop)<=0:why=1;price=O[i]
                elif side*(O[i]-target)>=0:why=2;price=target
                else:
                    peak=max(peak,O[i]) if side==1 else min(peak,O[i])
                    stop=tighten(side,entry,peak,stop,risk,trailunit,trail,act,be,a5,a60)
                    if side*(O[i]-stop)<=0:why=1;price=O[i]
            if why:
                out[count]=np.array([sid,ei,i,side,entry,price,why,risk]);count+=1;side=0
        lowfirst=C[i]>O[i] or (C[i]==O[i] and O[i]-L[i]<=H[i]-O[i])
        p1=L[i] if lowfirst else H[i]
        p2=H[i] if lowfirst else L[i]
        for seg in range(3):
            b=p1 if seg==0 else (p2 if seg==1 else C[i])
            if cursor<len(touch_i) and touch_i[cursor]==i and touch_seg[cursor]==seg:
                touch=he[j]
                if side:
                    peak,stop,price,why=advance(side,entry,peak,stop,target,risk,touch,trailunit,trail,act,be,a5,a60)
                    if why:
                        out[count]=np.array([sid,ei,i,side,entry,price,why,risk]);count+=1;side=0
                if not side and allowed[cursor]:
                    side=touch_side[cursor];entry=touch;ei=i;sid=cursor;bad=0;peak=entry
                    risk=distance(slunit,sl,entry,a60)
                    stop=entry-side*risk
                    target=entry+side*distance(tpunit,tp,entry,a60)
                    stop=tighten(side,entry,peak,stop,risk,trailunit,trail,act,be,a5,a60)
                cursor+=1
            if side:
                peak,stop,price,why=advance(side,entry,peak,stop,target,risk,b,trailunit,trail,act,be,a5,a60)
                if why:
                    out[count]=np.array([sid,ei,i,side,entry,price,why,risk]);count+=1;side=0
        i+=1
    if side:
        out[count]=np.array([sid,ei,n-1,side,entry,C[-1],5,risk]);count+=1
    return out[:count]

def prepare(f,h,m):
    hours=h.index.get_indexer(f.index,method="pad")
    mins=m.index.get_indexer(f.index,method="pad")
    O,H,L,C=[f[k].to_numpy(dtype=float) for k in ["open","high","low","close"]]
    hd,he,ha,hc,h9=[h[k].to_numpy() for k in ["direction","ema20","atr14","close","ema9"]]
    ma=m.atr14.to_numpy()
    hr=h.rsi.to_numpy();hp=h.prior_rsi.to_numpy()
    start=max(f.index.searchsorted(START),6000)
    prev=hours[start-1];armed=False;idx=[];segs=[];sides=[];rsi=[];prior=[]
    for i in range(start,len(f)):
        j=hours[i];k=mins[i]
        if j<1 or k<0 or not np.isfinite(he[j]+ha[j]+ma[k]):continue
        if j!=prev:
            if hd[j]!=hd[prev] and hd[j]!=0 and hd[prev]!=0:armed=True
            prev=j
        if not armed or not L[i]<=he[j]<=H[i]:continue
        lowfirst=C[i]>O[i] or (C[i]==O[i] and O[i]-L[i]<=H[i]-O[i])
        p=[O[i],L[i],H[i],C[i]] if lowfirst else [O[i],H[i],L[i],C[i]]
        for seg,(a,b) in enumerate(zip(p,p[1:])):
            if min(a,b)<=he[j]<=max(a,b):
                idx.append(i);segs.append(seg);sides.append(hd[j]);rsi.append(hr[j]);prior.append(hp[j]);armed=False;break
    args=(O,H,L,C,hours,mins,hd,he,ha,hc,h9,he,ma,np.asarray(idx,dtype=np.int64),np.asarray(segs,dtype=np.int64),np.asarray(sides,dtype=np.int64))
    allowed={mode:np.array([accepts(mode,s,r,p) for s,r,p in zip(sides,rsi,prior)],dtype=np.bool_) for mode in FILTERS}
    return args,allowed

def evaluate(raw,months):
    sid=raw[:,0].astype(int); entry=raw[:,4]; exit=raw[:,5]
    qty=NOTIONAL/entry
    gross=raw[:,3]*(exit-entry)*qty
    normal=gross-FEE*qty*(entry+exit)
    offer=gross-FEE*qty*(entry+np.where(raw[:,2]-raw[:,1]>=30,exit,0))
    mi=months[raw[:,2].astype(int)]-1
    mo=np.bincount(mi,weights=offer,minlength=12)
    mn=np.bincount(mi,weights=normal,minlength=12)
    eq=np.r_[0.,np.cumsum(offer)]
    dd=np.max(np.maximum.accumulate(eq)-eq)
    eqn=np.r_[0.,np.cumsum(normal)]
    ddn=np.max(np.maximum.accumulate(eqn)-eqn)
    gp=offer[offer>0].sum();gl=-offer[offer<0].sum()
    stats=dict(trades=len(raw),wins=int((offer>0).sum()),losses=int((offer<0).sum()),win_rate=round(100*(offer>0).mean(),2) if len(raw) else 0,net_normal=round(normal.sum(),2),net_offer=round(offer.sum(),2),positive_months=int((mo>0).sum()),normal_positive_months=int((mn>0).sum()),max_dd=round(dd,2),normal_max_dd=round(ddn,2),pf=round(gp/gl,4) if gl else None)
    return stats,dict(zip(sid,offer)),mo,mn

def main():
    rows=[];monthly=[]
    for symbol in ["BTCUSD","ETHUSD"]:
        f=load(symbol);h=bars(f,"1h");m=bars(f,"5min")
        args,allowed=prepare(f,h,m)
        months=f.index.month.to_numpy()
        print("SIGNALS",symbol,len(args[-1]),"EXIT_CONFIGS",len(grid(symbol)),flush=True)
        for n,g in enumerate(grid(symbol)):
            base=None;baseline=None
            for mode in FILTERS:
                raw=run(*args,allowed[mode],*[g[k] for k in ["slunit","sl","tpunit","tp","trailunit","trail","act","mode","closes","be"]])
                st,tr,mo,mn=evaluate(raw,months)
                if mode=="original":base=tr;baseline=st
                removed=[v for k,v in base.items() if k not in tr]
                record=dict(symbol=symbol,config=n,filter=mode,**g,**st,baseline_trades=baseline["trades"],baseline_net_offer=baseline["net_offer"],baseline_net_normal=baseline["net_normal"],delta_offer=round(st["net_offer"]-baseline["net_offer"],2),removed_wins=int(sum(v>0 for v in removed)),removed_losses=int(sum(v<0 for v in removed)),new_trades=len(set(tr)-set(base)))
                rows.append(record)
                for k in range(12):monthly.append(dict(symbol=symbol,config=n,filter=mode,month=k+1,net_offer=round(mo[k],2),net_normal=round(mn[k],2)))
                if n==0:
                    print("BASELINE",json.dumps(record,default=lambda x:x.item() if isinstance(x,np.generic) else str(x)),flush=True)
                    expected={"BTCUSD":(220,-82.13),"ETHUSD":(210,94.42)}[symbol]
                    if mode=="original":assert (st["trades"],st["net_offer"])==expected, ("baseline regression",symbol,st)
            if n%50==0:print("PROGRESS",symbol,n,flush=True)
        pd.DataFrame(rows).to_csv(OUT/"all_configurations.csv",index=False)
        pd.DataFrame(monthly).to_csv(OUT/"monthly.csv",index=False)
    d=pd.DataFrame(rows);d.to_csv(OUT/"all_configurations.csv",index=False)
    pd.DataFrame(monthly).to_csv(OUT/"monthly.csv",index=False)
    for symbol in ["BTCUSD","ETHUSD"]:
        v=d[d.symbol==symbol]
        print("TOTAL",json.dumps(dict(symbol=symbol,configurations=len(v),profitable_offer=int((v.net_offer>0).sum()),profitable_normal=int((v.net_normal>0).sum()),max_months=int(v.positive_months.max()),max_normal_months=int(v.normal_positive_months.max()),unique_parameter_sets=len(v.drop_duplicates(["filter","slunit","sl","tpunit","tp","trailunit","trail","act","mode","closes","be"])))),flush=True)
        for family,w in v.groupby("family"):
            for metric in ["net_offer","net_normal"]:
                best=w.sort_values([metric,"positive_months"],ascending=False).iloc[0]
                print("FAMILY",metric,json.dumps(best.to_dict(),default=str),flush=True)
        for (family,rr),w in v[v.family.str.startswith("rr_")].groupby(["family","rr"]):
            best=w.sort_values(["net_offer","positive_months"],ascending=False).iloc[0]
            print("RR",json.dumps(best.to_dict(),default=str),flush=True)
        for mode,w in v.groupby("filter"):
            best=w.sort_values(["net_offer","positive_months"],ascending=False).iloc[0]
            print("FILTER",json.dumps(best.to_dict(),default=str),flush=True)
        for metric in ["net_offer","net_normal","positive_months"]:
            for rec in v.sort_values([metric,"net_offer" if metric!="net_offer" else "positive_months"],ascending=False).head(5).to_dict("records"):
                print("TOP",metric,json.dumps(rec,default=str),flush=True)
    (OUT/"assumptions.json").write_text(json.dumps(dict(period="UTC 2025",notional=NOTIONAL,fee=FEE,slippage=0,funding=False,liquidation=False,offer="exit fee waived for <30min; hypothetical",fixed_brackets="ST flip protective exit except atr_bracket_only",entry="same reconstructed first touch, consumes cycle even if filter rejects"),indent=2))
if __name__=="__main__":main()
