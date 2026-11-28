"""Read-only legacy ETH paper replay. No orders or deployments."""
from pathlib import Path
import sys, json, time, math
import pandas as pd
import numpy as np
import requests
from signals import signal, trailing_points, quantize_stop
from indicators import indicators
from portfolio_margin import portfolio_size_contracts, portfolio_synthetic_stop
from preliq import effective_stop
ROOT=Path("data/delta_india/ETHUSD")
OUT=Path("eth_demo_color_output"); OUT.mkdir(exist_ok=True)
COLS=["open","high","low","close","volume"]
START=pd.Timestamp("2025-01-01",tz="Asia/Kolkata").tz_convert("UTC")
WARM=START-pd.Timedelta(days=12)
END=pd.Timestamp("2026-01-01",tz="Asia/Kolkata").tz_convert("UTC")
BASE="https://api.india.delta.exchange"
session=requests.Session()
def get(path,params=None):
    for n in range(4):
        try:
            r=session.get(BASE+path,params=params,timeout=25);r.raise_for_status()
            j=r.json();assert j["success"];return j["result"]
        except Exception:
            if n==3:raise
            time.sleep(2**n)
def read(folder,symbol):
    warmfile=ROOT.parent/"2024_recovery_candidates/ETHUSD/2024-12"/("trade_1m.csv.gz" if symbol=="ETHUSD" else "mark_1m.csv.gz")
    frames=[pd.read_csv(warmfile)]
    for p in sorted(folder.glob("*.csv.gz")):
        if p.name<"2025-01.csv.gz" or p.name>"2025-12.csv.gz":continue
        x=pd.read_csv(p)
        if "time" not in x:raise ValueError(str(x.columns))
        frames.append(x)
    f=pd.concat(frames,ignore_index=True)
    f["time"]=pd.to_numeric(f.time).astype("int64")
    f=f[(f.time>=int(WARM.timestamp())) & (f.time<int(END.timestamp()))]
    last=int(f.time.max())+60
    try:
        for left in range(last,int(END.timestamp()),1800*60):
            right=min(left+1800*60,int(END.timestamp()))
            rows=get("/v2/history/candles",dict(symbol=symbol,resolution="1m",start=left,end=right))
            if rows:frames.append(pd.DataFrame(rows))
        f=pd.concat(frames,ignore_index=True)
    except Exception as e:
        print("EXTENSION_FAILED",symbol,repr(e),flush=True)
        f=pd.concat(frames,ignore_index=True)
    f["time"]=pd.to_numeric(f.time).astype("int64")
    f=f[(f.time>=int(WARM.timestamp())) & (f.time<int(END.timestamp()))]
    f=f.drop_duplicates("time").sort_values("time")
    f.index=pd.to_datetime(f.time,unit="s",utc=True)
    for c in COLS:
        if c in f:f[c]=pd.to_numeric(f[c])
    assert not f[["open","high","low","close"]].isna().any().any()
    return f
trade=read(ROOT/"1m","ETHUSD")
mark=read(ROOT/"institutional/history/mark_1m","MARK:ETHUSD")
idx=trade.index.intersection(mark.index)
actual_end=idx[-1]+pd.Timedelta(minutes=1)
assert idx[0] == WARM and actual_end == END, "Incomplete requested coverage"
assert idx.equals(pd.date_range(idx[0],idx[-1],freq="min",tz="UTC")), "Non-contiguous common history"
trade=trade.loc[idx];mark=mark.loc[idx]
print("COVERAGE",str(idx[0]),str(actual_end),"requested",str(END),flush=True)
try:
    product=get("/v2/products/ETHUSD")
    cv=float(product["contract_value"]);tick=float(product["tick_size"])
    product_source="current Delta product metadata"
except Exception as e:
    print("PRODUCT_LOOKUP_FAILED",repr(e),flush=True)
    cv=.01;tick=.05;product_source="assumed ETH contract 0.01 and tick 0.05"
