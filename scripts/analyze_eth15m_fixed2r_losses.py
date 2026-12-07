"""Descriptive loss attribution, no strategy optimization or new orders.
Use saved executed trade ledgers, native 1m candles, strictly closed features.
MFE/MAE reported as conservative observed-before-exit lower bounds and
exit-minute extrema upper bounds, not claims about intraminute sequence.
"""
import argparse,hashlib,json
from pathlib import Path
import numpy as np
import pandas as pd
from research_eth15m_fixed2r_1m import load,indicators
PIN="1bf819bdd2c9a3a4e8a2587ab4a2e3f00f358668"
def bars(f,n):
    x=f.resample(f"{n}min").agg(dict(open="first",high="max",low="min",close="last",volume="sum",time="count"))
    return x,x.time.eq(n)
def features(x):
    v=indicators(x)
    delta=v.close.diff()
    # Wilder RSI seeded on first 14 changes; ADX uses causal Wilder smoothing.
    from research_eth15m_stop_sweep_5s_20261206 import rma
    up=rma(delta.clip(lower=0),14);down=rma(-delta.clip(upper=0),14)
    v["rsi"]=100-100/(1+up/down)
    v.loc[(up==0)&(down==0),"rsi"]=50
    dh=v.high.diff();dl=-v.low.diff()
    plus=pd.Series(np.where((dh>dl)&(dh>0),dh,0.),index=v.index)
    minus=pd.Series(np.where((dl>dh)&(dl>0),dl,0.),index=v.index)
    p=100*rma(plus,14)/v.atr14;m=100*rma(minus,14)/v.atr14
    dx=100*(p-m).abs()/(p+m).replace(0,np.nan)
    v["adx"]=rma(dx,14) if dx.notna().sum()>=14 else np.nan
    v["ema50"]=v.close.ewm(span=50,adjust=False).mean()
    v["efficiency20"]=(v.close-v.close.shift(20)).abs()/v.close.diff().abs().rolling(20).sum()
    return v
def latest(b,valid,ts,n):
    # Align to fully closed bar; no current incomplete candle.
    cutoff=ts.floor(f"{n}min")-pd.Timedelta(minutes=n)
    j=b.index.get_indexer([cutoff])[0]
    if j<0 or not valid.iloc[j]:return None
    invalid=np.flatnonzero(~valid.iloc[max(0,j-999):j+1].to_numpy())
    start=max(0,j-999)
    if len(invalid):start+=int(invalid[-1])+1
    if j-start+1<100:return None
    return features(b.iloc[start:j+1]).iloc[-1]
def summarize(x,keys):
    return x.groupby(keys,dropna=False,observed=True).agg(trades=("net","size"),wins=("win","sum"),net=("net","sum"),avg_net=("net","mean"),avg_mfe_lower_R=("mfe_lower_R","mean"),avg_mae_lower_R=("mae_lower_R","mean"),tp_hits=("tp","sum"),stop_hits=("sl","sum")).reset_index().assign(win_rate=lambda d:100*d.wins/d.trades)
