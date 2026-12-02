"""Frozen multi-year replay of every prior RSI/exit/protection tuple.
Only native Delta India trade-price archives. No gap filling.
Separate year books, complete UTC months only, close at period/block end.
"""
import argparse, hashlib, json
from pathlib import Path
import numpy as np
import pandas as pd
import research_st_first_touch_rsi_exit_grid as eg
from research_st_first_touch_rsi_profit_protection import run, PROTECTIONS, PARAMS
from research_st_first_touch_rsi_reconstruction import load,bars,FILTERS,NOTIONAL,FEE

ROOT=Path("data/delta_india")
COLS=["open","high","low","close"]

def read_checked(p,sha,rows):
    assert hashlib.sha256(p.read_bytes()).hexdigest()==sha,("sha mismatch",str(p))
    d=pd.read_csv(p,usecols=["time"]+COLS,dtype={"time":"int64",**{c:"float64" for c in COLS}})
    assert len(d)==rows,("row mismatch",str(p))
    d.index=pd.to_datetime(d.time,unit="s",utc=True).astype("datetime64[ns, UTC]")
    assert d.index.is_unique and d.index.is_monotonic_increasing
    assert np.isfinite(d[COLS].to_numpy()).all() and (d.low>0).all()
    assert ((d.high>=d[["open","close"]].max(axis=1))&(d.low<=d[["open","close"]].min(axis=1))).all()
    return d[COLS]

def archive2024(symbol):
    parts=[]
    p=ROOT/symbol/"2024_verified_archive"
    if (p/"manifest.json").exists():
        doc=json.loads((p/"manifest.json").read_text())
        assert doc["synthetic_rows"]==0
        for m in doc["months"]:
            if m["series"]=="trade_1m":
                parts.append(read_checked(p/"trade_1m"/(m["month"]+".csv.gz"),m["sha256"],m["observed"]))
    raw=pd.concat(parts).sort_index() if parts else pd.DataFrame(columns=COLS,index=pd.DatetimeIndex([],tz="UTC"))
    assert raw.index.is_unique
    recovered=[]
    for m in range(1,13):
        key=f"2024-{m:02d}"
        p=ROOT/"2024_recovery_candidates"/symbol/key
        if not (p/"manifest.json").exists():continue
        doc=json.loads((p/"manifest.json").read_text())
        assert doc["symbol"]==symbol and doc["month"]==key
        meta=next(x for x in doc["series"] if x["series"]=="trade_1m")
        assert meta["synthetic_rows"]==0 and meta["overlap_conflicts"]==0
        recovered.append(read_checked(p/meta["file"],meta["sha256"],meta["observed"]))
    if recovered:
        r=pd.concat(recovered).sort_index()
        assert r.index.is_unique
        common=raw.index.intersection(r.index)
        if len(common):
            assert np.allclose(raw.loc[common,COLS].to_numpy(dtype=float),r.loc[common,COLS].to_numpy(dtype=float),rtol=0,atol=1e-9),"conflicting retained/recovered rows"
        raw=pd.concat([raw,r.loc[~r.index.isin(raw.index)]]).sort_index()
    return raw

def archive2026(symbol):
    root=ROOT/symbol/"1m"
    doc=json.loads((root/"manifest.json").read_text())
    parts=[]
    for meta in doc["partitions"]:
        if "2025-12.csv.gz"<=meta["file"]<="2026-11.csv.gz":
            parts.append(read_checked(root/meta["file"],meta["sha256_gzip"],meta["observed_candles"]))
    return pd.concat(parts).sort_index()

def complete_months(raw,year):
    good=[];coverage={}
    for m in range(1,13):
        a=pd.Timestamp(f"{year}-{m:02d}-01",tz="UTC")
        b=a+pd.offsets.MonthBegin()
        expected=pd.date_range(a,b,freq="min",inclusive="left").astype("datetime64[ns, UTC]")
        observed=raw.loc[(raw.index>=a)&(raw.index<b)]
        ok=np.array_equal(observed.index.asi8,expected.asi8)
        coverage[f"{year}-{m:02d}"]=dict(observed=len(observed),expected=len(expected),complete=bool(ok))
        if ok:good.append(m)
    return good,coverage

