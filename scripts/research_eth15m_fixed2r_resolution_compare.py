"""Matched-period fixed 2R replay, with entry timing isolated from candle size."""
import argparse,hashlib,json,time,urllib.parse,urllib.request
from pathlib import Path
import numpy as np
import pandas as pd
from research_eth15m_stop_sweep_5s_20261206 import load,prepare
from research_eth15m_sltp_5s_20261206 import replay as replay5
from research_eth15m_fixed2r_1m import replay as replay1,prepare as prepare1
COLS=["time","open","high","low","close","volume"]
def normalize(d):
    d=d[COLS].apply(pd.to_numeric,errors="raise")
    assert np.isfinite(d.to_numpy(dtype=float)).all()
    assert np.equal(d.time,np.floor(d.time)).all()
    d["time"]=d.time.astype("int64")
    d=d.sort_values("time").reset_index(drop=True)
    assert not d.time.duplicated().any() and (d.time%60==0).all()
    assert ((d.low>0)&(d.low<=d[["open","close"]].min(axis=1))&(d.high>=d[["open","close"]].max(axis=1))&(d.volume>=0)).all()
    d.index=pd.to_datetime(d.time,unit="s",utc=True);return d
def native(directory,start,end):
    m=json.loads((directory/"manifest.json").read_text())
    assert m["symbol"]=="ETHUSD" and m["resolution"]=="1m"
    parts=[]
    for z in m["partitions"]:
        if int(pd.Timestamp(z["utc_end_exclusive"]).timestamp())<=start or int(pd.Timestamp(z["utc_start"]).timestamp())>=end:continue
        p=directory/z["file"];assert hashlib.sha256(p.read_bytes()).hexdigest()==z["sha256_gzip"]
        d=pd.read_csv(p);assert len(d)==z["observed_candles"]
        parts.append(d[(d.time>=start)&(d.time<end)])
    d=normalize(pd.concat(parts,ignore_index=True))
    saved=d.copy();known=set(d.time)
    # Fill only missing native time slots with direct exchange 1m data.
    # Never substitute aggregated prices in the native comparison.
    missing=sorted(set(range(start,end,60))-known);groups=[]
    for t in missing:
        if not groups or t!=groups[-1][-1]+60:groups.append([t])
        else:groups[-1].append(t)
    rows=[];errors=0
    for g in groups:
        for i in range(0,len(g),1200):
            chunk=g[i:i+1200];lo,hi=chunk[0],chunk[-1]
            for n in range(2):
                try:
                    q=urllib.parse.urlencode(dict(symbol="ETHUSD",resolution="1m",start=lo,end=hi))
                    req=urllib.request.Request("https://api.india.delta.exchange/v2/history/candles?"+q,headers={"Accept":"application/json","User-Agent":"BTC-Analysis-research/1.0"})
                    with urllib.request.urlopen(req,timeout=12) as resp:data=json.load(resp)
                    assert data.get("success") is True and isinstance(data["result"],list)
                    rows.extend({k:r[k] for k in COLS} for r in data["result"] if lo<=int(r["time"])<=hi and int(r["time"]) not in known)
                    break
                except Exception as e:
                    if n:errors+=1;print("NATIVE_FETCH_ERROR",lo,hi,type(e).__name__,flush=True)
                    else:time.sleep(2)
            if errors>=3:break
            time.sleep(.12)
        if errors>=3:break
    if rows:
        new=normalize(pd.DataFrame(rows));d=normalize(pd.concat([saved,new],ignore_index=True))
    return d,saved,errors
def agg(f):
    a=f.resample("1min").agg(dict(open="first",high="max",low="min",close="last",volume="sum",time="count"))
    a=a[a.time==12].copy();a["time"]=[int(x.timestamp()) for x in a.index]
    return normalize(a.reset_index(drop=True))
