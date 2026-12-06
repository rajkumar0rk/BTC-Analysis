"""3 ATR / 2R activation profit-protection study on pinned ETHUSD 5s candles.
All entries, fee logic, sizing and original Supertrend exit are retained.
"""
from research_eth15m_stop_sweep_5s_20261206 import (
    load,prepare,portfolio_size_contracts,portfolio_synthetic_stop,
    quantize_stop,effective_stop,trailing_points,FEE,TICK,LOT,DATA_COMMIT
)
from research_eth15m_sltp_5s_20261206 import replay as original_replay
import argparse,json
from pathlib import Path
import numpy as np
import pandas as pd

def replay(f,events,offer,order,lock_r,trail_r,hard_tp=False):
    mult=3.;tp_mode="R";tp_value=2.;use_trail=False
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
        trades.append(dict(lock_r=lock_r,trail_r=trail_r,hard_tp=hard_tp,activated=p['protected'],activation_time=p['activation_time'],max_favorable_r=(p['best']-p['entry'])*p['side']/p['risk'],mult=mult,tp_mode=tp_mode,tp_value=tp_value,trailing=use_trail,offer=offer,path=order,target=p['target'],entry_time=p["time"],exit_time=exit_t,side=p["side"],entry=p["entry"],exit=px,qty=p["qty"],initial_stop=p["initial"],net=net,gross=gross,fees=p["entry_fee"]+fee+penalty,held_s=held,reason=reason,waived=waived,uncertain_gap=p["gap"],wallet=wallet))
        p=None
    def observe(i,px,at_open=False):
        if p is None:return
        sign=p["side"]
        liq=p["liq"]
        if liq is not None and sign*(px-liq)<=0:
            close(i,px,"liquidation_proxy",at_open);return
        # Fixed TP is a conservative barrier fill, never price improvement
        # on a favorable gap. An adverse gap is handled by the stop/liquidation.
        if hard_tp and sign*(px-p["target"])>=0:
            close(i,p["target"],"take_profit",at_open);return
        # Initial stop remains unchanged before the nominal 2R trigger.
        # Stop only moves favorably, and protected trades can run indefinitely
        # until protected stop or the original Supertrend reversal.
        if not hard_tp:
            if not p["protected"] and sign*(px-p["target"])>=0:
                p["protected"]=True
                p["activation_time"]=int(t[i])+(0 if at_open else 5)
                floor=quantize_stop(p["entry"]+sign*lock_r*p["risk"],TICK,"sell" if sign==1 else "buy")
                if sign*(floor-p["stop"])>0:p["stop"]=floor
            if p["protected"]:
                if sign*(px-p["best"])>0:p["best"]=px
                if trail_r>0:
                    candidate=quantize_stop(p["best"]-sign*max(TICK,trail_r*p["risk"]),TICK,"sell" if sign==1 else "buy")
                    if sign*(candidate-p["stop"])>0:p["stop"]=candidate
        if sign*(px-p["stop"])<=0:
            # Open can gap through a stop; price at an intrabar barrier
            # is a proxy, not an observed order-book fill.
            fill=px if at_open else p["stop"]
            reason="preliq" if p["pre"] is not None and abs(p["stop"]-p["pre"])<=TICK/2 else ("profit_protection" if p["protected"] else "atr")
            close(i,fill,reason,at_open)
    event_indices=np.flatnonzero(np.isin(t,list(events)))
    i=0
    event_cursor=0
    while i<len(t):
        if p is None:
            while event_cursor<len(event_indices) and event_indices[event_cursor]<i:
                event_cursor+=1
            if event_cursor==len(event_indices):break
            i=int(event_indices[event_cursor])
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
                        target=None
                        if tp_mode!="none":
                            target_dist=dist*tp_value if tp_mode=="R" else tp_value
                            target=quantize_stop(price+sign*target_dist,TICK,side)
                        wallet-=fee
                        p=dict(protected=False,activation_time=None,risk=dist,target=target,side=sign,entry=price,time=ts,qty=qty,entry_fee=fee,liq=liq,pre=pre,stop=stop,initial=stop,best=price,activation=activation,distance=distance,trail=False,gap=False)
        if p is not None:
            adverse=l[i] if p["side"]==1 else h[i]
            favorable=h[i] if p["side"]==1 else l[i]
            extremes=(adverse,favorable) if order=="adverse_first" else (favorable,adverse)
            for px in (*extremes,c[i]):
                observe(i,px)
                if p is None:break
        i+=1
    nets=np.array([x["net"] for x in trades])
    wins=int((nets>0).sum());losses=int((nets<0).sum())
    grosswins=float(nets[nets>0].sum());grossloss=-float(nets[nets<0].sum())
    summary=dict(lock_r=lock_r,trail_r=trail_r,hard_tp=hard_tp,activation_hits=sum(x["activated"] for x in trades),protected_exits=sum(x["reason"]=="profit_protection" for x in trades),atr=mult,tp_mode=tp_mode,tp_value=tp_value,trailing=use_trail,tp_hits=sum(x["reason"]=="take_profit" for x in trades),atr_hits=sum(x["reason"]=="atr" for x in trades),trail_hits=sum(x["reason"]=="trail" for x in trades),st_hits=sum(x["reason"]=="supertrend" for x in trades),preliq_hits=sum(x["reason"]=="preliq" for x in trades),offer=offer,path=order,trades=len(trades),wins=wins,losses=losses,win_rate=round(wins/len(trades)*100,2) if trades else None,net=round(float(nets.sum()),4),fees=round(sum(x["fees"] for x in trades),4),pf=round(grosswins/grossloss,3) if grossloss else None,max_closed_dd_pct=round(dd*100,3),liquidations=sum(x["reason"]=="liquidation_proxy" for x in trades),waived=sum(x["waived"] for x in trades),gap_exposed=gaps_open,open_at_end=bool(p),open_unrealized=round(p["side"]*(c[-1]-p["entry"])*p["qty"]-p["entry_fee"],4) if p else 0.,skips=skips)
    return summary,trades