def prepare_year(symbol,year):
    if year==2025:
        raw=load(symbol)[COLS]
    else:
        raw=archive2024(symbol) if year==2024 else archive2026(symbol)
    raw=raw[COLS].astype("float64")
    raw.index=raw.index.astype("datetime64[ns, UTC]")
    good,coverage=complete_months(raw,year)
    assert good,("no complete months",symbol,year)
    runs=[]
    for m in good:
        if not runs or m!=runs[-1][-1]+1:runs.append([m])
        else:runs[-1].append(m)
    blocks=[];month_vectors=[];offset=0;sidoffset=0;meta=[]
    for group in runs:
        a=pd.Timestamp(f"{year}-{group[0]:02d}-01",tz="UTC")
        b=pd.Timestamp(f"{year}-{group[-1]:02d}-01",tz="UTC")+pd.offsets.MonthBegin()
        # For the training year use exactly the previous runner's source and warmup.
        if year==2025:
            f=raw.loc[raw.index<b].copy()
        else:
            prior=raw.loc[(raw.index>=a-pd.Timedelta(minutes=6000))&(raw.index<a)]
            want=pd.date_range(a-pd.Timedelta(minutes=6000),a,freq="min",inclusive="left").astype("datetime64[ns, UTC]")
            warm=prior if np.array_equal(prior.index.asi8,want.asi8) else prior.iloc[:0]
            f=pd.concat([warm,raw.loc[(raw.index>=a)&(raw.index<b)]]).copy()
        assert (np.diff(f.index.asi8)==60_000_000_000).all()
        h=bars(f,"1h");m=bars(f,"5min")
        eg.START=a
        args,allowed=eg.prepare(f,h,m)
        # Explicit numeric contiguous arrays at the JIT boundary; pandas may preserve object dtype after concatenating empty archive partitions.
        integer_indices={4,5,6,13,14,15}
        args=tuple(np.ascontiguousarray(np.asarray(v,dtype=np.int64 if k in integer_indices else np.float64)) for k,v in enumerate(args))
        allowed={key:np.ascontiguousarray(np.asarray(v,dtype=np.bool_)) for key,v in allowed.items()}
        assert all(v.dtype.kind in "if" for v in args)
        blocks.append((args,allowed,offset,sidoffset))
        month_vectors.append(f.index.month.to_numpy())
        meta.append(dict(months=group,warmup_before_start=int(f.index.searchsorted(a)),first_scoring_minute=str(f.index[max(f.index.searchsorted(a),6000)]),signals=len(args[-1])))
        offset+=len(f);sidoffset+=len(args[-1])
    return blocks,np.concatenate(month_vectors),good,dict(months=coverage,blocks=meta)

def replay(blocks,months,mode,exits,protection):
    led=[]
    for args,allowed,offset,sidoffset in blocks:
        raw=run(*args,allowed[mode],*exits,*protection)
        raw[:,0]+=sidoffset;raw[:,1:3]+=offset
        led.append(raw)
    return eg.evaluate(np.concatenate(led,axis=0),months)

def default(x):
    if isinstance(x,np.generic):return x.item()
    return str(x)

def main(symbol):
    out=Path("analysis/st_first_touch_multiyear")/symbol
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
                    if y==2025 and name=="lock_1R_at_2R" and ((symbol=="BTCUSD" and n==408 and mode=="C") or (symbol=="ETHUSD" and n==498 and mode=="original")):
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
    d=pd.DataFrame(rows);assert len(d)==49504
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
    if symbol=="BTCUSD":
        q=d[(d.config==408)&(d["filter"]=="C")&d.protection.isin(["none","lock_1R_at_2R"])]
    else:
        q=d[((d.config==498)&(d["filter"]=="original")&d.protection.isin(["none","lock_1R_at_2R"]))|((d.config==340)&(d["filter"]=="A")&d.protection.isin(["none","retain_50pct_at_2R"]))|((d.config==336)&(d["filter"].isin(["original","A"]))&(d.protection=="none"))]
    emit("FROZEN",q,20)
    (out/"assumptions.json").write_text(json.dumps(dict(notional=NOTIONAL,fee_side=FEE,period="complete UTC months, per-year independent and contiguous blocks",warmup="6000 minutes before period if fully available, otherwise cold start within block",gap_policy="exclude incomplete UTC months; close positions at block/year end; no interpolation",validation="2025 prior grid frozen; combined-year rankings exploratory, not untouched OOS",slippage=0,funding=False,liquidation=False,scalper_offer="hypothetical waiver under 30m"),indent=2))

if __name__=="__main__":
    p=argparse.ArgumentParser();p.add_argument("symbol",choices=["BTCUSD","ETHUSD"]);main(p.parse_args().symbol)
