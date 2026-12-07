"""Separate immediate EMA20 touch research, native 1m only.
Do not change original engine files, bot config, or deployment.
"""
import argparse,hashlib,inspect,json,math
from pathlib import Path
import numpy as np
import pandas as pd
from research_eth15m_fixed2r_1m import load,indicators,old_replay
from research_eth15m_fixed2r_htf_filters import filter_events,VERSIONS,ts
PIN="451942bc1b067aa90bab099e420da3751b30a354"
# Preserve sizing, liquidation model, original reversal and exit logic.
# Entry prices and post-touch extrema are the only replay changes.
src=inspect.getsource(old_replay)
def patch(old,new):
    global src
    assert src.count(old)==1,old
    src=src.replace(old,new)
patch('+(0 if at_open else 5)','+(0 if at_open else 60)')
patch('ts-t[i-1]>5','ts-t[i-1]>60')
patch('        if p is not None:observe(i,o[i],True)','        entered_touch=False\n        if p is not None:observe(i,o[i],True)')
patch('                price=o[i]','                price=s["fill"]')
patch('                        wallet-=fee','                        entered_touch=not s["at_open"]\n                        wallet-=fee')
# If the favourable extreme preceded the limit crossing, it cannot be
# counted as favourable movement after entry. Adverse extreme always
# follows a crossing from the correct side. Close follows both extrema.
patch('            for px in (*extremes,c[i]):','            post=(adverse,c[i]) if entered_touch and order=="favorable_first" else (*extremes,c[i])\n            for px in post:')
ns=dict(old_replay.__globals__)
exec(compile(src,"native_1m_touch_replay","exec"),ns)
replay=ns["replay"]
def prepare_touch(f):
    b=f.resample("15min").agg(dict(open="first",high="max",low="min",close="last",volume="sum",time="count"))
    valid=b.time.eq(15).to_numpy()
    t=f.time.to_numpy(np.int64);o,h,l,c=(f[k].to_numpy(float) for k in ("open","high","low","close"))
    bt=np.array([int(x.timestamp()) for x in b.index],dtype=np.int64)
    events={};last_bad=-1;eligible=0
    for j in range(len(b)):
        if not valid[j]:last_bad=j;continue
        start=max(last_bad+1,j-999)
        if j-start+1<100:continue
        v=indicators(b.iloc[start:j+1]);x=v.iloc[-1];prior=int(v.dir.iloc[-2]);direction=int(x.dir)
        begin=int(bt[j])+960;end=begin+900
        i0=int(np.searchsorted(t,begin));i1=int(np.searchsorted(t,end))
        # Same original +60s closed-bar availability; reversal event
        # retained at its original timestamp, even if no touch candidate.
        if i0<len(t) and t[i0]==begin:
            events[begin]=(None,prior,direction)
        if not (direction==prior and direction in (-1,1)):continue
        if not all(math.isfinite(float(x[k])) for k in ("ema","atr14","atr_ratio","volume_ratio")):continue
        if x.atr_ratio<1 or x.volume_ratio<1.5:continue
        sign=-direction;side="buy" if sign==1 else "sell"
        # Tick-aligned trigger: long round down, short round up.
        # Crossing the resulting executable level is a limit-fill proxy.
        ema=float(x.ema);level=(math.floor(ema/.05+1e-9) if sign==1 else math.ceil(ema/.05-1e-9))*.05
        for i in range(i0,i1):
            # Never infer a crossing across a data gap. A fresh touch
            # from the correct side of the minute open remains observable.
            prev_ok=i>0 and t[i]-t[i-1]==60 and sign*(c[i-1]-level)>0
            open_side=sign*(o[i]-level)
            touched=(l[i]<=level if sign==1 else h[i]>=level)
            if open_side>0 and touched:
                fill=level;at_open=False
            elif open_side<=0 and prev_ok:
                fill=float(o[i]);at_open=True
            else:continue
            # Original 0.2% market-entry deviation gate referenced to
            # the EMA trigger (there is no reclaim signal close).
            s=dict(signal_close=level,atr14=float(x.atr14),side=side,fill=fill,at_open=at_open)
            k=int(t[i]);events[k]=(s,prior if k==begin else direction,direction);eligible+=1
        if j%5000==0:print("TOUCH_PROGRESS",j,len(b),flush=True)
    print("TOUCH_CANDIDATES",eligible,flush=True)
    return events
