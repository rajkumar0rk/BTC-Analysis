"""Asymmetric RSI threshold test; use unchanged multiyear execution and archives."""
import argparse,json,itertools
from pathlib import Path
import numpy as np
import pandas as pd
from research_st_first_touch_multiyear import prepare_year,replay,default,eg,PARAMS,PROTECTIONS,NOTIONAL,FEE

THRESHOLDS={f"L{l}_S{s}":(l,s) for l,s in itertools.product([50,45,40],[60,55,50])}
FILTERS=["original",*THRESHOLDS]
def accepts(mode,side,r,prev):
    if mode=="original":return True
    if not np.isfinite(r):return False
    l,s=THRESHOLDS[mode]
    return r>l if side==1 else r<s
eg.FILTERS=FILTERS
eg.accepts=accepts
assert len(THRESHOLDS)==9
assert accepts("L40_S60",1,41,0) and accepts("L40_S60",-1,59,0)
assert not accepts("L40_S60",1,40,0) and not accepts("L40_S60",-1,60,0)

def main(symbol):
    out=Path("analysis/st_first_touch_asymmetric_rsi")/symbol
    out.mkdir(parents=True,exist_ok=True)
    years=[2024,2025,2026]
    prepared={y:prepare_year(symbol,y) for y in years}
    cov={y:prepared[y][3] for y in years}
    (out/"coverage.json").write_text(json.dumps(cov,indent=2,default=default))
    print("COVERAGE",json.dumps(dict(symbol=symbol,years={y:prepared[y][2] for y in years},blocks={y:cov[y]["blocks"] for y in years})),flush=True)
    configs=[];seen=set()
    for n,g in enumerate(eg.grid(symbol)):
        key=tuple(g[k] for k in PARAMS)
        if key not in seen:seen.add(key);configs.append((n,g))
    assert len(configs)==442
    rows=[];monthly=[]
    for ix,(n,g) in enumerate(configs):
        exits=[g[k] for k in PARAMS]
        for name,u,a,l,r in PROTECTIONS:
            for mode in FILTERS:
                row=dict(symbol=symbol,config=n,filter=mode,**g,protection=name,punit=u,activation=a,lock=l,retain=r)
                mon=dict(symbol=symbol,config=n,filter=mode,protection=name)
                for y in years:
                    blocks,months,good,_=prepared[y]
                    st,_,mo,mn=replay(blocks,months,mode,exits,(u,a,l,r))
                    for k,v in st.items():row[f"{k}_{y}"]=v
                    row[f"months_{y}"]=len(good)
                    for k in good:
                        mon[f"offer_{y}_{k:02d}"]=round(mo[k-1],2)
                        mon[f"normal_{y}_{k:02d}"]=round(mn[k-1],2)
                    if y==2025 and n==0 and name=="none" and mode=="original":
                        expect={"BTCUSD":(220,-82.13),"ETHUSD":(210,94.42)}[symbol]
                        assert (st["trades"],st["net_offer"])==expect,("2025 baseline regression",st)
                    if y==2025 and name=="lock_1R_at_2R" and symbol=="ETHUSD" and n==498 and mode=="original":
                        expect={"BTCUSD":(50,317.53),"ETHUSD":(101,900.78)}[symbol]
                        assert (st["trades"],st["net_offer"])==expect,("2025 protected regression",st)
                row["total_normal"]=round(sum(row[f"net_normal_{y}"] for y in years),2)
                row["total_offer"]=round(sum(row[f"net_offer_{y}"] for y in years),2)
                row["total_positive_months"]=sum(row[f"normal_positive_months_{y}"] for y in years)
                row["total_offer_months"]=sum(row[f"positive_months_{y}"] for y in years)
                row["total_months"]=sum(row[f"months_{y}"] for y in years)
                row["total_trades"]=sum(row[f"trades_{y}"] for y in years)
                row["all_years_profit"]=all(row[f"net_normal_{y}"]>0 for y in years)
                row["holdout_profit"]=row["net_normal_2024"]>0 and row["net_normal_2026"]>0
                rows.append(row);monthly.append(mon)
        if ix%50==0:print("PROGRESS",symbol,ix,flush=True)
    d=pd.DataFrame(rows);assert len(d)==70720
    d.to_csv(out/"all_configurations.csv.gz",index=False)
    pd.DataFrame(monthly).to_csv(out/"monthly.csv.gz",index=False)
    keys=["symbol","config","filter","family","slunit","sl","tpunit","tp","trailunit","trail","act","mode","closes","be","rr","protection","total_trades","total_normal","total_offer","total_positive_months","total_offer_months","total_months","all_years_profit"]+[f"{k}_{y}" for y in years for k in ["trades","net_normal","net_offer","normal_positive_months","positive_months","months","normal_max_dd","max_dd","win_rate","pf"]]
    def emit(label,w,n=8):
        for rec in w.head(n).to_dict("records"):
            print(label,json.dumps({k:rec.get(k) for k in keys},default=default),flush=True)
    print("TOTAL",json.dumps(dict(symbol=symbol,rows=len(d),all_years_profit=int(d.all_years_profit.sum()),both_validation_years_profit=int(d.holdout_profit.sum()),positive_each_year={y:int((d[f"net_normal_{y}"]>0).sum()) for y in years},max_months=int(d.total_positive_months.max()),max_offer_months=int(d.total_offer_months.max()),total_months=int(d.total_months.iloc[0]),best_total_normal=float(d.total_normal.max())),default=default),flush=True)
    emit("TRAIN_TOP",d.sort_values(["net_normal_2025","normal_positive_months_2025"],ascending=False))
    emit("TRAIN_MONTHS",d.sort_values(["normal_positive_months_2025","net_normal_2025"],ascending=False))
    emit("COMBINED_MONTHS",d.sort_values(["total_positive_months","total_normal"],ascending=False))
    emit("COMBINED_PROFIT",d.sort_values(["total_normal","total_positive_months"],ascending=False))
    emit("ALL_YEARS",d[d.all_years_profit].sort_values(["total_positive_months","total_normal"],ascending=False))
    for mode,w in d.groupby("filter"):
        q=w[w.all_years_profit]
        print("FILTER_TOTAL",json.dumps(dict(symbol=symbol,filter=mode,rows=len(w),profitable_all_years=len(q),max_months=int(w.total_positive_months.max()),max_profit=float(w.total_normal.max()),max_trades=int(w.total_trades.max())),default=default),flush=True)
        for label,sort in [("TRADES",["total_trades","total_normal","total_positive_months"]),("MONTHS",["total_positive_months","total_normal","total_trades"]),("PROFIT",["total_normal","total_positive_months","total_trades"])]:
            emit("FILTER_"+label,q.sort_values(sort,ascending=False),1)
    for label,sort in [("TRADES",["total_trades","total_normal"]),("MONTHS",["total_positive_months","total_normal"]),("PROFIT",["total_normal","total_positive_months"])]:
        emit("OBJECTIVE_"+label,d[d.all_years_profit].sort_values(sort,ascending=False),5)
    # Compare every threshold to its exact no-RSI exit/protection baseline.
    base=d[d["filter"]=="original"][["config","protection","total_normal","total_trades","total_positive_months","all_years_profit"]]
    base=base.rename(columns={k:"baseline_"+k for k in ["total_normal","total_trades","total_positive_months","all_years_profit"]})
    matched=d[d["filter"]!="original"].merge(base,on=["config","protection"],validate="many_to_one")
    matched["delta_profit"]=matched.total_normal-matched.baseline_total_normal
    matched["delta_trades"]=matched.total_trades-matched.baseline_total_trades
    matched["delta_months"]=matched.total_positive_months-matched.baseline_total_positive_months
    matched.to_csv(out/"matched_no_rsi.csv.gz",index=False)
    # Baseline L50/S50 is mathematically identical to former filter A.
    # Check its known 2025 results as well as the original no-filter regression above.
    q=d[(d.config==340)&(d["filter"]=="L50_S50")&(d.protection=="retain_50pct_at_2R")]
    if symbol=="ETHUSD":
        assert len(q)==1 and int(q.iloc[0].trades_2025)==102 and abs(q.iloc[0].net_normal_2025-1067.67)<.001
    (out/"assumptions.json").write_text(json.dumps(dict(notional=NOTIONAL,fee_side=FEE,period="complete UTC months, per-year independent and contiguous blocks",warmup="6000 minutes before period if fully available, otherwise cold start within block",gap_policy="exclude incomplete UTC months; close positions at block/year end; no interpolation",validation="unchanged prior exits, 9 new asymmetric RSI threshold pairs plus no-RSI control; retrospective rankings, not untouched OOS",slippage=0,funding=False,liquidation=False,scalper_offer="hypothetical waiver under 30m"),indent=2))

if __name__=="__main__":
    p=argparse.ArgumentParser();p.add_argument("symbol",choices=["BTCUSD","ETHUSD"]);main(p.parse_args().symbol)
