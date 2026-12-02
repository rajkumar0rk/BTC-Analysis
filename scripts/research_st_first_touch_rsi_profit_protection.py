"""Profit protection overlay on each distinct previous exit and RSI variant.
Research only. Full taker+GST net-price floor; gap losses remain possible.
No simulated order changes to production. Same 2025 reconstruction.
"""
import json
from pathlib import Path
import numpy as np
import pandas as pd
from numba import njit
from research_st_first_touch_rsi_exit_grid import grid,prepare,evaluate,distance
from research_st_first_touch_rsi_reconstruction import load,bars,FEE,NOTIONAL,FILTERS

OUT=Path("analysis/st_first_touch_rsi_profit_protection_2025")
OUT.mkdir(parents=True,exist_ok=True)
PARAMS=["slunit","sl","tpunit","tp","trailunit","trail","act","mode","closes","be"]
# unit: 0 disabled, 1 initial R, 2 entry-relative fraction.
PROTECTIONS=[
    ("none",0,0.,0.,0.),
    ("fee_BE_0.5R",1,.5,0.,0.),
    ("fee_BE_1R",1,1.,0.,0.),
    ("fee_BE_1.5R",1,1.5,0.,0.),
    ("lock_0.25R_at_0.5R",1,.5,.25,0.),
    ("lock_0.25R_at_1R",1,1.,.25,0.),
    ("lock_0.5R_at_1R",1,1.,.5,0.),
    ("lock_0.5R_at_1.5R",1,1.5,.5,0.),
    ("lock_1R_at_2R",1,2.,1.,0.),
    ("retain_25pct_at_1R",1,1.,0.,.25),
    ("retain_50pct_at_1R",1,1.,0.,.5),
    ("retain_50pct_at_2R",1,2.,0.,.5),
    ("fee_BE_at_0.25pct",2,.0025,0.,0.),
    ("fee_BE_at_0.5pct",2,.005,0.,0.),
    ("lock_0.1pct_at_0.5pct",2,.005,.001,0.),
    ("lock_0.25pct_at_1pct",2,.01,.0025,0.),
]

@njit
def tighten(side,entry,peak,stop,risk,trailunit,trail,act,be,a5,a60,punit,pa,pl,retain):
    if side==1:gain=peak-entry
    else:gain=entry-peak
    if be>0 and gain>=be*risk:
        # Raw entry-price breakeven, not fee-adjusted.
        stop=max(stop,entry) if side==1 else min(stop,entry)
    if trailunit and gain>=act*risk:
        d=trail if trailunit==1 else (trail*entry if trailunit==2 else (trail*a5 if trailunit==3 else trail*a60))
        v=peak-side*d
        stop=max(stop,v) if side==1 else min(stop,v)
    if punit:
        scale=risk if punit==1 else entry
        if gain>=pa*scale:
            # Solve side*(exit-entry)-fee*(entry+exit) = required net price gain.
            # Always reserve full round-trip fees, even if the promotion is active.
            locked=max(pl*scale,retain*gain)
            floor=(side*entry+FEE*entry+locked)/(side-FEE)
            # Never place protection beyond the favorable price already visited.
            if side*(peak-floor)>=0:
                stop=max(stop,floor) if side==1 else min(stop,floor)
    return stop

@njit
def advance(side,entry,peak,stop,target,risk,p,trailunit,trail,act,be,a5,a60,punit,pa,pl,retain):
    # Each segment is monotonic. Test existing barriers before updating the peak.
    if side*(p-stop)<=0:return peak,stop,stop,1
    if side*(p-target)>=0:return peak,stop,target,2
    peak=max(peak,p) if side==1 else min(peak,p)
    stop=tighten(side,entry,peak,stop,risk,trailunit,trail,act,be,a5,a60,punit,pa,pl,retain)
    return peak,stop,0.,0

@njit
def run(O,H,L,C,hour,minute,hd,he,ha,hc,h9,h20,ma,touch_i,touch_seg,touch_side,allowed,slunit,sl,tpunit,tp,trailunit,trail,act,mode,closes,be,punit,pa,pl,retain):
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
                    stop=tighten(side,entry,peak,stop,risk,trailunit,trail,act,be,a5,a60,punit,pa,pl,retain)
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
                    peak,stop,price,why=advance(side,entry,peak,stop,target,risk,touch,trailunit,trail,act,be,a5,a60,punit,pa,pl,retain)
                    if why:
                        out[count]=np.array([sid,ei,i,side,entry,price,why,risk]);count+=1;side=0
                if not side and allowed[cursor]:
                    side=touch_side[cursor];entry=touch;ei=i;sid=cursor;bad=0;peak=entry
                    risk=distance(slunit,sl,entry,a60)
                    stop=entry-side*risk
                    target=entry+side*distance(tpunit,tp,entry,a60)
                    stop=tighten(side,entry,peak,stop,risk,trailunit,trail,act,be,a5,a60,punit,pa,pl,retain)
                cursor+=1
            if side:
                peak,stop,price,why=advance(side,entry,peak,stop,target,risk,b,trailunit,trail,act,be,a5,a60,punit,pa,pl,retain)
                if why:
                    out[count]=np.array([sid,ei,i,side,entry,price,why,risk]);count+=1;side=0
        i+=1
    if side:
        out[count]=np.array([sid,ei,n-1,side,entry,C[-1],5,risk]);count+=1
    return out[:count]



def jsonval(x):
    if isinstance(x,np.generic):return x.item()
    return str(x)