def main():
    ap=argparse.ArgumentParser();ap.add_argument("--data",type=Path,required=True);ap.add_argument("--out",type=Path,required=True);a=ap.parse_args();a.out.mkdir(parents=True,exist_ok=True)
    f,cov=load(a.data)
    p=a.data/"analysis/eth15m_fixed2r_resolution_compare/native_1m.csv.gz"
    meta=json.loads((a.data/"analysis/eth15m_fixed2r_native_1m_nov_dec/metadata.json").read_text())
    assert not meta["used_5s_data"] and hashlib.sha256(p.read_bytes()).hexdigest()==meta["native_sha256"]
    n=pd.read_csv(p);n.index=pd.to_datetime(n.time,unit="s",utc=True)
    old=f.loc[f.index.isin(n.index)]
    np.testing.assert_allclose(old[["time","open","high","low","close","volume"]].to_numpy(float),n.loc[old.index,["time","open","high","low","close","volume"]].to_numpy(float),rtol=0,atol=1e-8)
    f=pd.concat([f.loc[~f.index.isin(n.index)],n]).sort_index()
    assert not f.index.duplicated().any()
    evs=filter_events(f,prepare_touch(f))
    periods=[("2024",ts("2024-01-01"),ts("2025-01-01")),("2025",ts("2025-01-01"),ts("2026-01-01")),("2024_2025",ts("2024-01-01"),ts("2026-01-01")),("2026_partial",ts("2026-01-01"),ts("2026-11-18")),("Nov5_Dec6",ts("2026-11-05"),int(n.time.iloc[-1])+60)]
    months=pd.date_range("2024-02-01","2026-11-01",freq="MS",tz="UTC")
    periods.extend(("fresh_"+m.strftime("%Y-%m"),int(m.timestamp()),int((m+pd.offsets.MonthBegin(1)).timestamp())) for m in months)
    summaries=[];trades=[];monthly=[]
    for name,start,end in periods:
        z=f[(f.time>=start)&(f.time<end)]
        if z.empty:continue
        first=int(z.time.iloc[0]);last=int(z.time.iloc[-1])
        for ver,all_events in evs.items():
            ev={t:v for t,v in all_events.items() if first<=t<=last}
            signals=sum(v[0] is not None for v in ev.values())
            for offer in (True,False):
                for path in ("adverse_first","favorable_first"):
                    s,tr=replay(z,ev,3.,offer,path,"R",2.,False)
                    s.update(period=name,version=ver,filter=VERSIONS[ver],rows=len(z),missing_minutes=(end-start)//60-len(z),eligible_touches=signals,net_including_unrealized_proxy=round(s["net"]+s["open_unrealized"],4))
                    summaries.append(s)
                    if tr:
                        d=pd.DataFrame(tr);d["month"]=pd.to_datetime(d.exit_time,unit="s",utc=True).dt.strftime("%Y-%m")
                        for m,g in d.groupby("month"):
                            monthly.append(dict(period=name,version=ver,offer=offer,path=path,month=m,trades=len(g),wins=int((g.net>0).sum()),net=g.net.sum(),fees=g.fees.sum()))
                        trades.extend(dict(x,period=name,version=ver) for x in d.to_dict("records"))
                    if not name.startswith("fresh_"):print("TOUCH_RESULT",json.dumps(s,default=str),flush=True)
        print("TOUCH_PERIOD_DONE",name,flush=True)
    d=pd.DataFrame(summaries);d.to_csv(a.out/"summary.csv",index=False)
    pd.DataFrame(monthly).to_csv(a.out/"monthly.csv",index=False)
    pd.DataFrame(trades).to_csv(a.out/"trades.csv.gz",index=False,compression="gzip")
    complete=d[d.period.str.startswith("fresh_")&d.missing_minutes.eq(0)]
    rows=[]
    for (v,offer,path),g in complete.groupby(["version","offer","path"]):
        r=dict(version=v,offer=bool(offer),path=path,months=len(g),positive_months=int((g.net_including_unrealized_proxy>0).sum()),negative_months=int((g.net_including_unrealized_proxy<0).sum()),zero_months=int((g.net_including_unrealized_proxy==0).sum()),net_sum_independent_wallets=round(g.net_including_unrealized_proxy.sum(),4),trades=int(g.trades.sum()),worst_month=round(g.net_including_unrealized_proxy.min(),4),worst_closed_dd_pct=g.max_closed_dd_pct.max(),liquidations=int(g.liquidations.sum()))
        rows.append(r);print("TOUCH_FRESH_MONTHS",json.dumps(r),flush=True)
    pd.DataFrame(rows).to_csv(a.out/"fresh_month_summary.csv",index=False)
    (a.out/"metadata.json").write_text(json.dumps(dict(data_commit=PIN,native_1m_only=True,original_bot_unchanged=True,entry="EMA20 executable tick touch from correct side; gap through at observed open if contiguous prior close on correct side; no reclaim; reentry on fresh touch when flat",indicator_availability="15m closed candle plus 60s; prior and current ST agree; ATR ratio >=1; volume ratio >=1.5; HTF features same as earlier A-E",entry_deviation="0.2% from EMA trigger",stop_atr=3,tp_R=2,capital=100,margin_budget=10,leverage_ceiling=100,fee_gst=.00059,funding="excluded",slippage=0,limitations="OHLC touch fill proxy; no queue, depth, actual marks or fill guarantee; two intraminute paths; capital depletion; partial 2024 coverage; monthly reset not compounded"),indent=2))
    (a.out/"RESEARCH_REPORT.md").write_text("# Immediate EMA20 touch — research only\n\nNo changes to original strategy or bots. Native 1m touch with fixed last completed EMA, no reclaim. Closed indicator filters retained. No favourable extreme before entry counted in favourable-first path. Same sizing, risk, exits, fees; no actual mark/depth/funding/slippage. Monthly results use separate wallets and unrealized proxy at month end.\n\n"+d[~d.period.str.startswith("fresh_")].to_markdown(index=False)+"\n\n"+pd.DataFrame(rows).to_markdown(index=False)+"\n")
    print("TOUCH_COMPLETE",len(d),flush=True)
if __name__=="__main__":main()
