"""Exit-only research on unchanged first-touch signals and seven existing RSI filters.
Fixed base brackets; compare each overlay to its exact unmodified baseline.
No gap filling, no production changes.
"""
import argparse,json,itertools
from pathlib import Path
import numpy as np
import pandas as pd
from numba import njit
import research_st_first_touch_rsi_exit_grid as eg
from research_st_first_touch_rsi_exit_grid import distance
from research_st_first_touch_rsi_profit_protection import run as original_run, tighten, PROTECTIONS, PARAMS
from research_st_first_touch_rsi_reconstruction import FILTERS,FEE,NOTIONAL
from research_st_first_touch_multiyear import prepare_year,default

# kind: 0 no overlay, 1 stepped lock, 2 ATR trail, 3 stagnation timeout,
# 4 absolute timeout, 5 conditional losing/stagnant timeout, 6 combined stage+stagnation.
# ATR trail uses current completed 1H ATR or 5M ATR depending on kind.
OVERLAYS=[("baseline",0,0.,0.)]
OVERLAYS += [(f"stage_{a}R",1,a,0.) for a in [.5,1.,1.5]]
OVERLAYS += [(f"ATR60trail_{a}R_{b}ATR",2,a,b) for a,b in itertools.product([1.,2.],[1.,2.,3.])]
OVERLAYS += [(f"ATR5trail_{a}R_{b}ATR",7,a,b) for a,b in itertools.product([1.,2.],[1.,2.])]
OVERLAYS += [(f"stagnation_{a}h_{b}R",3,a,b) for a,b in itertools.product([4.,8.,12.,24.],[.25,.5])]
OVERLAYS += [(f"maxhold_{a}h",4,a,0.) for a in [24.,48.,72.]]
OVERLAYS += [(f"losing_stagnant_{a}h_{b}R",5,a,b) for a,b in itertools.product([8.,12.,24.],[.25,.5])]
OVERLAYS += [(f"stage_1R_plus_stagnation_{a}h",6,a,.5) for a in [8.,12.,24.]]

@njit
def enhanced_tighten(side,entry,peak,stop,risk,trailunit,trail,act,be,a5,a60,punit,pa,pl,retain,kind,xp,yp):
    stop=tighten(side,entry,peak,stop,risk,trailunit,trail,act,be,a5,a60,punit,pa,pl,retain)
    gain=side*(peak-entry)
    if kind==1 or kind==6:
        a=xp if kind==1 else 1.
        # First step fee break-even, second step +0.5R, third step +1R.
        if gain>=a*risk:
            lock=0.
            if gain>=(a+.5)*risk:lock=.5*risk
            if gain>=(a+1.)*risk:lock=risk
            floor=(side*entry+FEE*entry+lock)/(side-FEE)
            if side*(peak-floor)>=0:
                stop=max(stop,floor) if side==1 else min(stop,floor)
    elif (kind==2 or kind==7) and gain>=xp*risk:
        dist=yp*(a60 if kind==2 else a5)
        floor=peak-side*dist
        stop=max(stop,floor) if side==1 else min(stop,floor)
    return stop

@njit
def advance(side,entry,peak,stop,target,risk,p,trailunit,trail,act,be,a5,a60,punit,pa,pl,retain,kind,xp,yp):
    # Each segment is monotonic. Test existing barriers before updating the peak.
    if side*(p-stop)<=0:return peak,stop,stop,1
    if side*(p-target)>=0:return peak,stop,target,2
    peak=max(peak,p) if side==1 else min(peak,p)
    stop=enhanced_tighten(side,entry,peak,stop,risk,trailunit,trail,act,be,a5,a60,punit,pa,pl,retain,kind,xp,yp)
    return peak,stop,0.,0