def main():
    ap=argparse.ArgumentParser()
    ap.add_argument("--data",type=Path,required=True)
    ap.add_argument("--out",type=Path,required=True)
    a=ap.parse_args();a.out.mkdir(parents=True,exist_ok=True)
    f=load(a.data);events=prepare(f)
    summaries=[];trades=[]
    for offer in (True,False):
        for order in ("adverse_first","favorable_first"):
            old,old_trades=original_replay(f,events,3.,offer,order,"R",2.,False)
            s,z=replay(f,events,offer,order,0.,0.,True)
            assert all(s[k]==v for k,v in old.items()),(old,s)
            for x,y in zip(old_trades,z,strict=True):
                assert all(y[k]==v for k,v in x.items()),(x,y)
            summaries.append(s);trades.extend(z)
    print("HARD_TP_BASELINE_PARITY_4_PASSED",flush=True)
    for lock in (.5,1.,1.5,1.75):
        for trail in (0.,.25,.5,1.,1.5,2.):
            for offer in (True,False):
                for order in ("adverse_first","favorable_first"):
                    s,z=replay(f,events,offer,order,lock,trail)
                    summaries.append(s);trades.extend(z)
    d=pd.DataFrame(summaries)
    assert len(d)==100
    keys=["hard_tp","lock_r","trail_r"]
    rank=d.groupby(keys,as_index=False).agg(
        worst_net=("net","min"),best_net=("net","max"),
        worst_dd_pct=("max_closed_dd_pct","max"),min_trades=("trades","min"),
        min_win_rate=("win_rate","min"),min_pf=("pf","min"),
        min_activations=("activation_hits","min"),min_protected_exits=("protected_exits","min"),
        max_liquidations=("liquidations","max"),gap_exposed=("gap_exposed","max"),
        open_at_end=("open_at_end","max"))
    for flag,col in ((True,"offer"),(False,"no_offer")):
        z=d[d.offer==flag].groupby(keys,as_index=False).agg(**{
            col+"_worst_net":("net","min"),col+"_best_net":("net","max")})
        rank=rank.merge(z,on=keys,validate="one_to_one")
    rank=rank.sort_values("worst_net",ascending=False)
    d.to_csv(a.out/"summary.csv",index=False)
    rank.to_csv(a.out/"robust_rank.csv",index=False)
    pd.DataFrame(trades).to_csv(a.out/"trades.csv.gz",index=False,compression="gzip")
    baseline=rank[rank.hard_tp].iloc[0]
    better=int((~rank.hard_tp & (rank.worst_net>baseline.worst_net)).sum())
    report=[
        "# ETH 15M: profit protection after 2R",
        "",
        "Pinned 5s source: "+DATA_COMMIT+"; 544,339 trade OHLC candles, Nov 5–Dec 6 2026 UTC.",
        "Initial stop 3 ATR14; 2R is an activation trigger, not an immediate exit, except hard-TP control. Profit-lock floors +0.5R, +1R, +1.5R, +1.75R. After activation, optional trailing distance 0.25R, 0.5R, 1R, 1.5R or 2R from favorable extreme; zero means fixed floor only. R is nominal tick-rounded initial ATR stop distance.",
        "All stops monotonic, original Supertrend reversal exit remains on, original preliquidation guard retained. Stop execution at the next observable open when gapped, otherwise barrier proxy.",
        "24 protection settings and 1 hard-TP control, four scenarios each. Hard-TP control parity checked trade-by-trade against original SL/TP engine.",
        "Capital $100, $10 margin budget, synthetic portfolio mode, 100x ceiling, 0.059% fee incl GST per side; hypothetical 30min waiver sensitivity. Zero slippage; no actual funding, mark or bid/ask; no guaranteed profit floor. One in-sample month.",
        "",
        "Protection settings beating hard TP in worst-case profit: "+str(better)+" / 24.",
        "",
        rank.to_markdown(index=False,floatfmt=".3f"),
        ""
    ]
    (a.out/"RESEARCH_REPORT.md").write_text("\n".join(report))
    (a.out/"metadata.json").write_text(json.dumps(dict(data_commit=DATA_COMMIT,rows=len(f),simulations=len(d),protection_settings=24,hard_tp_control_parity=True,beats_control_worst_net=better,initial_atr=3,activation_R=2,slippage=0,funding="excluded"),indent=2))
    print("PROTECTION_COMPLETE",json.dumps(dict(simulations=len(d),beats_control=better)),flush=True)
    for item in rank.to_dict("records"):print("PROTECTION_RESULT",json.dumps(item,default=str),flush=True)
if __name__=="__main__":main()
