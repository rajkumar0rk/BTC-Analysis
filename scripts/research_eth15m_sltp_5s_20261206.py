"""ETH 15m SL/TP matrix using the previously validated 5s dataset and original signal/risk helpers. Research only."""
from research_eth15m_stop_sweep_5s_20261206 import (
    load,prepare,replay as baseline_replay,portfolio_size_contracts,
    portfolio_synthetic_stop,quantize_stop,effective_stop,trailing_points,
    MULTS,FEE,TICK,LOT,DATA_COMMIT
)
import argparse,json
from pathlib import Path
import numpy as np
import pandas as pd

TP_CONFIGS=[("none",0.)]+[("R",x) for x in (.25,.5,.75,1.,1.5,2.,3.,4.)]+[("USD",x) for x in (2.,4.,6.,8.,10.,15.,20.,30.)]

def replay(f,events,mult,offer,order,tp_mode,tp_value,use_trail):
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
        trades.append(dict(mult=mult,tp_mode=tp_mode,tp_value=tp_value,trailing=use_trail,offer=offer,path=order,target=p['target'],entry_time=p["time"],exit_time=exit_t,side=p["side"],entry=p["entry"],exit=px,qty=p["qty"],initial_stop=p["initial"],net=net,gross=gross,fees=p["entry_fee"]+fee+penalty,held_s=held,reason=reason,waived=waived,uncertain_gap=p["gap"],wallet=wallet))
        p=None
    def observe(i,px,at_open=False):
        if p is None:return
        sign=p["side"]
        liq=p["liq"]
        if liq is not None and sign*(px-liq)<=0:
            close(i,px,"liquidation_proxy",at_open);return
        # Fixed TP is a conservative barrier fill, never price improvement
        # on a favorable gap. An adverse gap is handled by the stop/liquidation.
        if p["target"] is not None and sign*(px-p["target"])>=0:
            close(i,p["target"],"take_profit",at_open);return
        if use_trail and sign*(px-p["entry"])>=p["activation"]:p["trail"]=True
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
                        p=dict(target=target,side=sign,entry=price,time=ts,qty=qty,entry_fee=fee,liq=liq,pre=pre,stop=stop,initial=stop,best=price,activation=activation,distance=distance,trail=False,gap=False)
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
    summary=dict(atr=mult,tp_mode=tp_mode,tp_value=tp_value,trailing=use_trail,tp_hits=sum(x["reason"]=="take_profit" for x in trades),atr_hits=sum(x["reason"]=="atr" for x in trades),trail_hits=sum(x["reason"]=="trail" for x in trades),st_hits=sum(x["reason"]=="supertrend" for x in trades),preliq_hits=sum(x["reason"]=="preliq" for x in trades),offer=offer,path=order,trades=len(trades),wins=wins,losses=losses,win_rate=round(wins/len(trades)*100,2) if trades else None,net=round(float(nets.sum()),4),fees=round(sum(x["fees"] for x in trades),4),pf=round(grosswins/grossloss,3) if grossloss else None,max_closed_dd_pct=round(dd*100,3),liquidations=sum(x["reason"]=="liquidation_proxy" for x in trades),waived=sum(x["waived"] for x in trades),gap_exposed=gaps_open,open_at_end=bool(p),open_unrealized=round(p["side"]*(c[-1]-p["entry"])*p["qty"]-p["entry_fee"],4) if p else 0.,skips=skips)
    return summary,trades

