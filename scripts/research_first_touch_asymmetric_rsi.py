"""Nine asymmetric RSI entry pairs x RSI 70/30 exit off/on.
Frozen previous price/ATR exits, protection and native complete-month coverage.
Only completed hourly RSI; threshold exit at next minute open, first touch consumes cycle.
"""
import argparse, json, itertools
from pathlib import Path
import numpy as np
import pandas as pd
from numba import njit
from research_st_first_touch_multiyear import prepare_year, eg, default
from research_st_first_touch_rsi_profit_protection import PROTECTIONS,PARAMS,tighten,advance,run as baseline_run
from research_st_first_touch_rsi_exit_grid import distance
from research_st_first_touch_rsi_reconstruction import NOTIONAL,FEE

PAIRS=[(l,s) for l,s in itertools.product([50,45,40],[60,55,50])]
MODES=[f"L{l}_S{s}" for l,s in PAIRS]

@njit
def run(O,H,L,C,hour,minute,hd,he,ha,hc,h9,h20,ma,touch_i,touch_seg,touch_side,allowed,slunit,sl,tpunit,tp,trailunit,trail,act,mode,closes,be,punit,pa,pl,retain,rsi_hour,rsi_exit):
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
                if rsi_exit and ((side==1 and rsi_hour[j]>=70.) or (side==-1 and rsi_hour[j]<=30.)):why=6;price=O[i]
                elif mode!=0 and flip:why=3;price=O[i]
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





def prepare(symbol,year):
    captured=[]
    original=eg.prepare
    def wrapper(f,h,m):
        args,allowed=original(f,h,m)
        hr=np.ascontiguousarray(h.rsi.to_numpy(dtype=np.float64))
        signal_rsi=hr[args[4][args[13]]]
        sides=args[15]
        for (l,s),name in zip(PAIRS,MODES):
            allowed[name]=np.isfinite(signal_rsi)&np.where(sides==1,signal_rsi>l,signal_rsi<s)
        assert np.array_equal(allowed["L50_S50"],allowed["A"]), "50/50 entry regression"
        captured.append(hr)
        return args,allowed
    eg.prepare=wrapper
    try:
        b,months,good,cov=prepare_year(symbol,year)
    finally:
        eg.prepare=original
    assert len(b)==len(captured)
    return b,months,good,cov,captured

def replay(prep,mode,exits,protection,enabled):
    blocks,months,good,cov,rsis=prep
    led=[]
    for (args,allowed,offset,sidoffset),hr in zip(blocks,rsis):
        raw=run(*args,allowed[mode],*exits,*protection,hr,enabled)
        raw[:,0]+=sidoffset;raw[:,1:3]+=offset
        led.append(raw)
    raw=np.concatenate(led,axis=0)
    st,_,mo,mn=eg.evaluate(raw,months)
    return st,mo,mn,int((raw[:,6]==6).sum())

def smoke(prepared,symbol):
    g=eg.grid(symbol)[0];exits=[g[k] for k in PARAMS];p=PROTECTIONS[0][1:]
    for y,prep in prepared.items():
        for (args,allowed,_,_),hr in zip(prep[0],prep[-1]):
            for mode in ["original","A"]:
                ref=baseline_run(*args,allowed[mode],*exits,*p)
                new=run(*args,allowed[mode],*exits,*p,hr,False)
                assert np.array_equal(ref,new),("disabled exit regression",symbol,y,mode)
            # Every RSI exit occurs only at a newly completed 1H bar's next open.
            r=run(*args,allowed["L50_S50"],*exits,*p,hr,True)
            for row in r[r[:,6]==6]:
                i=int(row[2]);j=args[4][i]
                assert i>row[1] and args[4][i-1]!=j
                assert (row[3]==1 and hr[j]>=70) or (row[3]==-1 and hr[j]<=30)
                assert row[5]==args[0][i]
    print("REGRESSION_PASS",symbol,flush=True)