assert cv>0 and tick>0
q=trade[COLS].resample("15min",label="left",closed="left").agg(dict(open="first",high="max",low="min",close="last",volume="sum"))
q=q[trade.close.resample("15min").count()==15]
# Recompute using the same rolling 1000 closed 15m candles as the bot.
signals={}
for j in range(999,len(q)):
    when=q.index[j]+pd.Timedelta(minutes=16)
    if when<START or when>=actual_end:continue
    frame=q.iloc[j-999:j+1]
    f=indicators(frame);x=f.iloc[-1];prev=f.iloc[-2]
    direction=int(x["dir"]);prior=int(prev["dir"])
    s=None
    if x.atr_ratio>=1.0 and x.volume_ratio>=1.5 and all(math.isfinite(float(x[k])) for k in ("ema","atr14","atr_ratio","volume_ratio")):
        side="buy" if direction==prior==-1 and x.low<=x.ema and x.close>x.ema else "sell" if direction==prior==1 and x.high>=x.ema and x.close<x.ema else None
        if side:s=dict(side=side,signal_close=float(x.close),stop_distance_points=max(.05,round(float(2*x.atr14)/.05)*.05))
    signals[when]=(prior,direction,s)
print("SIGNALS_READY",len(signals),flush=True)
wallet=100.;peak=100.;dd=0.;p=None;trades=[];skips={};monthly={}
fee=.00059
def equity(price):
    return wallet if p is None else wallet+(price-p["entry"])*p["qty"]*p["sign"]
def observe(price):
    global peak,dd
    e=equity(price);peak=max(peak,e);dd=max(dd,1-e/peak)
def close(reason,price,ts):
    global p,wallet
    gross=(price-p["entry"])*p["qty"]*p["sign"]
    mins=(ts-p["time"]).total_seconds()/60
    exitfee=0 if mins<=30 or reason=="liquidation_proxy" else p["qty"]*price*fee
    penalty=p["qty"]*price*fee if reason=="liquidation_proxy" else 0
    before=wallet
    wallet=max(0.,wallet+gross-exitfee-penalty)
    trades.append(dict(entry_time=str(p["time"]),exit_time=str(ts),side=p["side"],entry=p["entry"],exit=price,qty=p["qty"],reason=reason,net=wallet-before-p["entryfee"],wallet=wallet,fee=p["entryfee"]+exitfee+penalty))
    p=None
def openpos(s,price,ts):
    global p,wallet
    if abs(price-s["signal_close"])/s["signal_close"]>.002:skips["price_moved"]=skips.get("price_moved",0)+1;return
    n=portfolio_size_contracts(price,cv,10,100,1.0);qty=n*cv;notional=qty*price;ef=notional*fee
    if n<1 or wallet<notional*.01+ef:skips["balance"]=skips.get("balance",0)+1;return
    side=s["side"];sign=1 if side=="buy" else -1
    stop=quantize_stop(price-sign*s["stop_distance_points"],tick,side)
    liq,pre=portfolio_synthetic_stop(price,qty,side,wallet,tick,.20,1.)
    if pre is not None:
        try:stop=effective_stop(side,stop,pre,price)
        except ValueError:pass
    activation,distance=trailing_points("ETH",price,profile="legacy_15m")
    p=dict(side=side,sign=sign,entry=price,qty=qty,time=ts,entryfee=ef,stop=stop,liq=liq,pre=pre,activation=activation,distance=distance,best=price,trail=False)
    wallet-=ef
def reason():
    return "pre_liquidation_stop" if p["pre"] is not None and (p["stop"]-p["pre"])*p["sign"]<=tick/2 else "underlying_trail" if p["trail"] else "underlying_atr"
def check_open(m,t,ts):
    if p is None:return
    z=p["sign"]
    if p["liq"] is not None and (m-p["liq"])*z<=0:close("liquidation_proxy",t,ts);return
    if (m-p["stop"])*z<=0:close(reason(),t,ts);return
    advance(m)
