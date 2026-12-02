"""Trade-level replay of the previously reported multi-year candidates.
No strategy changes. Minute-resolution UTC timestamps and normal taker+GST P&L.
"""
import json
from pathlib import Path
import numpy as np
import pandas as pd
from research_st_first_touch_multiyear import prepare_year,eg,run,PROTECTIONS,PARAMS,NOTIONAL,FEE

CANDIDATES=[
 ("ETH_consistency","ETHUSD",334,"F","retain_50pct_at_1R",[(21,254.34),(51,134.34),(30,359.10)]),
 ("BTC_all_years","BTCUSD",420,"D","none",[(101,468.70),(91,94.32),(65,242.91)]),
 ("ETH_highest_profit","ETHUSD",344,"original","lock_0.5R_at_1.5R",[(38,273.15),(91,857.37),(30,448.02)])
]
OUT=Path("analysis/st_first_touch_loss_ledger")
OUT.mkdir(parents=True,exist_ok=True)
reason={1:"stop",2:"take_profit",3:"supertrend_flip",4:"EMA_exit",5:"period_end"}
rows=[]
for symbol in ["ETHUSD","BTCUSD"]:
    prepared={year:prepare_year(symbol,year) for year in [2024,2025,2026]}
    for name,sym,n,mode,protection,expected in CANDIDATES:
        if sym!=symbol:continue
        g=eg.grid(symbol)[n]
        exits=[g[k] for k in PARAMS]
        prot=next(x[1:] for x in PROTECTIONS if x[0]==protection)
        for year,(want_count,want_net) in zip([2024,2025,2026],expected):
            blocks,months,good,coverage=prepared[year]
            yearrows=[]
            for (args,allowed,offset,sidoffset),meta in zip(blocks,coverage["blocks"]):
                raw=run(*args,allowed[mode],*exits,*prot)
                origin=pd.Timestamp(meta["first_scoring_minute"])-pd.Timedelta(minutes=max(6000,meta["warmup_before_start"]))
                for sid,ei,xi,side,entry,price,why,risk in raw:
                    entrytime=origin+pd.Timedelta(minutes=int(ei))
                    exittime=origin+pd.Timedelta(minutes=int(xi))
                    qty=NOTIONAL/entry
                    points=side*(price-entry)
                    fees=FEE*qty*(entry+price)
                    net=qty*points-fees
                    offer=qty*points-FEE*qty*(entry+(price if xi-ei>=30 else 0))
                    yearrows.append(dict(candidate=name,symbol=symbol,year=year,trade_id=int(sid)+sidoffset,entry_utc=entrytime.isoformat(),exit_utc=exittime.isoformat(),entry_ist=entrytime.tz_convert("Asia/Kolkata").isoformat(),exit_ist=exittime.tz_convert("Asia/Kolkata").isoformat(),side="LONG" if side==1 else "SHORT",entry=entry,exit=price,points=points,initial_risk_points=risk,fees=fees,net_normal=net,net_offer=offer,exit_reason=reason[int(why)],hold_minutes=int(xi-ei)))
            net=sum(x["net_normal"] for x in yearrows)
            assert (len(yearrows),round(net,2))==(want_count,want_net),("regression",name,year,len(yearrows),net,want_count,want_net)
            losses=[x for x in yearrows if x["net_normal"]< -1e-8]
            wins=[x for x in yearrows if x["net_normal"]>1e-8]
            print("SUMMARY",json.dumps(dict(candidate=name,year=year,trades=len(yearrows),wins=len(wins),losses=len(losses),breakeven=len(yearrows)-len(wins)-len(losses),loss_sum=round(sum(x["net_normal"] for x in losses),2),win_sum=round(sum(x["net_normal"] for x in wins),2),net=round(net,2))),flush=True)
            for x in losses:
                print("LOSS",json.dumps({k:round(v,6) if isinstance(v,(float,np.floating)) else v for k,v in x.items()}),flush=True)
            rows.extend(yearrows)
d=pd.DataFrame(rows)
d.to_csv(OUT/"all_trades.csv",index=False)
d[d.net_normal < -1e-8].to_csv(OUT/"loss_trades.csv",index=False)
print("VERIFIED",len(d),flush=True)