def main():
    ap=argparse.ArgumentParser();ap.add_argument("--five",type=Path,required=True);ap.add_argument("--one",type=Path,required=True);ap.add_argument("--out",type=Path,required=True);a=ap.parse_args();a.out.mkdir(parents=True,exist_ok=True)
    raw=load(a.five);derived=agg(raw)
    start=int(derived.time.iloc[0]);end=int(derived.time.iloc[-1])+60
    f=raw[(raw.time>=start)&(raw.time<end)].copy()
    # Match coverage exactly: drop partial minute buckets from both resolutions.
    matched=f[(f.time//60*60).isin(derived.time)].copy()
    assert len(matched)==12*len(derived)
    events=prepare(raw)
    derived_times=set(derived.time)
    shifted={t+50:v for t,v in events.items() if t+50 in derived_times}
    # Original signal calculation shared, exact +60s entry/reversal timestamp.
    assert all(t%60==0 for t in shifted)
    native1,saved,errors=native(a.one,start,end)
    native1.to_csv(a.out/"native_1m.csv.gz",index=False,compression="gzip")
    keys=["open","high","low","close","volume"]
    paired=derived[keys].join(native1[keys],lsuffix="_5s",rsuffix="_native",how="inner")
    mismatches={k:int((~np.isclose(paired[k+"_5s"],paired[k+"_native"],rtol=0,atol=1e-7)).sum()) for k in keys}
    expected=(end-start)//60
    coverage=dict(start=str(derived.index[0]),end_exclusive=str(pd.to_datetime(end,unit="s",utc=True)),expected_minutes=expected,complete_derived_minutes=len(derived),matched_five_second_rows=len(matched),native_minutes=len(native1),pinned_native_minutes=len(saved),native_missing=expected-len(native1),download_errors=errors,overlap_minutes=len(paired),native_ohlcv_mismatches=mismatches)
    print("RESOLUTION_COVERAGE",json.dumps(coverage),flush=True)
    summaries=[];trades=[]
    def run(label,period,df,ev,engine):
        for offer in (True,False):
            for path in ("adverse_first","favorable_first"):
                s,z=engine(df,ev,3.,offer,path,"R",2.,False)
                s.update(test=label,period=period,rows=len(df),start=str(df.index[0]),last=str(df.index[-1]),entry_signals=sum(v[0] is not None for v in ev.values()),gap_affected_trades=sum(x["uncertain_gap"] for x in z))
                summaries.append(s);trades.extend(dict(test=label,period=period,**x) for x in z)
                print("RESOLUTION_RESULT",json.dumps(s,default=str),flush=True)
    # Original baseline (including final partial minute), then identical
    # entry times and exact common underlying coverage. Also test realistic
    # 5s +10s timing versus 1m +60s timing on the common range.
    run("5s_original_plus10","original_archive",raw,events,replay5)
    matched_times=set(matched.time)
    native_timing={t:v for t,v in events.items() if t in matched_times}
    run("5s_plus10","full_matched",matched,native_timing,replay5)
    run("5s_plus60","full_matched",matched,shifted,replay5)
    run("1m_aggregated_plus60","full_matched",derived,shifted,replay1)
    # Compare directly downloaded native 1m with the same 5s window. If full
    # native data unavailable, explicitly use only the consecutive saved overlap.
    nset=set(native1.time)
    if len(native1)==expected and all(t in nset for t in range(start,end,60)):
        n=native1;label="native_full"
    else:
        n=saved;label="native_pinned_overlap"
    nstart=int(n.time.iloc[0]);nend=int(n.time.iloc[-1])+60
    common=set(n.time)&set(derived.time)
    common={t for t in common if nstart<=t<nend}
    n=n[n.time.isin(common)];d=derived[derived.time.isin(common)]
    m=matched[(matched.time//60*60).isin(common)]
    ev={t:v for t,v in shifted.items() if t in common}
    # Each source's actual 15m aggregates can differ. Report identical
    # 5s-derived signals first, then native-generated signals independently.
    run("5s_plus60",label,m,ev,replay5)
    run("1m_aggregated_plus60",label,d,ev,replay1)
    run("1m_native_common_signals_plus60",label,n,ev,replay1)
    nev=prepare1(n)
    run("1m_native_own_signals_plus60",label,n,nev,replay1)
    report=pd.DataFrame(summaries);report.to_csv(a.out/"summary.csv",index=False)
    pd.DataFrame(trades).to_csv(a.out/"trades.csv.gz",index=False,compression="gzip")
    (a.out/"metadata.json").write_text(json.dumps(dict(coverage=coverage,fee=.00059,capital=100,margin_budget=10,leverage_ceiling=100,sl_atr=3,tp_R=2,slippage=0,funding="excluded",native_source="Delta India exchange public 1m archive and direct endpoint",native_period=label,notes="No lookahead; partial 1m buckets dropped in matched comparisons; 5s-derived closed 15m events shared unless explicitly native own signals; OHLC proxies, synthetic liquidation."),indent=2))
    (a.out/"RESEARCH_REPORT.md").write_text("# Matched 5s vs 1m Fixed 2R\n\n"+json.dumps(coverage,indent=2)+"\n\n"+report.to_markdown(index=False)+"\n")
if __name__=="__main__":main()