def main(symbol):
    out=Path("analysis/first_touch_asymmetric_rsi")/symbol
    out.mkdir(parents=True,exist_ok=True)
    years=[2024,2025,2026]
    prepared={y:prepare(symbol,y) for y in years}
    smoke(prepared,symbol)
    cov={y:prepared[y][3] for y in years}
    (out/"coverage.json").write_text(json.dumps(cov,indent=2,default=default))
    configs=[];seen=set()
    for n,g in enumerate(eg.grid(symbol)):
        key=tuple(g[k] for k in PARAMS)
        if key not in seen:seen.add(key);configs.append((n,g))
    assert len(configs)==442
    rows=[];monthly=[]
    for ix,(n,g) in enumerate(configs):
        exits=[g[k] for k in PARAMS]
        for pname,u,a,l,r in PROTECTIONS:
            for (long,short),mode in zip(PAIRS,MODES):
                base=None
                for enabled in [False,True]:
                    row=dict(symbol=symbol,config=n,entry=mode,long_rsi=long,short_rsi=short,**g,protection=pname,punit=u,activation=a,lock=l,retain=r,rsi_exit=enabled)
                    mon=dict(symbol=symbol,config=n,entry=mode,protection=pname,rsi_exit=enabled)
                    for y in years:
                        st,mo,mn,rx=replay(prepared[y],mode,exits,(u,a,l,r),enabled)
                        for k,v in st.items():row[f"{k}_{y}"]=v
                        good=prepared[y][2]
                        row[f"months_{y}"]=len(good)
                        row[f"rsi_exits_{y}"]=rx
                        for k in good:
                            mon[f"normal_{y}_{k:02d}"]=round(mn[k-1],2)
                            mon[f"offer_{y}_{k:02d}"]=round(mo[k-1],2)
                    row["total_normal"]=round(sum(row[f"net_normal_{y}"] for y in years),2)
                    row["total_offer"]=round(sum(row[f"net_offer_{y}"] for y in years),2)
                    row["total_positive_months"]=sum(row[f"normal_positive_months_{y}"] for y in years)
                    row["total_offer_months"]=sum(row[f"positive_months_{y}"] for y in years)
                    row["total_months"]=sum(row[f"months_{y}"] for y in years)
                    row["total_trades"]=sum(row[f"trades_{y}"] for y in years)
                    row["total_rsi_exits"]=sum(row[f"rsi_exits_{y}"] for y in years)
                    row["all_years_profit"]=all(row[f"net_normal_{y}"]>0 for y in years)
                    if not enabled:base=row.copy()
                    row["delta_normal_vs_no_rsi_exit"]=round(row["total_normal"]-base["total_normal"],2)
                    row["delta_months_vs_no_rsi_exit"]=row["total_positive_months"]-base["total_positive_months"]
                    row["delta_trades_vs_no_rsi_exit"]=row["total_trades"]-base["total_trades"]
                    rows.append(row);monthly.append(mon)
        if ix%25==0:print("PROGRESS",symbol,ix,len(configs),flush=True)
    d=pd.DataFrame(rows);assert len(d)==442*16*9*2
    d.to_csv(out/"all_configurations.csv.gz",index=False)
    pd.DataFrame(monthly).to_csv(out/"monthly.csv.gz",index=False)
    for enabled,v in d.groupby("rsi_exit"):
        good=v[v.all_years_profit]
        print("TOTAL",json.dumps(dict(symbol=symbol,rsi_exit=bool(enabled),tests=len(v),profitable_all_years=len(good),max_months=int(v.total_positive_months.max()),max_months_profitable_all_years=int(good.total_positive_months.max()) if len(good) else 0,max_profit=float(v.total_normal.max()),max_profit_profitable_all_years=float(good.total_normal.max()) if len(good) else None,total_months=int(v.total_months.iloc[0])),default=default),flush=True)
        for scope,q in [("all",v),("all_years_profit",good)]:
            for objective,sort in [("trades",["total_trades","total_normal"]),("months",["total_positive_months","total_normal"]),("profit",["total_normal","total_positive_months"])]:
                for x in q.sort_values(sort,ascending=False).head(3).to_dict("records"):
                    print("RANK",json.dumps(dict(scope=scope,objective=objective,**x),default=default),flush=True)
        for pair,q in v.groupby("entry"):
            good=q[q.all_years_profit]
            print("PAIR",json.dumps(dict(symbol=symbol,rsi_exit=bool(enabled),entry=pair,profitable_all_years=len(good),max_months=int(q.total_positive_months.max()),max_profit=float(q.total_normal.max())),default=default),flush=True)
    (out/"assumptions.json").write_text(json.dumps(dict(entry="completed 1H RSI14, strict > long and < short; one touch per ST cycle",exit="long RSI>=70, short RSI<=30, at next minute open after completed 1H candle; level condition not crossing, checked only for existing positions; no immediate entry-hour exit; price barriers remain active",notional=NOTIONAL,fee_side=FEE,slippage=0,funding=False,liquidation=False,coverage="same complete UTC months as previous multiyear test",rankings="retrospective, no untouched OOS"),indent=2))
if __name__=="__main__":
    p=argparse.ArgumentParser();p.add_argument("symbol",choices=["BTCUSD","ETHUSD"]);main(p.parse_args().symbol)