@njit
def run(O,H,L,C,hour,minute,hd,he,ha,hc,h9,h20,ma,touch_i,touch_seg,touch_side,allowed,slunit,sl,tpunit,tp,trailunit,trail,act,mode,closes,be,punit,pa,pl,retain,kind,xp,yp):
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
                    stop=enhanced_tighten(side,entry,peak,stop,risk,trailunit,trail,act,be,a5,a60,punit,pa,pl,retain,kind,xp,yp)
                    if side*(O[i]-stop)<=0:why=1;price=O[i]
            if not why:
                if (kind==3 or kind==6) and i-ei>=xp*60 and side*(peak-entry)<yp*risk:
                    why=6;price=O[i]
                elif kind==4 and i-ei>=xp*60:
                    why=7;price=O[i]
                elif kind==5 and i-ei>=xp*60 and side*(O[i]-entry)<=0 and side*(peak-entry)<yp*risk:
                    why=8;price=O[i]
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
                    peak,stop,price,why=advance(side,entry,peak,stop,target,risk,touch,trailunit,trail,act,be,a5,a60,punit,pa,pl,retain,kind,xp,yp)
                    if why:
                        out[count]=np.array([sid,ei,i,side,entry,price,why,risk]);count+=1;side=0
                if not side and allowed[cursor]:
                    side=touch_side[cursor];entry=touch;ei=i;sid=cursor;bad=0;peak=entry
                    risk=distance(slunit,sl,entry,a60)
                    stop=entry-side*risk
                    target=entry+side*distance(tpunit,tp,entry,a60)
                    stop=enhanced_tighten(side,entry,peak,stop,risk,trailunit,trail,act,be,a5,a60,punit,pa,pl,retain,kind,xp,yp)
                cursor+=1
            if side:
                peak,stop,price,why=advance(side,entry,peak,stop,target,risk,b,trailunit,trail,act,be,a5,a60,punit,pa,pl,retain,kind,xp,yp)
                if why:
                    out[count]=np.array([sid,ei,i,side,entry,price,why,risk]);count+=1;side=0
        i+=1
    if side:
        out[count]=np.array([sid,ei,n-1,side,entry,C[-1],5,risk]);count+=1
    return out[:count]





# Selected existing brackets cover both previously profitable and failed candidates;
# all seven entry filters are preserved as distinct experiments, never combined.
def bases(symbol):
    ids=[0,328,340,344,404,406,408,420,498,502] if symbol=="BTCUSD" else [0,332,334,336,340,344,496,498,500,502]
    grid=eg.grid(symbol)
    for n in ids:
        g=grid[n]
        yield n,g,PROTECTIONS[0]
        if n!=0:
            for name in ["lock_1R_at_2R","retain_50pct_at_1R","lock_0.5R_at_1.5R"]:
                yield n,g,next(p for p in PROTECTIONS if p[0]==name)

def replay(prepared,filter,exits,prot,overlay):
    blocks,months,good,_=prepared
    led=[]
    for args,allowed,offset,sidoffset in blocks:
        raw=run(*args,allowed[filter],*exits,*prot,*overlay)
        raw[:,0]+=sidoffset;raw[:,1:3]+=offset
        led.append(raw)
    raw=np.concatenate(led,axis=0)
    st,_,mo,mn=eg.evaluate(raw,months)
    return st,mo,mn,raw

def smoke():
    # Test symmetric fee-aware lock levels and monotonic tightening.
    for side in [1,-1]:
        e=100.;risk=10.;old=e-side*risk
        p=e+side*20.
        s=enhanced_tighten(side,e,p,old,risk,0,0.,0.,0.,1.,1.,0,0.,0.,0.,1,1.,0.)
        assert abs(side*(s-e)-FEE*(e+s)-risk)<1e-8
        assert side*(enhanced_tighten(side,e,p,s,risk,0,0.,0.,0.,1.,1.,0,0.,0.,0.,1,1.,0.)-s)>=0
    print("SMOKE passed",flush=True)