def main():
    ap=argparse.ArgumentParser();ap.add_argument("--data",type=Path,required=True);ap.add_argument("--out",type=Path,required=True);a=ap.parse_args();a.out.mkdir(parents=True,exist_ok=True)
    # load() validates original monthly archive checksums and gap coverage.
    f,coverage=load(a.data)
    p=a.data/"analysis/eth15m_fixed2r_resolution_compare/native_1m.csv.gz"
    meta=json.loads((a.data/"analysis/eth15m_fixed2r_native_1m_nov_dec/metadata.json").read_text())
    assert not meta["used_5s_data"] and hashlib.sha256(p.read_bytes()).hexdigest()==meta["native_sha256"]
    n=pd.read_csv(p);n.index=pd.to_datetime(n.time,unit="s",utc=True)
    old=f.loc[f.index.isin(n.index)]
    np.testing.assert_allclose(old[["time","open","high","low","close","volume"]].to_numpy(float),n.loc[old.index,["time","open","high","low","close","volume"]].to_numpy(float),rtol=0,atol=1e-8)
    f=pd.concat([f.loc[~f.index.isin(n.index)],n]).sort_index()
    assert not f.index.duplicated().any()
    led=pd.read_csv(a.data/"analysis/eth15m_fixed2r_1m/trades.csv.gz")
    led=led[(led.offer==True)&(led.path=="adverse_first")&led.period.isin(["2024","2025","2026_partial"])].copy()
    led["sample"]=led.period
    nov=pd.read_csv(a.data/"analysis/eth15m_fixed2r_native_1m_nov_dec/trades.csv.gz")
    nov=nov[(nov.offer==True)&(nov.path=="adverse_first")].copy();nov["sample"]="2026_nov_dec_fresh"
    alltr=pd.concat([led,nov],ignore_index=True)
    assert len(alltr)==176
    bs={n:bars(f,n) for n in (15,60,240)}
    rows=[]
    for t in alltr.to_dict("records"):
        e=pd.to_datetime(int(t["entry_time"]),unit="s",utc=True)
        z=pd.to_datetime(int(t["exit_time"]),unit="s",utc=True)
        side=int(t["side"]);ep=float(t["entry"]);risk=abs(float(t["target"])-ep)/2
        assert risk>0
        row=dict(t,entry_utc=str(e),exit_utc=str(z),month=z.strftime("%Y-%m"),win=int(t["net"]>0),tp=int(t["reason"]=="take_profit"),sl=int(t["reason"] in ("atr","preliq","liquidation_proxy")),risk=risk,net_R=t["net"]/(risk*t["qty"]))
        # Signal bar is the preceding fully closed 15m bar. HTF info uses
        # only fully closed 1h/4h bars, not partial current bars.
        for minutes,(b,valid) in bs.items():
            v=latest(b,valid,e,minutes);prefix=f"m{minutes}_"
            if v is None:
                row.update({prefix+k:np.nan for k in ("rsi","adx","atr_ratio","vol_ratio","st_distance_R","ema50_aligned","st_aligned","efficiency20","atr_pct")})
                continue
            row.update({prefix+"rsi":v.rsi,prefix+"adx":v.adx,prefix+"atr_ratio":v.atr_ratio,prefix+"vol_ratio":v.volume_ratio,prefix+"st_distance_R":side*(ep-v.st)/risk,prefix+"ema50_aligned":int(side*(v.close-v.ema50)>0),prefix+"st_aligned":int(side==-int(v.dir)),prefix+"efficiency20":v.efficiency20,prefix+"atr_pct":100*v.atr14/v.close})
        # A barrier exit can happen anywhere in the previous minute;
        # exclude that entire candle from the lower bound, include only
        # actual exit price; for open exits, exclude the exit minute too.
        # Upper bound includes the prior minute's full range, which may
        # contain moves AFTER an intraminute exit. Conservative labels.
        is_open=t["reason"]=="supertrend"
        # Other exits may also occur at the next open; the saved ledger
        # doesn't distinguish. Excluding the preceding candle is safe.
        certain=f.loc[(f.index>=e)&(f.index<z-pd.Timedelta(minutes=1))]
        possible=f.loc[(f.index>=e)&(f.index<z)]
        exit_move=side*(float(t["exit"])-ep)/risk
        def excursions(a):
            fav=(a.high.max()-ep)/risk if side==1 else (ep-a.low.min())/risk
            adv=(ep-a.low.min())/risk if side==1 else (a.high.max()-ep)/risk
            return max(0,exit_move,fav),max(0,-exit_move,adv)
        ml,al=excursions(certain);mu,au=excursions(possible)
        row.update(mfe_lower_R=ml,mfe_upper_R=mu,mae_lower_R=al,mae_upper_R=au,
                   missing_trade_minutes=max(0,int((z-e).total_seconds()//60)-len(possible)))
        for r in (.5,1,1.5):
            row[f"reached_{r}R_lower"]=int(ml>=r);row[f"reached_{r}R_upper"]=int(mu>=r)
        rows.append(row)
    d=pd.DataFrame(rows)
    # Match all original closed-trade counts and money to saved ledgers.
    assert len(d)==len(alltr) and abs(d.net.sum()-alltr.net.sum())<1e-8
    d["focus"]=np.where(d["sample"]=="2026_nov_dec_fresh","Nov5-Dec6",d.month)
    d["direction"]=d.side.map({1:"long",-1:"short"})
    d["htf_alignment"]=np.where(d.m60_st_aligned.isna()|d.m240_st_aligned.isna(),"unknown",np.where((d.m60_st_aligned==1)&(d.m240_st_aligned==1),"both",np.where((d.m60_st_aligned==0)&(d.m240_st_aligned==0),"neither","mixed")))
    d["adx_band"]=pd.cut(d.m60_adx,[-np.inf,20,25,np.inf],labels=["below20","20to25","above25"],right=False)
    d["rsi_directional"]=np.where(d.side==1,d.m15_rsi,100-d.m15_rsi)
    d["rsi_band"]=pd.cut(d.rsi_directional,[-np.inf,45,55,65,np.inf],labels=["below45","45to55","55to65","above65"],right=False)
    d["atr_band"]=pd.cut(d.m15_atr_ratio,[0,1.1,1.25,np.inf],labels=["below1.1","1.1to1.25","above1.25"],right=False)
    d["st_distance_band"]=pd.cut(d.m15_st_distance_R,[-np.inf,.5,1,np.inf],labels=["below0.5R","0.5to1R","above1R"],right=False)
    d.to_csv(a.out/"trade_features.csv",index=False)
    focus=d[d.focus.isin(["2026-03","2026-04","Nov5-Dec6"])]
    summaries=[]
    for col in ("direction","htf_alignment","adx_band","rsi_band","atr_band","st_distance_band"):
        for scope,data in (("all_annual",d[d["sample"]!="2026_nov_dec_fresh"]),("focus",focus)):
            keys=[col] if scope=="all_annual" else ["focus",col]
            result=summarize(data,keys)
            for x in result.to_dict("records"):
                summaries.append(dict(scope=scope,feature=col,**x))
                print("LOSS_FEATURE",json.dumps(dict(scope=scope,feature=col,**x),default=str),flush=True)
    pd.DataFrame(summaries).to_csv(a.out/"feature_groups.csv",index=False)
    losses=d[d.win==0];mfe=[]
    for key,g in losses.groupby("focus"):
        item=dict(period=key,losses=len(g),avg_mfe_R=g.mfe_lower_R.mean(),avg_mae_R=g.mae_lower_R.mean(),gap_trades=int((g.missing_trade_minutes>0).sum()))
        for r in (.5,1,1.5):
            item[f"reached_{r}R_certain"]=int(g[f"reached_{r}R_lower"].sum())
            item[f"reached_{r}R_possible"]=int(g[f"reached_{r}R_upper"].sum())
        mfe.append(item);print("LOSS_EXCURSIONS",json.dumps(item),flush=True)
    pd.DataFrame(mfe).to_csv(a.out/"loss_excursions.csv",index=False)
    (a.out/"metadata.json").write_text(json.dumps(dict(data_commit=PIN,trade_count=len(d),annual_trades=len(led),fresh_nov_dec_trades=len(nov),native_1m_only=True,offer=True,path="adverse_first",no_strategy_changes=True,features="closed bars only; 100 contiguous minimum, up to 1000 bars; unavailable marked missing",limitations="executed trades only; capital depletion censors later signals; association not causal; MFE bounds exclude/include uncertain last minute; no funding or actual marks/BBO"),indent=2))
    (a.out/"RESEARCH_REPORT.md").write_text("# ETH Fixed 2R loss analysis\n\nDescriptive analysis of original executed trades. No optimization, no new strategy, no 5s data. Higher-timeframe features strictly closed; MFE bounds account for unknown exit-minute order. Capital-depleted samples censor later signals; association is not proof of a tradable filter.\n\n"+pd.DataFrame(mfe).to_markdown(index=False)+"\n\n"+pd.DataFrame(summaries).to_markdown(index=False)+"\n")
    print("LOSS_ANALYSIS_COMPLETE",len(d),flush=True)
if __name__=="__main__":main()
