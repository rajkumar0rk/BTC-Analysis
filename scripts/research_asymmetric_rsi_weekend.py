"""Matched replay: Sunday-only and weekend entry exclusion in IST."""
import json
from pathlib import Path
import numpy as np
import pandas as pd
from research_first_touch_asymmetric_rsi import prepare,eg,baseline_run,PARAMS,PROTECTIONS,NOTIONAL,FEE
OUT=Path("analysis/asymmetric_rsi_weekend")
OUT.mkdir(parents=True,exist_ok=True)
CANDIDATES={
 "ETHUSD":[("frequency",504,"L45_S60","retain_50pct_at_1R",309,525.87),("consistency",504,"L50_S60","lock_0.5R_at_1R",262,1073.95),("profit",344,"L50_S60","lock_0.5R_at_1.5R",159,1578.54),("previous_consistency",334,"F","retain_50pct_at_1R",102,747.78)],
 "BTCUSD":[("frequency",420,"L45_S60","none",261,640.82),("consistency_profit",420,"L50_S60","none",258,704.78)]
}
def stats(d,months):
    n=d.net.to_numpy()
    equity=np.r_[0,np.cumsum(n)]
    monthly=d.groupby("exit_month").net.sum().reindex(months,fill_value=0)
    return dict(trades=len(d),wins=int((n>1e-8).sum()),losses=int((n< -1e-8).sum()),net=round(float(n.sum()),2),positive_months=int((monthly>1e-8).sum()),months=len(months),max_dd=round(float((np.maximum.accumulate(equity)-equity).max()),2))
rows=[];summaries=[]
for symbol,cs in CANDIDATES.items():
    prep={y:prepare(symbol,y) for y in [2024,2025,2026]}
    for name,idx,filt,prot,count,net in cs:
        config=eg.grid(symbol)[idx]
        p=next(x[1:] for x in PROTECTIONS if x[0]==prot)
        books={}
        for policy,blocked in [("all",()),("saturday",(5,)),("sunday",(6,)),("weekend",(5,6))]:
            ledger=[];allmonths=[]
            for y,(blocks,months,good,cov,rsis) in prep.items():
                allmonths.extend(f"{y}-{m:02d}" for m in good)
                for (args,allowed,_,sidoffset),meta in zip(blocks,cov["blocks"]):
                    origin=pd.Timestamp(f'{y}-{meta["months"][0]:02d}-01',tz="UTC")-pd.Timedelta(minutes=meta["warmup_before_start"])
                    times=origin+pd.to_timedelta(args[13],unit="min")
                    excluded=np.isin(times.tz_convert("Asia/Kolkata").dayofweek,blocked)
                    eligible=allowed[filt].copy()
                    eligible &= ~excluded
                    raw=baseline_run(*args,eligible,*[config[k] for k in PARAMS],*p)
                    for sid,ei,xi,side,entry,exit,reason,risk in raw:
                        et=origin+pd.Timedelta(minutes=int(ei));xt=origin+pd.Timedelta(minutes=int(xi))
                        qty=NOTIONAL/entry
                        pnl=(side*(exit-entry)-FEE*(entry+exit))*qty
                        local=et.tz_convert("Asia/Kolkata")
                        assert local.dayofweek not in blocked
                        ledger.append(dict(symbol=symbol,candidate=name,policy=policy,year=y,signal_id=int(sid)+sidoffset,entry_ist=local.isoformat(),exit_ist=xt.tz_convert("Asia/Kolkata").isoformat(),entry_weekday=local.day_name(),exit_month=xt.strftime("%Y-%m"),side="LONG" if side==1 else "SHORT",entry=float(entry),exit=float(exit),net=float(pnl),hold_minutes=int(xi-ei)))
            d=pd.DataFrame(ledger)
            books[policy]=d
            if policy=="all":assert len(d)==count and abs(d.net.sum()-net)<.025,(symbol,name,len(d),d.net.sum())
            for y,q in [(0,d),*list(d.groupby("year"))]:
                mon=allmonths if y==0 else [m for m in allmonths if m.startswith(str(y))]
                z=dict(symbol=symbol,candidate=name,policy=policy,year=int(y),**stats(q,mon))
                summaries.append(z)
                print("RESULT",json.dumps(z),flush=True)
            rows.extend(ledger)
        old=books["all"]
        for policy,days in [("saturday",["Saturday"]),("sunday",["Sunday"]),("weekend",["Saturday","Sunday"])]:
            new=books[policy]
            excluded=old[old.entry_weekday.isin(days)]
            oldids=set(zip(old.year,old.signal_id));newids=set(zip(new.year,new.signal_id))
            print("MATCH",json.dumps(dict(symbol=symbol,candidate=name,policy=policy,blocked_trades=len(excluded),blocked_wins=int((excluded.net>1e-8).sum()),blocked_losses=int((excluded.net< -1e-8).sum()),blocked_net=round(excluded.net.sum(),2),removed=len(oldids-newids),new_trades=len(newids-oldids))),flush=True)
pd.DataFrame(rows).to_csv(OUT/"trade_ledger.csv",index=False)
pd.DataFrame(summaries).to_csv(OUT/"summary.csv",index=False)
