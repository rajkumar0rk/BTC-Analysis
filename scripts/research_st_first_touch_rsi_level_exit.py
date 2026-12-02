"""First-touch entry with asymmetric RSI gate and RSI level exit, ST reversal stop.
All signal/exit indicators use completed 1H bars. No fixed TP/SL or trailing.
Research only, same historical coverage and fee assumptions as prior multiyear grid.
"""
import itertools,json
from pathlib import Path
import numpy as np
import pandas as pd
from research_st_first_touch_multiyear import prepare_year,eg,NOTIONAL,FEE
from research_st_first_touch_rsi_reconstruction import wilder

OUT=Path("analysis/st_first_touch_rsi_level_exit")
OUT.mkdir(parents=True,exist_ok=True)
def prepare(blocks,cov,year):
    out=[]
    for (args,allowed,offset,sidoffset),meta in zip(blocks,cov["blocks"]):
        O,H,L,C,hour,minute,hd,he,ha,hc,h9,h20,ma,ti,ts,td=args
        delta=np.r_[np.nan,np.diff(hc)]
        up=wilder(np.maximum(delta,0),14)
        dn=wilder(np.maximum(-delta,0),14)
        hr=np.divide(100*up,up+dn,out=np.full(len(up),50.),where=up+dn>0)
        hr[~np.isfinite(up+dn)]=np.nan
        idx=np.r_[0,np.flatnonzero(np.diff(hour)!=0)+1]
        origin=pd.Timestamp(f'{year}-{meta["months"][0]:02d}-01',tz="UTC")-pd.Timedelta(minutes=meta["warmup_before_start"])
        out.append((args,hr,idx,offset,sidoffset,origin))
    return out
def replay(blocks,long_min,short_max,skip_at_target):
    ledger=[];rows=[]
    for args,hr,idx,offset,sidoffset,origin in blocks:
        O,H,L,C,hour,minute,hd,he,ha,hc,h9,h20,ma,ti,ts,td=args
        available=0
        for sid,(i,side) in enumerate(zip(ti,td)):
            if i<available:continue
            j=hour[i];r=hr[j]
            if not np.isfinite(r):continue
            if long_min is not None and not (r>long_min if side==1 else r<short_max):continue
            if skip_at_target and (r>=70 if side==1 else r<=30):continue
            entry=he[j]
            x=len(O)-1;price=C[-1];why=5;exit_rsi=hr[hour[x]]
            # A trade entered after a completed bar may exit only at a later completed bar.
            for k in idx[np.searchsorted(idx,i,side="right"):]:
                jj=hour[k]
                if hd[jj]==-side:
                    x=k;price=O[k];why=3;exit_rsi=hr[jj];break
                if (hr[jj]>=70 if side==1 else hr[jj]<=30):
                    x=k;price=O[k];why=6;exit_rsi=hr[jj];break
            # Exit at minute open; a fresh opposite first touch in that minute remains eligible.
            available=x if why!=5 else len(O)
            ledger.append([sid+sidoffset,i+offset,x+offset,side,entry,price,why,0.])
            qty=NOTIONAL/entry;gross=side*(price-entry)*qty
            normal=gross-FEE*qty*(entry+price)
            offer=gross-FEE*qty*(entry+(price if x-i>=30 else 0))
            rows.append(dict(entry_utc=(origin+pd.Timedelta(minutes=int(i))).isoformat(),exit_utc=(origin+pd.Timedelta(minutes=int(x))).isoformat(),side="LONG" if side==1 else "SHORT",entry=entry,exit=price,entry_rsi=r,exit_rsi=exit_rsi,reason={3:"opposite_supertrend",5:"period_end",6:"rsi_target"}[why],hold_minutes=int(x-i),net_normal=normal,net_offer=offer))
    return np.asarray(ledger,dtype=float).reshape(-1,8),rows
def js(x):
    if isinstance(x,np.generic):return x.item()
    return str(x)
def main():
    allrows=[];allmonths=[];trades=[];combined=[]
    configs=[(None,None,False)]+[(l,s,b) for l,s,b in itertools.product([50,45,40],[60,55,50],[False,True])]
    for symbol in ["BTCUSD","ETHUSD"]:
        prep={}
        for y in [2024,2025,2026]:
            blocks,months,good,cov=prepare_year(symbol,y)
            prep[y]=(prepare(blocks,cov,y),months,good)
            print("COVERAGE",symbol,y,good,flush=True)
        for l,s,b in configs:
            name="no_entry_filter" if l is None else f"L{l}_S{s}"+("_skip_target" if b else "")
            annual=[]
            for y,(blocks,months,good) in prep.items():
                raw,ledger=replay(blocks,l,s,b)
                st,_,mo,mn=eg.evaluate(raw,months)
                # Normal fees are primary; win/loss counts independently recomputed.
                st["normal_wins"]=sum(x["net_normal"]>1e-8 for x in ledger)
                st["normal_losses"]=sum(x["net_normal"]< -1e-8 for x in ledger)
                st["normal_win_rate"]=round(100*st["normal_wins"]/len(ledger),2) if ledger else 0
                st["rsi_exits"]=sum(x["reason"]=="rsi_target" for x in ledger)
                st["st_exits"]=sum(x["reason"]=="opposite_supertrend" for x in ledger)
                st["st_exit_losses"]=sum(x["reason"]=="opposite_supertrend" and x["net_normal"]<0 for x in ledger)
                st["period_exits"]=sum(x["reason"]=="period_end" for x in ledger)
                st["net_normal_long"]=round(sum(x["net_normal"] for x in ledger if x["side"]=="LONG"),2)
                st["net_normal_short"]=round(sum(x["net_normal"] for x in ledger if x["side"]=="SHORT"),2)
                row=dict(symbol=symbol,config=name,long_min=l,short_max=s,skip_at_target=b,year=y,months=len(good),**st)
                annual.append(row);allrows.append(row)
                for k in good:allmonths.append(dict(symbol=symbol,config=name,year=y,month=k,normal=round(mn[k-1],2),offer=round(mo[k-1],2)))
                trades.extend(dict(symbol=symbol,config=name,year=y,**x) for x in ledger)
            c=dict(symbol=symbol,config=name,long_min=l,short_max=s,skip_at_target=b,total_trades=sum(r["trades"] for r in annual),total_normal=round(sum(r["net_normal"] for r in annual),2),total_offer=round(sum(r["net_offer"] for r in annual),2),positive_months=sum(r["normal_positive_months"] for r in annual),months=sum(r["months"] for r in annual),all_years_profit=all(r["net_normal"]>0 for r in annual),normal_wins=sum(r["normal_wins"] for r in annual),normal_losses=sum(r["normal_losses"] for r in annual),rsi_exits=sum(r["rsi_exits"] for r in annual),st_exits=sum(r["st_exits"] for r in annual),st_exit_losses=sum(r["st_exit_losses"] for r in annual),years=annual)
            combined.append(c)
            print("RESULT",json.dumps(c,default=js),flush=True)
    pd.DataFrame(allrows).to_csv(OUT/"yearly.csv",index=False)
    pd.DataFrame(allmonths).to_csv(OUT/"monthly.csv",index=False)
    pd.DataFrame(trades).to_csv(OUT/"trades.csv",index=False)
    pd.DataFrame([{k:v for k,v in x.items() if k!="years"} for x in combined]).to_csv(OUT/"combined.csv",index=False)
    assert len(combined)==38 and len(allrows)==114
    print("VERIFIED",len(combined),len(allrows),flush=True)
if __name__=="__main__":main()