def main():
    all_rows=[]; all_months=[]
    for symbol in ["BTCUSD","ETHUSD"]:
        f=load(symbol);h=bars(f,"1h");m=bars(f,"5min")
        args,allowed=prepare(f,h,m)
        months=f.index.month.to_numpy()
        rawgrid=grid(symbol)
        seen=set(); configs=[]
        for n,g in enumerate(rawgrid):
            key=tuple(g[k] for k in PARAMS)
            if key not in seen:
                seen.add(key);configs.append((n,g))
        print("SCOPE",symbol,len(configs),len(FILTERS),len(PROTECTIONS),flush=True)
        for ix,(n,g) in enumerate(configs):
            exits=[g[k] for k in PARAMS]
            baseline={}
            for name,u,a,l,r in PROTECTIONS:
                no_rsi=None
                for mode in FILTERS:
                    raw=run(*args,allowed[mode],*exits,u,a,l,r)
                    st,tr,mo,mn=evaluate(raw,months)
                    if name=="none":baseline[mode]=(st,tr)
                    prev,prevtr=baseline[mode]
                    if mode=="original":no_rsi=(st,tr)
                    nr,nrtr=no_rsi
                    removed=[v for k,v in prevtr.items() if k not in tr]
                    row=dict(symbol=symbol,config=n,filter=mode,**g,protection=name,punit=u,activation=a,lock=l,retain=r,**st,baseline_trades=prev["trades"],baseline_offer=prev["net_offer"],baseline_normal=prev["net_normal"],baseline_dd=prev["max_dd"],baseline_months=prev["positive_months"],delta_offer=round(st["net_offer"]-prev["net_offer"],2),delta_normal=round(st["net_normal"]-prev["net_normal"],2),delta_dd=round(st["max_dd"]-prev["max_dd"],2),removed_wins=int(sum(v>0 for v in removed)),removed_losses=int(sum(v<0 for v in removed)),new_trades=len(set(tr)-set(prevtr)),no_rsi_offer=nr["net_offer"],no_rsi_normal=nr["net_normal"],no_rsi_trades=nr["trades"])
                    all_rows.append(row)
                    all_months.append(dict(symbol=symbol,config=n,filter=mode,protection=name,**{f"offer_{k+1:02d}":round(mo[k],2) for k in range(12)},**{f"normal_{k+1:02d}":round(mn[k],2) for k in range(12)}))
                    if n==0 and name=="none" and mode=="original":
                        expected={"BTCUSD":(220,-82.13),"ETHUSD":(210,94.42)}[symbol]
                        assert (st["trades"],st["net_offer"])==expected,("baseline regression",symbol,st)
                    if name=="none" and mode=="original" and symbol=="ETHUSD" and g["slunit"]==1 and g["sl"]==100 and g["tp"]==200 and g["mode"]==0 and not g["trailunit"] and not g["be"]:
                        assert (st["trades"],st["net_offer"])==(107,828.74),("candidate regression",st)
            if ix%50==0:print("PROGRESS",symbol,ix,flush=True)
        pd.DataFrame(all_rows).to_csv(OUT/"all_configurations.csv.gz",index=False)
        pd.DataFrame(all_months).to_csv(OUT/"monthly.csv.gz",index=False)
    d=pd.DataFrame(all_rows)
    for symbol in ["BTCUSD","ETHUSD"]:
        v=d[d.symbol==symbol]
        p=v[v.protection!="none"]
        print("TOTAL",json.dumps(dict(symbol=symbol,rows=len(v),protected_rows=len(p),profitable_normal=int((p.net_normal>0).sum()),profitable_offer=int((p.net_offer>0).sum()),max_months=int(p.positive_months.max()),max_normal_months=int(p.normal_positive_months.max())),default=jsonval),flush=True)
        for name,w in v.groupby("protection"):
            best=w.sort_values(["net_normal","normal_positive_months"],ascending=False).iloc[0]
            print("PROTECTION",json.dumps(best.to_dict(),default=jsonval),flush=True)
        for metric in ["net_normal","net_offer","normal_positive_months"]:
            for rec in p.sort_values([metric,"net_normal" if metric!="net_normal" else "normal_positive_months"],ascending=False).head(5).to_dict("records"):
                print("TOP",metric,json.dumps(rec,default=jsonval),flush=True)
        # Same previously selected best candidate, before and after protections.
        q=v[(v.slunit==1)&(v.sl==100)&(v.tpunit==1)&(v.tp==200)&(v["mode"]==0)&(v.trailunit==0)&(v.be==0)&(v["filter"].isin(["original","A"]))] if symbol=="ETHUSD" else v[(v.slunit==2)&(v.sl==.015)&(v.tpunit==2)&(v.tp==.06)&(v["mode"]==0)&(v.trailunit==0)&(v.be==0)&(v["filter"]=="C")]
        for rec in q.to_dict("records"):print("MATCHED",json.dumps(rec,default=jsonval),flush=True)
    (OUT/"assumptions.json").write_text(json.dumps(dict(period="UTC 2025",notional=NOTIONAL,fee_side=FEE,slippage=0,funding=False,liquidation=False,offer="hypothetical exit fee waiver under 30 minutes",protection="full normal fee floor at all times, net lock in initial R or entry percentage; retain fraction of maximum favorable excursion net of fees target; no stop guarantee on gaps",entry="same first touch model; no retest after rejected entry"),indent=2))

if __name__=="__main__":main()
