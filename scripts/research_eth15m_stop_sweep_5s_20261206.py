"""ETH 15m paper strategy stop sweep on pinned, actual 5s trade OHLC.
No live trading, no orders. Bot risk and signal helpers copied unmodified except
local import removal from Delta-Algo-Demo. 5s trade prices proxy mark and quotes.
"""
import argparse, hashlib, json, math
from pathlib import Path
import numpy as np
import pandas as pd

"""Original research EMA20, ATR and Supertrend implementation, moved unchanged.

Source: BTC-Analysis/scripts/replay_btc_ema_st_screenshot.py,
branch feature/vps-preliquidation-stops-20261120.
No historical archive or side effects required.
"""
import numpy as np
import pandas as pd

def rma(s,n):
 v=s.to_numpy(dtype=float);out=np.full(len(v),np.nan)
 valid=np.flatnonzero(~np.isnan(v));seed=valid[n-1]
 out[seed]=np.mean(v[valid[:n]])
 for i in range(seed+1,len(v)):
  out[i]=(out[i-1]*(n-1)+v[i])/n
 return pd.Series(out,index=s.index)

def indicators(x):
 prev=x.close.shift(1)
 tr=pd.concat([x.high-x.low,(x.high-prev).abs(),(x.low-prev).abs()],axis=1).max(axis=1)
 atr10=rma(tr,10);atr14=rma(tr,14)
 ema=x.close.ewm(alpha=2/21,adjust=False).mean()
 mid=(x.high+x.low)/2
 ub=(mid+3*atr10).to_numpy();lb=(mid-3*atr10).to_numpy()
 close=x.close.to_numpy();final_up=np.full(len(x),np.nan);final_lo=np.full(len(x),np.nan)
 direction=np.full(len(x),0,dtype=np.int8);st=np.full(len(x),np.nan)
 for i in range(len(x)):
  if np.isnan(ub[i]):continue
  if i==0 or np.isnan(final_up[i-1]):
   final_up[i]=ub[i];final_lo[i]=lb[i];direction[i]=1;st[i]=final_up[i];continue
  pu=final_up[i-1];pl=final_lo[i-1]
  final_up[i]=ub[i] if (ub[i]<pu or close[i-1]>pu) else pu
  final_lo[i]=lb[i] if (lb[i]>pl or close[i-1]<pl) else pl
  if direction[i-1]==1:direction[i]= -1 if close[i]>final_up[i] else 1
  else:direction[i]=1 if close[i]<final_lo[i] else -1
  st[i]=final_lo[i] if direction[i]==-1 else final_up[i]
 x=x.copy()
 x['ema']=ema;x['atr14']=atr14;x['st']=st;x['dir']=direction
 x['atr_ratio']=atr14/atr14.shift(1).rolling(20,min_periods=20).mean()
 x['volume_ratio']=x.volume/x.volume.shift(1).rolling(20,min_periods=20).mean()
 return x



"""Causal 15m signal with EXACT research indicator implementation imported.

Source: BTC-Analysis/scripts/replay_btc_ema_st_screenshot.py : indicators()
The live candle is never used; no intrabar entry or lookahead.
"""
import time,math
import pandas as pd

BAR_SECONDS=900
HOURLY_BAR_SECONDS=3600
PROFILE_HOURLY="ema20_st_1h_100_50"
PROFILE_LEGACY="legacy_15m"

def strategy_seconds(profile):
    if profile==PROFILE_HOURLY:return HOURLY_BAR_SECONDS
    if profile==PROFILE_LEGACY:return BAR_SECONDS
    raise ValueError("Unknown futures strategy profile")