def advance(m):
    if (m-p["entry"])*p["sign"]>=p["activation"]:p["trail"]=True
    if p["trail"]:
        z=p["sign"]
        if (m-p["best"])*z>0:p["best"]=m
        target=p["best"]-z*p["distance"]
        if (target-p["stop"])*z>0:p["stop"]=target
def leg(a,b,u,v,ts0,ts1):
    if p is None:return
    z=p["sign"]
    if (b-a)*z<0 and (b-p["stop"])*z<=0:
        barrier=p["stop"];cause=reason()
        if p["liq"] is not None and (p["liq"]-barrier)*z>0:barrier=p["liq"];cause="liquidation_proxy"
        frac=max(0.,min(1.,(barrier-a)/(b-a)))
        px=u+(v-u)*frac
        observe(px);close(cause,px,ts0+(ts1-ts0)*frac)
    else:advance(b);observe(v)
oldmonth=None;month_start=100.;prev_equity=100.
for ts, tr, mk in zip(idx,trade[["open","high","low","close"]].to_numpy(),mark[["open","high","low","close"]].to_numpy()):
    if ts<START:continue
    month=ts.tz_convert("Asia/Kolkata").strftime("%Y-%m")
    if month!=oldmonth:
        if oldmonth is not None:monthly[oldmonth]=dict(start=month_start,end=prev_equity,pnl=prev_equity-month_start)
        oldmonth=month;month_start=prev_equity
    observe(tr[0]);check_open(mk[0],tr[0],ts)
    if ts in signals:
        prev,d,s=signals[ts]
        if p is not None:
            if (p["sign"]==1 and prev==-1 and d==1) or (p["sign"]==-1 and prev==1 and d==-1):close("underlying_supertrend_flip",tr[0],ts)
        elif s is not None:openpos(s,tr[0],ts);check_open(mk[0],tr[0],ts)
    lowfirst=tr[3]>tr[0] or (tr[3]==tr[0] and tr[0]-tr[2]<=tr[1]-tr[0])
    order=[0,2,1,3] if lowfirst else [0,1,2,3]
    for k,(a,b) in enumerate(zip(order,order[1:])):
        if p is None:break
        leg(mk[a],mk[b],tr[a],tr[b],ts+pd.Timedelta(seconds=k*20),ts+pd.Timedelta(seconds=(k+1)*20))
    prev_equity=equity(tr[3]);observe(tr[3])
if oldmonth:monthly[oldmonth]=dict(start=month_start,end=prev_equity,pnl=prev_equity-month_start)
t=pd.DataFrame(trades);t.to_csv(OUT/"trades.csv",index=False)
m=pd.DataFrame.from_dict(monthly,orient="index");m.to_csv(OUT/"monthly.csv")
wins=t[t.net>0];loss=t[t.net<0]
result=dict(start=str(START),end_exclusive=str(actual_end),requested_end=str(END),complete=actual_end>=END,starting_cash=100,ending_cash=wallet,ending_equity=prev_equity,net=prev_equity-100,trades=len(t),wins=len(wins),losses=len(loss),win_rate=len(wins)/len(t) if len(t) else None,pf=float(wins.net.sum()/-loss.net.sum()) if len(loss) else None,max_drawdown_pct=dd*100,profitable_months=int((m.pnl>0).sum()),months=len(m),monthly=monthly,fees=float(t.fee.sum()),exit_counts=t.reason.value_counts().to_dict(),skips=skips,open_position=p is not None,product_source=product_source,contract_value=cv,tick_size=tick,assumptions=["next minute open after 10s finalization","trade candle color determines both trade and mark paths","paired-extreme interpolation for fills; no archived spread/depth","paper code excludes funding","single-position synthetic portfolio margin","no forced end liquidation"])
(OUT/"summary.json").write_text(json.dumps(result,indent=2));print("RESULT",json.dumps(result),flush=True)
