"""Loss timestamps for the latest asymmetric RSI objective leaders."""
import json
from pathlib import Path
import pandas as pd
from research_first_touch_asymmetric_rsi import prepare,eg,baseline_run,PARAMS,PROTECTIONS,NOTIONAL,FEE
OUT=Path("analysis/asymmetric_rsi_loss_dates")
OUT.mkdir(parents=True,exist_ok=True)
CANDIDATES={
 "ETHUSD":[("frequency",504,"L45_S60","retain_50pct_at_1R",309,525.87),("consistency",504,"L50_S60","lock_0.5R_at_1R",262,1073.95),("profit",344,"L50_S60","lock_0.5R_at_1.5R",159,1578.54)],
 "BTCUSD":[("frequency",420,"L45_S60","none",261,640.82),("consistency_profit",420,"L50_S60","none",258,704.78)]
}
rows=[]
for symbol,cs in CANDIDATES.items():
    prep={y:prepare(symbol,y) for y in [2024,2025,2026]}
    for name,idx,filt,prot,count,net in cs:
        config=eg.grid(symbol)[idx]
        p=next(x[1:] for x in PROTECTIONS if x[0]==prot)
        ledger=[]
        for y,(blocks,months,good,cov,rsis) in prep.items():
            for (args,allowed,_,sidoffset),meta in zip(blocks,cov["blocks"]):
                origin=pd.Timestamp(f'{y}-{meta["months"][0]:02d}-01',tz="UTC")-pd.Timedelta(minutes=meta["warmup_before_start"])
                raw=baseline_run(*args,allowed[filt],*[config[k] for k in PARAMS],*p)
                for sid,ei,xi,side,entry,exit,reason,risk in raw:
                    et=origin+pd.Timedelta(minutes=int(ei));xt=origin+pd.Timedelta(minutes=int(xi))
                    qty=NOTIONAL/entry
                    pnl=(side*(exit-entry)-FEE*(entry+exit))*qty
                    ledger.append(dict(symbol=symbol,candidate=name,filter=filt,year=y,signal_id=int(sid)+sidoffset,entry_ist=et.tz_convert("Asia/Kolkata").strftime("%Y-%m-%d %H:%M"),exit_ist=xt.tz_convert("Asia/Kolkata").strftime("%Y-%m-%d %H:%M"),entry_utc=et.isoformat(),exit_utc=xt.isoformat(),side="LONG" if side==1 else "SHORT",entry=float(entry),exit=float(exit),hold_minutes=int(xi-ei),net=float(pnl),reason={1:"stop",2:"target",3:"supertrend",4:"ema",5:"period_end"}[int(reason)]))
        d=pd.DataFrame(ledger)
        assert len(d)==count and abs(d.net.sum()-net)<.025,(symbol,name,len(d),d.net.sum())
        rows.extend(ledger)
        for y,q in d.groupby("year"):
            z=q[q.net < -1e-8]
            print("SUMMARY",json.dumps(dict(symbol=symbol,candidate=name,year=int(y),trades=len(q),losses=len(z),loss_net=round(z.net.sum(),2))),flush=True)
            for rec in z.to_dict("records"):
                print("LOSS",json.dumps({k:rec[k] for k in ["symbol","candidate","year","entry_ist","exit_ist","side","net","reason"]}),flush=True)
d=pd.DataFrame(rows)
d.to_csv(OUT/"all_trades.csv",index=False)
d[d.net < -1e-8].to_csv(OUT/"loss_trades.csv",index=False)
