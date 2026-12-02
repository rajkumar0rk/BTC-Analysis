"""Fixed TP / multiple SL / maximum holding period research, same archived 1m Color runner."""
import argparse,json,itertools
from pathlib import Path
import numpy as np
import pandas as pd
from numba import njit
from research_first_touch_asymmetric_rsi import prepare,eg,baseline_run,MODES,NOTIONAL,FEE
from research_st_first_touch_rsi_profit_protection import tighten,advance
from research_st_first_touch_rsi_exit_grid import distance

@njit
def run(O,H,L,C,hour,minute,hd,he,ha,hc,h9,h20,ma,touch_i,touch_seg,touch_side,allowed,slunit,sl,tpunit,tp,trailunit,trail,act,mode,closes,be,punit,pa,pl,retain,max_hold):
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
            if not why and max_hold>0 and i-ei>=max_hold:why=6;price=O[i]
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



YEARS=[2024,2025,2026]
HOLD=[60,120,180,240,360,480,720,1440,2880,0]
FILTERS=["original","L50_S50","reverse50"]
LABELS={"original":"No RSI","L50_S50":"Long>50 / Short<50","reverse50":"Long<50 / Short>50"}
POLICIES={"all":(),"no_saturday":(5,),"no_sunday":(6,),"weekdays":(5,6)}
def main(symbol):
    out=Path("analysis/first_touch_rsi_direction_compare")/symbol
    out.mkdir(parents=True,exist_ok=True)
    prep={y:prepare(symbol,y) for y in YEARS}
    prepared={}
    for y,(blocks,months,good,cov,rsis) in prep.items():
        bb=[]
        for (args,allowed,offset,sidoffset),meta,hr in zip(blocks,cov["blocks"],rsis):
            signal_rsi=hr[args[4][args[13]]]
            sides=args[15]
            allowed["reverse50"]=np.ascontiguousarray(np.isfinite(signal_rsi)&np.where(sides==1,signal_rsi<50,signal_rsi>50))
            assert not np.any(allowed["reverse50"]&allowed["L50_S50"])
            assert np.array_equal(allowed["reverse50"]|allowed["L50_S50"],np.isfinite(signal_rsi)&(signal_rsi!=50))
            print("SIGNAL_COUNTS",json.dumps(dict(symbol=symbol,year=y,normal=int(allowed["L50_S50"].sum()),reverse=int(allowed["reverse50"].sum()),all=int(allowed["original"].sum()))),flush=True)
            origin=pd.Timestamp(f'{y}-{meta["months"][0]:02d}-01',tz="UTC")-pd.Timedelta(minutes=meta["warmup_before_start"])
            dow=(origin+pd.to_timedelta(args[13],unit="min")).tz_convert("Asia/Kolkata").dayofweek
            masks={(f,policy):np.ascontiguousarray(allowed[f]&~np.isin(dow,days)) for f in FILTERS for policy,days in POLICIES.items()}
            base=(2,.02,2,.06,0,0,0,0,1,0,0,0.,0.,0.)
            assert np.array_equal(baseline_run(*args,allowed["original"],*base),run(*args,allowed["original"],*base,0))
            bb.append((args,masks,offset,sidoffset))
        prepared[y]=(bb,months,good)
    print("REGRESSION_PASS",symbol,flush=True)
    pts=[100,200,300,500,750,1000,1500,2000] if symbol=="BTCUSD" else [5,10,15,20,25,30,50,75,100]
    stops=[(1,v) for v in pts]+[(2,v) for v in [.0025,.005,.0075,.01,.015,.02]]+[(3,v) for v in [.5,1,1.5,2]]
    ratios=[.5,.75,1,1.25,1.5,2,2.5,3,4,5]
    # TP is computed using the same distance unit as SL.
    rows=[]
    for ix,((su,sl),rr,hold,mode) in enumerate(itertools.product(stops,ratios,HOLD,[0,1])):
        tu,tp=su,sl*rr
        assert np.isclose(tp/sl,rr), "RR target distance mismatch"
        exits=(su,sl,tu,tp,0,0,0,mode,1,0,0,0.,0.,0.)
        for filt,policy in itertools.product(FILTERS,POLICIES):
            row=dict(symbol=symbol,rr=rr,slunit=su,sl=sl,tpunit=tu,tp=tp,max_hold_minutes=hold,st_exit=bool(mode),filter=filt,policy=policy)
            for y,(blocks,months,good) in prepared.items():
                led=[]
                for args,masks,offset,sidoffset in blocks:
                    raw=run(*args,masks[(filt,policy)],*exits,hold)
                    if hold:assert np.all(raw[:,2]-raw[:,1]<=hold)
                    raw[:,0]+=sidoffset;raw[:,1:3]+=offset
                    led.append(raw)
                raw=np.concatenate(led,axis=0)
                st,_,mo,mn=eg.evaluate(raw,months)
                pnl=(raw[:,3]*(raw[:,5]-raw[:,4])-FEE*(raw[:,4]+raw[:,5]))*NOTIONAL/raw[:,4]
                st.update(normal_wins=int((pnl>1e-8).sum()),normal_losses=int((pnl<-1e-8).sum()),timeouts=int((raw[:,6]==6).sum()),targets=int((raw[:,6]==2).sum()),stops=int((raw[:,6]==1).sum()),max_hold_observed=int((raw[:,2]-raw[:,1]).max()) if len(raw) else 0,avg_hold_minutes=round(float((raw[:,2]-raw[:,1]).mean()),2) if len(raw) else 0)
                for k,v in st.items():row[f"{k}_{y}"]=v
                row[f"months_{y}"]=len(good)
            row["total_normal"]=round(sum(row[f"net_normal_{y}"] for y in YEARS),2)
            row["total_trades"]=sum(row[f"trades_{y}"] for y in YEARS)
            row["total_positive_months"]=sum(row[f"normal_positive_months_{y}"] for y in YEARS)
            row["total_months"]=sum(row[f"months_{y}"] for y in YEARS)
            row["all_years_profit"]=all(row[f"net_normal_{y}"]>0 for y in YEARS)
            for k in ["normal_wins","normal_losses","timeouts","targets","stops"]:row["total_"+k]=sum(row[f"{k}_{y}"] for y in YEARS)
            rows.append(row)
        if ix%25==0:print("PROGRESS",symbol,ix,flush=True)
    d=pd.DataFrame(rows)
    assert len(d)==len(stops)*len(ratios)*len(HOLD)*2*len(FILTERS)*len(POLICIES)
    d.to_csv(out/"all_configurations.csv.gz",index=False)
    keys=["symbol","rr","slunit","sl","tpunit","tp","max_hold_minutes","st_exit","filter","policy","total_normal","total_trades","total_positive_months","total_months","all_years_profit","total_normal_wins","total_normal_losses","total_timeouts","total_targets","total_stops"]+[f"{k}_{y}" for y in YEARS for k in ["net_normal","trades","normal_positive_months","normal_max_dd"]]
    def emit(label,q):
        for x in q.to_dict("records"):print(label,json.dumps({k:x[k] for k in keys},default=lambda x:x.item() if isinstance(x,np.generic) else str(x)),flush=True)
    print("TOTAL",json.dumps(dict(symbol=symbol,configs=len(d),all_years_profit=int(d.all_years_profit.sum()),coverage=int(d.total_months.iloc[0]),max_months=int(d.total_positive_months.max()))),flush=True)
    for rr,v in d.groupby("rr"):
        for label,q in [("all",v),("4h",v[v.max_hold_minutes==240]),("6h",v[v.max_hold_minutes==360]),("capped",v[v.max_hold_minutes>0])]:
            g=q[q.all_years_profit]
            print("RR_TOTAL",json.dumps(dict(symbol=symbol,rr=float(rr),scope=label,configs=len(q),positive_total=int((q.total_normal>0).sum()),all_years_profit=len(g),max_months=int(q.total_positive_months.max()),max_profit=float(q.total_normal.max()))),flush=True)
            emit("RR_BEST_"+label.upper(),q.sort_values(["total_normal","total_positive_months"],ascending=False).head(1))
            if len(g):emit("RR_CONSISTENCY_"+label.upper(),g.sort_values(["total_positive_months","total_normal"],ascending=False).head(1))
    for filt,v in d.groupby("filter"):
        g=v[v.all_years_profit]
        print("RSI_TOTAL",json.dumps(dict(symbol=symbol,filter=filt,label=LABELS[filt],configs=len(v),positive_total=int((v.total_normal>0).sum()),all_years_profit=len(g),max_months=int(v.total_positive_months.max()),max_profit=float(v.total_normal.max()))),flush=True)
        for hold_group,w in [("4h",v[v.max_hold_minutes==240]),("6h",v[v.max_hold_minutes==360]),("capped",v[v.max_hold_minutes>0]),("all",v)]:
            emit("RSI_BEST_"+hold_group.upper(),w.sort_values(["total_normal","total_positive_months"],ascending=False).head(1))
    for (rr,hold),q in d.groupby(["rr","max_hold_minutes"]):
        good=q[q.all_years_profit]
        print("GROUP",json.dumps(dict(symbol=symbol,rr=float(rr),hold=int(hold),configs=len(q),all_years_profit=len(good),max_months=int(q.total_positive_months.max()),max_profit=float(q.total_normal.max()))),flush=True)
        if len(good):
            emit("GROUP_PROFIT",good.sort_values(["total_normal","total_positive_months"],ascending=False).head(1))
            emit("GROUP_MONTHS",good.sort_values(["total_positive_months","total_normal"],ascending=False).head(1))
        else:emit("GROUP_FALLBACK",q.sort_values(["total_positive_months","total_normal"],ascending=False).head(1))
    for scope,q in [("capped",d[d.max_hold_minutes>0]),("uncapped",d[d.max_hold_minutes==0])]:
        q=q[q.all_years_profit]
        for label,cols in [("PROFIT",["total_normal","total_positive_months"]),("MONTHS",["total_positive_months","total_normal"]),("TRADES",["total_trades","total_normal"])]:
            emit(scope.upper()+"_"+label,q.sort_values(cols,ascending=False).head(3))
    (out/"assumptions.json").write_text(json.dumps(dict(notional=NOTIONAL,fee_side=FEE,slippage=0,funding=False,liquidation=False,holding="entry-minute index + cap, first minute open at deadline; open price barriers take priority; no fixed stop tightening",weekdays="IST entries only",coverage="same complete UTC months",selection="retrospective",target="initial SL distance multiplied by RR, no trailing"),indent=2))
if __name__=="__main__":
    p=argparse.ArgumentParser();p.add_argument("symbol",choices=["BTCUSD","ETHUSD"]);main(p.parse_args().symbol)