def closed_bars(raw,now=None,bar_seconds=BAR_SECONDS):
    if bar_seconds not in (BAR_SECONDS,HOURLY_BAR_SECONDS):
        raise ValueError("Unsupported candle duration")
    now=time.time() if now is None else now
    # Give exchange historical feed 10 seconds to finalize closed candle.
    current_start=int((now-10)//bar_seconds)*bar_seconds
    rows=[]
    for x in raw:
        epoch=int(x["time"])
        if epoch+bar_seconds<=current_start:
            rows.append((epoch,float(x["open"]),float(x["high"]),
                        float(x["low"]),float(x["close"]),float(x["volume"])))
    rows=sorted(set(rows),key=lambda x:x[0])
    if len(rows)<100:
        raise ValueError("Insufficient closed candle history (need >=100)")
    if any(rows[i][0]-rows[i-1][0]!=bar_seconds for i in range(1,len(rows))):
        raise ValueError("Missing or duplicate historical 15m candles")
    if rows[-1][0] != current_start-bar_seconds:
        raise ValueError("Latest completed bar missing or stale")
    df=pd.DataFrame(rows,columns=["time","open","high","low","close","volume"])
    df["dt"]=pd.to_datetime(df.pop("time"),unit="s",utc=True)
    df=df.set_index("dt")
    return df
def signal(frame,asset="BTC",profile=PROFILE_LEGACY):
    f=indicators(frame)
    x=f.iloc[-1]
    prior=f.iloc[-2]
    strategy_seconds(profile)  # reject unknown modes
    necessary=["ema","atr14"]
    if profile==PROFILE_LEGACY:
        necessary.extend(("atr_ratio","volume_ratio"))
    if not all(math.isfinite(float(x[k])) for k in necessary):
        return None
    # New 1h screenshot settings have entry master filter=Off;
    # preserve the legacy ATR/volume gate for the existing 15m profile.
    if profile==PROFILE_LEGACY and (x.atr_ratio<1.0 or x.volume_ratio<1.5):
        return None
    direction=int(x["dir"])
    if direction==int(prior["dir"])==-1 and x.low<=x.ema and x.close>x.ema:
        side="buy"
    elif direction==int(prior["dir"])==1 and x.high>=x.ema and x.close<x.ema:
        side="sell"
    else:return None
    tick=0.5 if asset=="BTC" else 0.05 if asset=="ETH" else None
    if tick is None:raise ValueError("Unknown asset")
    return {"bar_ts":int(frame.index[-1].timestamp()),"side":side,
            "signal_close":float(x.close),"atr14":float(x.atr14),
            "stop_distance_points":max(tick,round(float(2*x.atr14)/tick)*tick),
            "atr_ratio":float(x.atr_ratio),"volume_ratio":float(x.volume_ratio)}
def quantize_stop(price,tick,side):
    # For long stop round up (closer); short stop round down (closer).
    return (math.ceil((price-1e-9)/tick)*tick if side=="buy"
            else math.floor((price+1e-9)/tick)*tick)
def size_contracts(price,contract_value,trade_margin,leverage):
    if min(price,contract_value,trade_margin,leverage)<=0:raise ValueError("Bad size inputs")
    return max(0,math.floor(trade_margin*leverage/(price*contract_value)+1e-10))
def trailing_points(asset,entry,profile=PROFILE_LEGACY):
    """Profiles: legacy 150/50; screenshot 100/50, ETH scaled from $80k BTC ref."""
    strategy_seconds(profile)
    activation=100 if profile==PROFILE_HOURLY else 150
    distance=50
    if asset=="BTC":return float(activation),float(distance)
    if asset=="ETH":
        if entry<=0:raise ValueError("entry must be >0")
        tick=0.05
        if profile==PROFILE_HOURLY:
            # Pine research round_ticks(): ties UP, not Python bankers rounding.
            return (max(tick,math.floor(entry*(activation/80000)/tick+0.5)*tick),
                    max(tick,math.floor(entry*(distance/80000)/tick+0.5)*tick))
        return (max(tick,round(entry*(activation/80000)/tick)*tick),
                max(tick,round(entry*(distance/80000)/tick)*tick))
    raise ValueError("Unknown asset")

def stop_safe(entry,stop,side,leverage,maintenance_fraction,buffer_fraction):
    # Conservative proxy, NOT actual exchange mark-price liquidation formula.
    im=1/leverage
    distance=abs(entry-stop)/entry
    permitted=im-maintenance_fraction-buffer_fraction
    direction_ok=(stop<entry if side=="buy" else stop>entry)
    return direction_ok and permitted>0 and distance<permitted


"""Pre-liquidation protective stop calculations for BTC/ETH futures.

STOP PRICE != EXECUTION GUARANTEE. Uses exchange position liquidation_price
for actual demo/live execution; isolated paper uses an explicitly labeled proxy.
Pre-liquidation stop only protects a position, NEVER filters an entry.
"""
import math
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR

def numeric(value,name):
    try:out=float(value)
    except (TypeError,ValueError):raise ValueError(name+" is missing or non-numeric")
    if not math.isfinite(out) or out<=0:raise ValueError(name+" must be positive and finite")
    return out

def pre_liq_buffer(asset,reference_price,tick,btc_points=1,btc_reference=80000):
    """One BTC price point; for ETH use entry-relative BTC-equivalent amount.

    With ETH 4,000 and BTC reference 80,000 this is $0.05, respecting tick.
    The reference is configurable and is NOT a real-time BTC/ETH ratio.
    """
    p=numeric(reference_price,"reference_price")
    t=numeric(tick,"tick_size")
    pts=numeric(btc_points,"pre_liquidation_btc_points")
    ref=numeric(btc_reference,"btc_reference_price")
    if asset=="BTC":raw=pts
    elif asset=="ETH":raw=pts*p/ref
    else:raise ValueError("Only BTC and ETH are supported")
    # Round UP to instrument tick: do not accidentally set less than requested.
    ticks=max(1,int((Decimal(str(raw))/Decimal(str(t))).to_integral_value(rounding=ROUND_CEILING)))
    return float(Decimal(ticks)*Decimal(str(t)))

def aligned_stop(value,tick,side):
    """LONG stop rounds UP, SHORT stop rounds DOWN, to protect buffer."""
    price=Decimal(str(numeric(value,"stop_price")))
    step=Decimal(str(numeric(tick,"tick_size")))
    rounding=ROUND_CEILING if side=="buy" else ROUND_FLOOR if side=="sell" else None
    if rounding is None:raise ValueError("Invalid position side")
    return float((price/step).to_integral_value(rounding=rounding)*step)

def pre_liq_stop(side,liquidation_price,buffer,tick):
    liq=numeric(liquidation_price,"exchange_liquidation_price")
    b=numeric(buffer,"pre_liquidation_buffer")
    if side=="buy":return aligned_stop(liq+b,tick,"buy")
    if side=="sell":return aligned_stop(liq-b,tick,"sell")
    raise ValueError("Invalid position side")

def effective_stop(side,atr_stop,liq_stop,entry):
    entry=numeric(entry,"entry")
    atr=numeric(atr_stop,"atr_stop")
    near=numeric(liq_stop,"pre_liq_stop")
    if side=="buy":
        stop=max(atr,near)
        if stop>=entry:raise ValueError("Long protective stop at/above entry; close position or refuse entry")
        return stop
    if side=="sell":
        stop=min(atr,near)
        if stop<=entry:raise ValueError("Short protective stop at/below entry; close position or refuse entry")
        return stop
    raise ValueError("Invalid side")

def reported_liquidation(position,side,entry):
    """Use ONLY real authenticated exchange GET /v2/positions liquidation_price."""
    if not isinstance(position,dict):
        raise ValueError("Exchange position expected a JSON object")
    liq=numeric(position.get("liquidation_price"),"exchange_liquidation_price")
    ep=numeric(entry,"position_entry")
    if side=="buy" and not liq<ep:
        raise ValueError("Invalid long liquidation price (not below entry)")
    if side=="sell" and not liq>ep:
        raise ValueError("Invalid short liquidation price (not above entry)")
    if side not in ("buy","sell"):raise ValueError("Unknown side")
    return liq

def estimate_liquidation(entry,side,leverage,maintenance_pct):
    """PAPER and provisional bracket ONLY. NOT exchange liquidation price."""
    entry=numeric(entry,"entry")
    lev=numeric(leverage,"leverage")
    maint=numeric(maintenance_pct,"maintenance_percent")/100
    im=1/lev
    if not(0<maint<im):raise ValueError("Maintenance exceeds initial margin")
    if side=="buy":return entry*(1-im)/(1-maint)
    if side=="sell":return entry*(1+im)/(1+maint)
    raise ValueError("Unknown side")

def stop_crossed(side,mark,stop):
    mark=numeric(mark,"mark_price")
    if side=="buy":return mark<=numeric(stop,"stop")
    if side=="sell":return mark>=numeric(stop,"stop")
    raise ValueError("Invalid side")


"""Conservative *synthetic* single-futures Portfolio Margin sensitivity model.

There is no exchange-verified per-position liquidation price in portfolio mode.
The estimates below are research/account-exclusivity proxies, not a guarantee
of execution. Live portfolio equity/risk can change due to other positions,
fees, funding and exchange risk-parameter changes.
"""
import math

def portfolio_liquidation_proxy(entry,qty,side,account_equity,shock_pct=1.0,
                                maint_ratio=0.75):
    """Account-wide PM crossing on a single futures position, never official.

    Uses <=$10 margin budget as SIZING only; all account equity remains at risk.
    Conservative entry fee+GST deducted from equity. A long may have no positive
    modeled liquidation threshold when collateral covers a 100% price loss.
    """
    vals=(entry,qty,account_equity,shock_pct,maint_ratio)
    if not all(math.isfinite(float(v)) for v in vals):
        raise ValueError("Nonfinite portfolio margin input")
    if entry<=0 or qty<=0 or account_equity<=0 or not (0<shock_pct<=10):
        raise ValueError("Invalid portfolio margin input")
    rate=max(.005,shock_pct/100)*maint_ratio
    after_fee=account_equity-qty*entry*.0005*1.18
    if after_fee<=0:raise ValueError("Insufficient account equity after estimated entry fee")
    if side=="buy":
        boundary=(qty*entry-after_fee)/(qty*(1-rate))
        return None if boundary<=0 else boundary
    if side=="sell":
        return (qty*entry+after_fee)/(qty*(1+rate))
    raise ValueError("Invalid position side")

def portfolio_synthetic_stop(entry,qty,side,equity,tick,buffer,shock_pct=1.0):
    """Return synthetic account threshold and buffer-adjusted stop.

    The stop is a *sensitivity estimate*, not an account liquidation safeguard.
    """
    liq=portfolio_liquidation_proxy(entry,qty,side,equity,shock_pct)
    if liq is None:
        return None,None
    stop=pre_liq_stop(side,liq,buffer,tick)
    if (side=="buy" and stop>=entry) or (side=="sell" and stop<=entry):
        return liq,None
    return liq,stop

def portfolio_size_contracts(price,contract_value,budget,leverage,shock_pct):
    """Contract sizing ceiling: min notional target, assumed PM risk margin."""

    if not(0<shock_pct<=10):raise ValueError("Invalid PM shock assumption")
    notional_limit=budget/max(shock_pct/100,.005)
    by_target=size_contracts(price,contract_value,budget,leverage)
    by_pm=int(math.floor(notional_limit/(price*contract_value)+1e-10))
    return max(0,min(by_target,by_pm))


FEE=.0005*1.18
TICK=.05
LOT=.01
MULTS=(.25,.5,.75,1.,1.5,2.,2.5,3.)
DATA_COMMIT="b0d8b5a19f7fd561be84ab671e39491af224fa40"
def load(root):
    m=json.loads((root/"manifest.json").read_text())
    assert m["symbol"]=="ETHUSD" and m["resolution"]=="5s"
    files=[]
    for name,z in sorted(m["files"].items()):
        p=root/name
        assert hashlib.sha256(p.read_bytes()).hexdigest()==z["sha256"],name
        f=pd.read_csv(p)
        assert len(f)==z["rows"],name
        files.append(f)
    f=pd.concat(files,ignore_index=True)
    assert len(f)==m["records"]==544339
    t=f.time.to_numpy(np.int64)
    assert np.all(t%5==0) and np.all(np.diff(t)>0)
    assert (t[-1]-t[0])//5+1-len(t)==3
    assert np.isfinite(f[["open","high","low","close","volume"]]).all().all()
    assert ((f.low>0)&(f.low<=f[["open","close"]].min(axis=1))&(f.high>=f[["open","close"]].max(axis=1))&(f.volume>=0)).all()
    f.index=pd.to_datetime(t,unit="s",utc=True)
    print("DATA_VERIFIED",json.dumps(dict(rows=len(f),gaps=3,start=str(f.index[0]),last=str(f.index[-1]),files=len(files))),flush=True)
    return f

def prepare(f):
    # UTC left-labeled candle starts; no partial or gap-containing bars.
    bars=f.resample("15min").agg({"open":"first","high":"max","low":"min","close":"last","volume":"sum","time":"count"})
    valid=bars.time.eq(180)
    n=len(bars)
    signals={}
    previous=-1
    for j in range(n):
        if not valid.iloc[j]:
            previous=j
            continue
        # Bot demands consecutive 15m bars. 100 is its minimum; 1000 is its
        # normal history request. Reset feature warmup following any gap.
        start=max(previous+1,j-999)
        if j-start+1<100:continue
        frame=bars.iloc[start:j+1]
        s=signal(frame,asset="ETH",profile="legacy_15m")
        trend=indicators(frame)
        ts=int(frame.index[-1].timestamp())+900+10
        signals[ts]=(s,int(trend.dir.iloc[-2]),int(trend.dir.iloc[-1]))
    print("SIGNALS_VERIFIED",json.dumps(dict(closed_bar_events=len(signals),eligible_signals=sum(v[0] is not None for v in signals.values()),invalid_bars=int((~valid).sum()),warmup_minimum_bars=100)),flush=True)
    return signals

def replay(f,events,mult,offer,order):
    # Sizing matches the repository's paper portfolio mode defaults:
    # $100 independent wallet; $10 risk-margin budget, 100x notional ceiling,
    # 1% synthetic portfolio shock, $0.20 ETH pre-liquidation buffer.
    wallet=100.;p=None;trades=[];peak=100.;dd=0.;skips=0;gaps_open=0
    t=f.time.to_numpy(np.int64)
    o,h,l,c=(f[k].to_numpy(float) for k in ("open","high","low","close"))
    def close(i,px,reason,at_open=False):
        nonlocal wallet,p,peak,dd
        # Hold duration uncertain by up to 5s, use bucket end for exit waiver.
        exit_t=int(t[i])+(0 if at_open else 5)
        held=exit_t-p["time"]
        is_liq=reason=="liquidation_proxy"
        waived=offer and not is_liq and held<=1800
        fee=0. if waived or is_liq else p["qty"]*px*FEE
        penalty=p["qty"]*px*FEE if is_liq else 0.
        gross=(px-p["entry"])*p["side"]*p["qty"]
        realized=max(-wallet,gross-penalty) if is_liq else gross-fee
        new=max(0.,wallet+realized)
        net=new-wallet-p["entry_fee"]
        wallet=new
        peak=max(peak,wallet);dd=max(dd,1-wallet/peak)
        trades.append(dict(mult=mult,offer=offer,path=order,entry_time=p["time"],exit_time=exit_t,side=p["side"],entry=p["entry"],exit=px,qty=p["qty"],initial_stop=p["initial"],net=net,gross=gross,fees=p["entry_fee"]+fee+penalty,held_s=held,reason=reason,waived=waived,uncertain_gap=p["gap"],wallet=wallet))
        p=None
    def observe(i,px,at_open=False):
        if p is None:return
        sign=p["side"]
        liq=p["liq"]
        if liq is not None and sign*(px-liq)<=0:
            close(i,px,"liquidation_proxy",at_open);return
        if sign*(px-p["entry"])>=p["activation"]:p["trail"]=True
        if p["trail"]:
            if sign*(px-p["best"])>0:p["best"]=px
            candidate=p["best"]-sign*p["distance"]
            if sign*(candidate-p["stop"])>0:p["stop"]=candidate
        if sign*(px-p["stop"])<=0:
            # Open can gap through a stop; price at an intrabar barrier
            # is a proxy, not an observed order-book fill.
            fill=px if at_open else p["stop"]
            reason="preliq" if p["pre"] is not None and abs(p["stop"]-p["pre"])<=TICK/2 else ("trail" if p["trail"] else "atr")
            close(i,fill,reason,at_open)
    for i in range(len(t)):
        ts=int(t[i])
        if i and ts-t[i-1]>5 and p is not None:
            p["gap"]=True;gaps_open+=1
        if p is not None:observe(i,o[i],True)
        if ts in events:
            s,prior,direction=events[ts]
            if p is not None:
                if (p["side"]==1 and prior==-1 and direction==1) or (p["side"]==-1 and prior==1 and direction==-1):
                    close(i,o[i],"supertrend",True)
            elif s is not None:
                price=o[i]
                if abs(price-s["signal_close"])/s["signal_close"]>.002:
                    skips+=1
                else:
                    contracts=portfolio_size_contracts(price,LOT,10.,100,1.)
                    qty=contracts*LOT;fee=qty*price*FEE
                    if contracts<1 or wallet<qty*price*.01+fee:
                        skips+=1
                    else:
                        side=s["side"];sign=1 if side=="buy" else -1
                        dist=max(TICK,round(mult*s["atr14"]/TICK)*TICK)
                        stop=quantize_stop(price-sign*dist,TICK,side)
                        liq,pre=portfolio_synthetic_stop(price,qty,side,wallet,TICK,.20,1.)
                        if pre is not None:
                            try:stop=effective_stop(side,stop,pre,price)
                            except ValueError:pass
                        activation,distance=trailing_points("ETH",price,profile="legacy_15m")
                        wallet-=fee
                        p=dict(side=sign,entry=price,time=ts,qty=qty,entry_fee=fee,liq=liq,pre=pre,stop=stop,initial=stop,best=price,activation=activation,distance=distance,trail=False,gap=False)
        if p is not None:
            adverse=l[i] if p["side"]==1 else h[i]
            favorable=h[i] if p["side"]==1 else l[i]
            extremes=(adverse,favorable) if order=="adverse_first" else (favorable,adverse)
            for px in (*extremes,c[i]):
                observe(i,px)
                if p is None:break
    nets=np.array([x["net"] for x in trades])
    wins=int((nets>0).sum());losses=int((nets<0).sum())
    grosswins=float(nets[nets>0].sum());grossloss=-float(nets[nets<0].sum())
    summary=dict(atr=mult,offer=offer,path=order,trades=len(trades),wins=wins,losses=losses,win_rate=round(wins/len(trades)*100,2) if trades else None,net=round(float(nets.sum()),4),fees=round(sum(x["fees"] for x in trades),4),pf=round(grosswins/grossloss,3) if grossloss else None,max_closed_dd_pct=round(dd*100,3),liquidations=sum(x["reason"]=="liquidation_proxy" for x in trades),waived=sum(x["waived"] for x in trades),gap_exposed=gaps_open,open_at_end=bool(p),open_unrealized=round(p["side"]*(c[-1]-p["entry"])*p["qty"]-p["entry_fee"],4) if p else 0.,skips=skips)
    return summary,trades

def main():
    ap=argparse.ArgumentParser();ap.add_argument("--data",type=Path,required=True);ap.add_argument("--out",type=Path,required=True)
    a=ap.parse_args();a.out.mkdir(parents=True,exist_ok=True)
    f=load(a.data);events=prepare(f)
    summaries=[];trades=[]
    for order in ("adverse_first","favorable_first"):
        for offer in (True,False):
            for mult in MULTS:
                s,z=replay(f,events,mult,offer,order);summaries.append(s);trades.extend(z)
                print("STOP_RESULT",json.dumps(s),flush=True)
    pd.DataFrame(summaries).to_csv(a.out/"summary.csv",index=False)
    pd.DataFrame(trades).to_csv(a.out/"trades.csv.gz",index=False,compression="gzip")
    (a.out/"metadata.json").write_text(json.dumps(dict(data_commit=DATA_COMMIT,rows=len(f),missing_5s=3,capital=100,margin_budget=10,leverage_ceiling=100,margin_mode="synthetic portfolio",fee_each_side=FEE,offer_waiver_seconds=1800,fee_offer_assumed_not_verified=True,slippage=0,funding="not modeled; actual settlements absent",mark="trade OHLC proxy; no mark or bid/ask",path="two OHLC ordering sensitivities",entry="first 5s open at bar close+10s; no delayed catch-up",warmup="100 consecutive complete bars, max 1000; gap-containing bars discarded",volume="aggregated 5s volume, not independently reconciled to native 15m",open_at_end="unrealized reported separately"),indent=2))
if __name__=="__main__":main()