def main(symbol):
    smoke()
    out=Path("analysis/st_first_touch_exit_only")/symbol
    out.mkdir(parents=True,exist_ok=True)
    years=[2024,2025,2026]
    prepared={y:prepare_year(symbol,y) for y in years}
    (out/"coverage.json").write_text(json.dumps({y:prepared[y][3] for y in years},indent=2,default=default))
    rows=[];monthly=[]
    print("SCOPE",symbol,len(list(bases(symbol))),len(FILTERS),len(OVERLAYS),flush=True)
    for n,g,p in bases(symbol):
        exits=tuple(g[k] for k in PARAMS)
        for f in FILTERS:
            baseline={}
            for name,kind,a,b in OVERLAYS:
                row=dict(symbol=symbol,config=n,filter=f,**g,protection=p[0],overlay=name,kind=kind,param_a=a,param_b=b)
                mon=dict(symbol=symbol,config=n,filter=f,protection=p[0],overlay=name)
                for y in years:
                    st,mo,mn,raw=replay(prepared[y],f,exits,p[1:],(kind,a,b))
                    if kind==0:
                        # Verify unchanged overlay against original execution trade by trade.
                        blocks,months,good,_=prepared[y];old=[]
                        for args,allowed,off,so in blocks:
                            r=original_run(*args,allowed[f],*exits,*p[1:])
                            r[:,0]+=so;r[:,1:3]+=off;old.append(r)
                        assert np.array_equal(raw,np.concatenate(old,axis=0)),("baseline mismatch",symbol,n,f,p[0],y)
                        baseline[y]=st
                    for k,v in st.items():row[f"{k}_{y}"]=v
                    row[f"months_{y}"]=len(prepared[y][2])
                    row[f"base_normal_{y}"]=baseline[y]["net_normal"]
                    row[f"base_months_{y}"]=baseline[y]["normal_positive_months"]
                    row[f"time_exits_{y}"]=int((raw[:,6]>=6).sum())
                    for m in prepared[y][2]:
                        mon[f"normal_{y}_{m:02d}"]=round(mn[m-1],2)
                        mon[f"offer_{y}_{m:02d}"]=round(mo[m-1],2)
                row["total_normal"]=round(sum(row[f"net_normal_{y}"] for y in years),2)
                row["total_offer"]=round(sum(row[f"net_offer_{y}"] for y in years),2)
                row["total_months"]=sum(row[f"months_{y}"] for y in years)
                row["positive_months"]=sum(row[f"normal_positive_months_{y}"] for y in years)
                row["base_total"]=round(sum(row[f"base_normal_{y}"] for y in years),2)
                row["base_positive_months"]=sum(row[f"base_months_{y}"] for y in years)
                row["delta"]=round(row["total_normal"]-row["base_total"],2)
                row["delta_months"]=row["positive_months"]-row["base_positive_months"]
                row["all_years_profit"]=all(row[f"net_normal_{y}"]>0 for y in years)
                row["all_years_improved"]=all(row[f"net_normal_{y}"]>row[f"base_normal_{y}"] for y in years)
                rows.append(row);monthly.append(mon)
        print("PROGRESS",symbol,n,p[0],len(rows),flush=True)
    d=pd.DataFrame(rows);d.to_csv(out/"summary.csv.gz",index=False);pd.DataFrame(monthly).to_csv(out/"monthly.csv.gz",index=False)
    p=d[d.kind!=0];base=d[d.kind==0]
    print("TOTAL",json.dumps(dict(symbol=symbol,rows=len(d),baseline=len(base),new=len(p),profitable_all_years=int(p.all_years_profit.sum()),max_months=int(p.positive_months.max()),max_baseline_months=int(base.positive_months.max()),total_months=int(p.total_months.iloc[0]),all_years_improved=int(p.all_years_improved.sum())),default=default),flush=True)
    def emit(label,w,n=5):
        for rec in w.head(n).to_dict("records"):print(label,json.dumps(rec,default=default),flush=True)
    emit("TRAIN",p.sort_values(["normal_positive_months_2025","net_normal_2025"],ascending=False))
    emit("BEST_MONTHS",p.sort_values(["positive_months","total_normal"],ascending=False))
    emit("ALL_YEARS",p[p.all_years_profit].sort_values(["positive_months","total_normal"],ascending=False))
    emit("BEST_PROFIT",p.sort_values("total_normal",ascending=False))
    emit("IMPROVED",p[p.all_years_improved].sort_values(["positive_months","total_normal"],ascending=False))
    for kind,w in p.groupby("kind"):emit("FAMILY",w.sort_values(["positive_months","total_normal"],ascending=False),2)
    (out/"assumptions.json").write_text(json.dumps(dict(entry="unchanged previous first touch and existing filter variants",period="same complete months and warmup as prior",stage="fee BE then +0.5R then +1R; levels advance by 0.5R",trail="only completed ATR; never loosens",time="minute open after conventional exits; stagnation uses favorable excursion already visited including current open",notional=NOTIONAL,fee_side=FEE,slippage=0,funding=False,liquidation=False,selection="focused subset of previous brackets; all historical comparisons exploratory"),indent=2))
if __name__=="__main__":
    parser=argparse.ArgumentParser();parser.add_argument("symbol",choices=["BTCUSD","ETHUSD"]);main(parser.parse_args().symbol)
