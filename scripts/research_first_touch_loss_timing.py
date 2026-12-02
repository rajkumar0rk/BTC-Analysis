"""Loss holding times and entry/exit time diagnostic; no parameter selection."""
import json
from pathlib import Path
import numpy as np
import pandas as pd
from research_st_first_touch_multiyear import prepare_year,eg,run,PROTECTIONS,PARAMS,NOTIONAL,FEE

OUT=Path("analysis/first_touch_loss_timing")
OUT.mkdir(parents=True,exist_ok=True)
CANDIDATES={
 "BTCUSD":[("2025_best",408,"C","lock_1R_at_2R",123,83.78),("all_years_best",420,"D","none",257,805.93),("all_years_protected",344,"C","lock_0.5R_at_1.5R",92,521.42)],
 "ETHUSD":[("2025_best",340,"A","retain_50pct_at_2R",168,463.23),("2025_months_best",498,"original","lock_1R_at_2R",222,460.59),("all_years_best",344,"original","lock_0.5R_at_1.5R",159,1578.54),("all_years_months_best",334,"F","retain_50pct_at_1R",102,747.78)]
}
def summary(d):
    lost=d[d.net<-1e-8];win=d[d.net>1e-8]
    def stat(q):
        return dict(count=len(q),net=round(float(q.net.sum()),2),median_minutes=round(float(q.hold_minutes.median()),2) if len(q) else None,mean_minutes=round(float(q.hold_minutes.mean()),2) if len(q) else None)
    return dict(trades=len(d),wins=stat(win),losses=stat(lost),flat=len(d)-len(win)-len(lost),net=round(float(d.net.sum()),2))

def emit(label,symbol,name,year,d):
    print(label,json.dumps(dict(symbol=symbol,candidate=name,year=year,**summary(d))),flush=True)

def main():
    ledger=[];stats=[]
    for symbol,candidates in CANDIDATES.items():
        prepared={y:prepare_year(symbol,y) for y in [2024,2025,2026]}
        for name,idx,filt,prot,expected_n,expected_net in candidates:
            config=eg.grid(symbol)[idx]
            p=next(x[1:] for x in PROTECTIONS if x[0]==prot)
            rows=[]
            for year,(blocks,months,good,cov) in prepared.items():
                for (args,allowed,offset,sidoffset),meta in zip(blocks,cov["blocks"]):
                    start=pd.Timestamp(f'{year}-{meta["months"][0]:02d}-01',tz="UTC")-pd.Timedelta(minutes=meta["warmup_before_start"])
                    raw=run(*args,allowed[filt],*[config[k] for k in PARAMS],*p)
                    for sid,ei,xi,side,entry,exit,reason,risk in raw:
                        et=start+pd.Timedelta(minutes=int(ei));xt=start+pd.Timedelta(minutes=int(xi))
                        qty=NOTIONAL/entry
                        net=(side*(exit-entry)-FEE*(entry+exit))*qty
                        rows.append(dict(symbol=symbol,candidate=name,config=idx,filter=filt,protection=prot,year=year,entry_utc=et.isoformat(),exit_utc=xt.isoformat(),entry_ist=et.tz_convert("Asia/Kolkata").isoformat(),exit_ist=xt.tz_convert("Asia/Kolkata").isoformat(),entry_hour_ist=et.tz_convert("Asia/Kolkata").hour,exit_hour_ist=xt.tz_convert("Asia/Kolkata").hour,weekday_ist=et.tz_convert("Asia/Kolkata").day_name(),side="LONG" if side==1 else "SHORT",entry=entry,exit=exit,hold_minutes=int(xi-ei),net=net,reason={1:"stop",2:"target",3:"supertrend",4:"ema",5:"period_end"}[int(reason)]))
            d=pd.DataFrame(rows)
            assert len(d)==expected_n and abs(d.net.sum()-expected_net)<.025,(symbol,name,len(d),d.net.sum())
            ledger.extend(rows)
            for year,q in [(0,d),*list(d.groupby("year"))]:
                emit("SUMMARY",symbol,name,int(year),q)
                for lo,hi,label in [(0,15,"0-14m"),(15,30,"15-29m"),(30,60,"30-59m"),(60,120,"1-2h"),(120,240,"2-4h"),(240,480,"4-8h"),(480,1440,"8-24h"),(1440,4320,"1-3d"),(4320,np.inf,"3d+")]:
                    w=q[(q.hold_minutes>=lo)&(q.hold_minutes<hi)]
                    z=dict(symbol=symbol,candidate=name,year=int(year),dimension="duration",bucket=label,**summary(w));stats.append(z)
                    if year==0:print("DURATION",json.dumps(z),flush=True)
                for hour in range(0,24,4):
                    w=q[(q.entry_hour_ist>=hour)&(q.entry_hour_ist<hour+4)]
                    z=dict(symbol=symbol,candidate=name,year=int(year),dimension="entry_ist",bucket=f"{hour:02d}:00-{hour+4:02d}:00",**summary(w));stats.append(z)
                    if year==0:print("SESSION",json.dumps(z),flush=True)
                for reason,w in q.groupby("reason"):
                    z=dict(symbol=symbol,candidate=name,year=int(year),dimension="exit_reason",bucket=reason,**summary(w));stats.append(z)
                    if year==0:print("REASON",json.dumps(z),flush=True)
    pd.DataFrame(ledger).to_csv(OUT/"trade_ledger.csv",index=False)
    pd.json_normalize(stats).to_csv(OUT/"timing_breakdown.csv",index=False)
if __name__=="__main__":main()