def main():
    ap=argparse.ArgumentParser()
    ap.add_argument("--data",type=Path,required=True)
    ap.add_argument("--out",type=Path,required=True)
    a=ap.parse_args();a.out.mkdir(parents=True,exist_ok=True)
    f=load(a.data);events=prepare(f)
    # Reproduce previous results exactly for the entire original matrix.
    for order in ("adverse_first","favorable_first"):
        for offer in (True,False):
            for mult in MULTS:
                old,old_trades=baseline_replay(f,events,mult,offer,order)
                new,new_trades=replay(f,events,mult,offer,order,"none",0.,True)
                assert all(new[k]==v for k,v in old.items()),(old,new)
                for x,y in zip(old_trades,new_trades,strict=True):
                    assert all(y[k]==v for k,v in x.items()),(x,y)
    print("BASELINE_PARITY_32_PASSED",flush=True)
    summaries=[];trades=[]
    for mult in MULTS:
        for tp_mode,tp_value in TP_CONFIGS:
            for use_trail in (True,False):
                for order in ("adverse_first","favorable_first"):
                    for offer in (True,False):
                        s,z=replay(f,events,mult,offer,order,tp_mode,tp_value,use_trail)
                        summaries.append(s);trades.extend(z)
            print("MATRIX_PROGRESS",json.dumps(dict(sl=mult,tp_mode=tp_mode,tp_value=tp_value,completed=len(summaries))),flush=True)
    d=pd.DataFrame(summaries)
    assert len(d)==8*17*2*2*2==1088
    keys=["atr","tp_mode","tp_value","trailing"]
    rank=d.groupby(keys,as_index=False).agg(
        worst_net=("net","min"),mean_net=("net","mean"),best_net=("net","max"),
        worst_dd_pct=("max_closed_dd_pct","max"),min_trades=("trades","min"),
        min_win_rate=("win_rate","min"),min_pf=("pf","min"),
        max_liquidations=("liquidations","max"),gap_exposed=("gap_exposed","max"),
        open_at_end=("open_at_end","max"))
    for flag,col in ((True,"offer"),(False,"no_offer")):
        z=d[d.offer==flag].groupby(keys,as_index=False).agg(**{
            col+"_worst_net":("net","min"),col+"_best_net":("net","max")})
        rank=rank.merge(z,on=keys,validate="one_to_one")
    rank=rank.sort_values(["worst_net","mean_net"],ascending=False)
    rank["all_four_profitable"]=rank.worst_net>0
    d.to_csv(a.out/"summary.csv",index=False)
    rank.to_csv(a.out/"robust_rank.csv",index=False)
    pd.DataFrame(trades).to_csv(a.out/"trades.csv.gz",index=False,compression="gzip")
    top=rank.head(20)
    report=[
        "# ETH Futures 15M: 5-second SL/TP sweep",
        "",
        "Data: pinned commit "+DATA_COMMIT+"; 544,339 actual 5s ETHUSD trade candles, three gaps.",
        "Eight ATR stops, 17 target settings (no TP, eight risk/reward targets, eight fixed ETH USD points), trailing enabled/disabled, two fee scenarios and two intrabar order assumptions.",
        "1088 simulations, 272 independent strategy settings. Original 32 baseline scenarios reproduced exactly.",
        "Fixed R target uses the nominal tick-rounded ATR stop distance, not a tighter synthetic liquidation stop.",
        "Capital $100, $10 sizing margin, 100x notional ceiling, 0.059% taker+GST per side; 30-minute exit waiver assumed in offer scenarios. Supertrend reversal exit remains enabled in all models.",
        "Ranking by minimum closed net across the four path/fee scenarios, not by best-case P&L. In-sample comparison only.",
        "Trade OHLC is a mark/bid-ask proxy. Zero slippage, no funding settlement, no observed depth or fill evidence. No actual liquidation or promotion guarantee. Open trades shown separately; not included in closed P&L.",
        "",
        "Profitable across all four scenarios: "+str(int(rank.all_four_profitable.sum()))+" / "+str(len(rank)),
        "",
        top.to_markdown(index=False,floatfmt=".3f"),
        "",
    ]
    (a.out/"RESEARCH_REPORT.md").write_text("\n".join(report))
    (a.out/"metadata.json").write_text(json.dumps(dict(data_commit=DATA_COMMIT,rows=len(f),configurations=len(d),settings=len(rank),baseline_parity=True,profitable_all_four=int(rank.all_four_profitable.sum()),capital=100,margin_budget=10,leverage_ceiling=100,fee_each_side=FEE,slippage=0,funding="excluded",tp_reference="nominal ATR stop distance; fixed USD per ETH",supertrend_reversal=True),indent=2))
    print("MATRIX_COMPLETE",json.dumps(dict(simulations=len(d),settings=len(rank),positive_all_four=int(rank.all_four_profitable.sum()))),flush=True)
    for item in top.to_dict("records"):
        print("ROBUST_TOP",json.dumps(item,default=str),flush=True)

if __name__=="__main__":main()
