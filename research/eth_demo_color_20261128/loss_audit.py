"""Descriptive loss audit of existing ledgers, no strategy selection or new trading."""
from pathlib import Path
import os, math, json
import numpy as np
import pandas as pd
from indicators import indicators, rma
from itertools import product as param_product
YEAR=int(os.environ["REPLAY_YEAR"])
# Use exact original data loader but do not re-run entry signal generation.
source=(Path(__file__).parent/"replay.py").read_text().split("# Recompute using")[0]
if YEAR==2026:
    source=source.replace('START=pd.Timestamp("2025-01-01"','START=pd.Timestamp("2026-01-01"').replace('END=pd.Timestamp("2026-01-01"','END=pd.Timestamp("2026-11-28 20:12"').replace('frames=[pd.read_csv(warmfile)]','frames=[]').replace('p.name<"2025-01.csv.gz" or p.name>"2025-12.csv.gz"','p.name<"2025-12.csv.gz" or p.name>"2026-11.csv.gz"')
exec(compile(source,"baseline_loader","exec"))
def bars(freq):
    d=trade[COLS].resample(freq,closed="left",label="right").agg(dict(open="first",high="max",low="min",close="last",volume="sum")).dropna()
    return d
h1=bars("1h"); h4=bars("4h")
for h in (h1,h4):
    h["ema20"]=h.close.ewm(span=20,adjust=False).mean()
    h["ema50"]=h.close.ewm(span=50,adjust=False).mean()
    h["slope"]=h.ema20.diff(3)
    h["ret"]=h.close.pct_change(3)
    h["er"]=(h.close-h.close.shift(10)).abs()/h.close.diff().abs().rolling(10).sum()
    trh=pd.concat([h.high-h.low,(h.high-h.close.shift()).abs(),(h.low-h.close.shift()).abs()],axis=1).max(axis=1)
    up=h.high.diff();dn=-h.low.diff()
    pdi=100*rma(up.where((up>dn)&(up>0),0.),14)/rma(trh,14)
    mdi=100*rma(dn.where((dn>up)&(dn>0),0.),14)/rma(trh,14)
    h["adx"]=rma(100*(pdi-mdi).abs()/(pdi+mdi).replace(0,np.nan),14)
# q labels are original 15m OPEN timestamps; last signal candle closed entry_time-1m.
out=Path("loss_audit");out.mkdir(exist_ok=True)
ledgers={"2025":"input/2025/trades.csv"} if YEAR==2025 else {"2026":"input/2026/trades.csv","November":"input/nov/trades.csv"}
for label,file in ledgers.items():
    d=pd.read_csv(file); rows=[]
    assert len(d)=={"2025":247,"2026":242,"November":34}[label]
    for t in d.itertuples(index=False):
        et=pd.Timestamp(t.entry_time);xt=pd.Timestamp(t.exit_time); z=1 if t.side=="buy" else -1
        sigopen=et-pd.Timedelta(minutes=16)
        j=q.index.get_loc(sigopen)
        assert j>=999
        f=indicators(q.iloc[j-999:j+1]);x=f.iloc[-1]
        # HTF uses only candles closed no later than signal close, not entry-minute information.
        cutoff=et-pd.Timedelta(minutes=1)
        a=h1.loc[:cutoff].iloc[-1];b=h4.loc[:cutoff].iloc[-1]
        rg=max(x.high-x.low,1e-9)
        pre=trade.loc[et-pd.Timedelta(minutes=60):et-pd.Timedelta(minutes=1)]
        # Exclude exit minute to avoid using extremes after exit. Include entry minute only when fully observed before exit.
        held=trade.loc[et:xt.floor("min")-pd.Timedelta(minutes=1)]
        if len(held):
            favorable=(held.high.max()-t.entry) if z==1 else (t.entry-held.low.min())
            adverse=(t.entry-held.low.min()) if z==1 else (held.high.max()-t.entry)
            mfe=100*max(0.,favorable)/t.entry;mae=100*max(0.,adverse)/t.entry
        else:mfe=mae=np.nan
        prev=f.iloc[-2]; last4=f.iloc[-4:]
        # Previous ranges are known before signal; signal close itself is known at entry.
        prior20=f.iloc[-21:-1]
        prior_high=prior20.high.max();prior_low=prior20.low.min()
        loc=(x.close-prior_low)/max(prior_high-prior_low,1e-9)
        row=dict(label=label,entry=str(et),month=et.tz_convert("Asia/Kolkata").strftime("%Y-%m"),side=t.side,net=t.net,fee=t.fee,gross=t.net+t.fee,reason=t.reason,minutes=(xt-et).total_seconds()/60,price=t.entry,atr_pct=100*x.atr14/x.close,atr_ratio=x.atr_ratio,volume_ratio=x.volume_ratio,body_pct=100*abs(x.close-x.open)/rg,body_aligned=int((x.close-x.open)*z>0),ema_reclaim_atr=(x.close-x.ema)*z/x.atr14,ema_slope_aligned=int((x.ema-f.ema.iloc[-4])*z>0),prior_bar_same_side=int((prev.close-prev.ema)*z>0),entry_gap_pct=100*(t.entry-x.close)*z/x.close,st_distance_atr=(x.close-x.st)*z/x.atr14,range_atr=rg/x.atr14,range_location=loc if z==1 else 1-loc,one_hour_ret=100*z*(pre.close.iloc[-1]/pre.open.iloc[0]-1),h1_ema_aligned=int((a.close-a.ema20)*z>0),h4_ema_aligned=int((b.close-b.ema20)*z>0),h1_stack_aligned=int((a.ema20-a.ema50)*z>0),h4_stack_aligned=int((b.ema20-b.ema50)*z>0),h1_slope_aligned=int(a.slope*z>0),h4_slope_aligned=int(b.slope*z>0),h1_adx=float(a.adx),h4_adx=float(b.adx),h1_er=float(a.er),h4_er=float(b.er),weekend=int(et.tz_convert("Asia/Kolkata").weekday()>=5),mfe_pct=mfe,mae_pct=mae,stop_distance_pct=200*x.atr14/t.entry,mark_basis_bps=10000*(mark.loc[et,"open"]-t.entry)*z/t.entry)
        rows.append(row)
    f=pd.DataFrame(rows)
    f.to_csv(out/f"features_{label}.csv",index=False)
    print("AUDIT_ROWS",label,len(f),"losses",int((f.net<0).sum()),flush=True)
