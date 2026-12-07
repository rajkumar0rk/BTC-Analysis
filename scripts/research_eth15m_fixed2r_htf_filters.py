"""Predeclared A-E comparison, native 1m only. No parameter search.
Higher-timeframe features computed on closed contiguous bars exactly as loss
attribution. Filter entries only; NEVER suppress original reversal events.
"""
import argparse,hashlib,json
from pathlib import Path
import numpy as np
import pandas as pd
from research_eth15m_fixed2r_1m import load,prepare,replay,indicators
PIN="f04e09606c2e8f8eb79b85efb44682b640a4ee02"
VERSIONS={"A":"original","B":"1h_supertrend","C":"4h_supertrend","D":"1h_and_4h_supertrend","E":"1h_and_4h_ema50"}
def ts(s):return int(pd.Timestamp(s,tz="UTC").timestamp())
def filter_events(f,events):
    bars={}
    for n in (60,240):
        b=f.resample(f"{n}min").agg(dict(open="first",high="max",low="min",close="last",volume="sum",time="count"))
        valid=b.time.eq(n).to_numpy()
        bars[n]=(b,valid)
    cache={}
    def closed(t,n):
        k=(n,t//(60*n)*(60*n)-60*n)
        if k in cache:return cache[k]
        b,valid=bars[n];j=b.index.get_indexer([pd.to_datetime(k[1],unit="s",utc=True)])[0]
        val=None
        if j>=0 and valid[j]:
            lo=max(0,j-999)
            bad=np.flatnonzero(~valid[lo:j+1])
            if len(bad):lo+=int(bad[-1])+1
            if j-lo+1>=100:
                v=indicators(b.iloc[lo:j+1]);x=v.iloc[-1]
                val=(int(x.dir),float(x.close),float(v.close.ewm(span=50,adjust=False).mean().iloc[-1]))
        cache[k]=val;return val
    out={v:{} for v in VERSIONS}
    for t,(s,prior,direction) in events.items():
        out["A"][t]=(s,prior,direction)
        allowed={v:False for v in "BCDE"}
        if s is not None:
            sign=1 if s["side"]=="buy" else -1
            h1=closed(t,60);h4=closed(t,240)
            allowed["B"]=h1 is not None and h1[0]==-sign
            allowed["C"]=h4 is not None and h4[0]==-sign
            allowed["D"]=allowed["B"] and allowed["C"]
            allowed["E"]=h1 is not None and h4 is not None and sign*(h1[1]-h1[2])>0 and sign*(h4[1]-h4[2])>0
        for v in "BCDE":
            out[v][t]=(s if allowed[v] else None,prior,direction)
    assert all(len(x)==len(events) for x in out.values())
    return out
def main():
    ap=argparse.ArgumentParser();ap.add_argument("--data",type=Path,required=True);ap.add_argument("--out",type=Path,required=True);a=ap.parse_args();a.out.mkdir(parents=True,exist_ok=True)
    f,cov=load(a.data)
    p=a.data/"analysis/eth15m_fixed2r_resolution_compare/native_1m.csv.gz"
    meta=json.loads((a.data/"analysis/eth15m_fixed2r_native_1m_nov_dec/metadata.json").read_text())
    assert not meta["used_5s_data"] and hashlib.sha256(p.read_bytes()).hexdigest()==meta["native_sha256"]
    n=pd.read_csv(p);n.index=pd.to_datetime(n.time,unit="s",utc=True)
    old=f.loc[f.index.isin(n.index)]
    np.testing.assert_allclose(old[["time","open","high","low","close","volume"]].to_numpy(float),n.loc[old.index,["time","open","high","low","close","volume"]].to_numpy(float),rtol=0,atol=1e-8)
    f=pd.concat([f.loc[~f.index.isin(n.index)],n]).sort_index()
    assert not f.index.duplicated().any()
    print("HTF_NATIVE_DATA",len(f),flush=True)
    evs=filter_events(f,prepare(f))
    # Preserve previous annual date boundaries and standalone recent test.
    periods=[("2024",ts("2024-01-01"),ts("2025-01-01")),("2025",ts("2025-01-01"),ts("2026-01-01")),("2024_2025",ts("2024-01-01"),ts("2026-01-01")),("2026_partial",ts("2026-01-01"),ts("2026-11-18")),("Nov5_Dec6",ts("2026-11-05"),int(n.time.iloc[-1])+60)]
    # Fresh-wallet diagnostic for every available full calendar month
    # (2024 Feb has gaps; coverage shown, not silently dropped).
    months=pd.date_range("2024-02-01","2026-11-01",freq="MS",tz="UTC")
    periods.extend(("fresh_"+m.strftime("%Y-%m"),int(m.timestamp()),int((m+pd.offsets.MonthBegin(1)).timestamp())) for m in months)
    base=pd.read_csv(a.data/"analysis/eth15m_fixed2r_1m/summary.csv")
    recent=pd.read_csv(a.data/"analysis/eth15m_fixed2r_native_1m_nov_dec/summary.csv")
    recent["period"]="Nov5_Dec6";base=pd.concat([base,recent],ignore_index=True)
    summaries=[];monthly=[];trades=[];parity=0
    for name,start,end in periods:
        z=f[(f.time>=start)&(f.time<end)]
        if z.empty:continue
        first=int(z.time.iloc[0]);last=int(z.time.iloc[-1])
        baseline_count=sum(s is not None for t,(s,_,_) in evs["A"].items() if first<=t<=last)
        for ver,all_events in evs.items():
            ev={t:v for t,v in all_events.items() if first<=t<=last}
            signals=sum(v[0] is not None for v in ev.values())
            for offer in (True,False):
                for path in ("adverse_first","favorable_first"):
                    s,tr=replay(z,ev,3.,offer,path,"R",2.,False)
                    if ver=="A" and not name.startswith("fresh_"):
                        expected=base[(base.period==name)&(base.offer==offer)&(base.path==path)]
                        assert len(expected)==1,(name,offer,path)
                        e=expected.iloc[0]
                        for k in ("trades","wins","losses","net","fees","liquidations","max_closed_dd_pct","open_at_end"):
                            assert s[k]==e[k],(name,offer,path,k,s[k],e[k])
                        parity+=1
                    d=pd.DataFrame(tr)
                    positive=0
                    if len(d):
                        d["month"]=pd.to_datetime(d.exit_time,unit="s",utc=True).dt.strftime("%Y-%m")
                        for m,g in d.groupby("month"):
                            monthly.append(dict(period=name,version=ver,offer=offer,path=path,month=m,trades=len(g),wins=int((g.net>0).sum()),net=g.net.sum(),fees=g.fees.sum()))
                        positive=int((d.groupby("month").net.sum()>0).sum())
                        trades.extend(dict(x,period=name,version=ver) for x in d.to_dict("records"))
                    s.update(period=name,version=ver,filter=VERSIONS[ver],rows=len(z),missing_minutes=(end-start)//60-len(z),baseline_signals=baseline_count,eligible_signals=signals,filtered_signals=baseline_count-signals,positive_closed_months=positive,net_including_unrealized_proxy=round(s["net"]+s["open_unrealized"],4))
                    summaries.append(s)
                    if not name.startswith("fresh_"):print("HTF_RESULT",json.dumps(s,default=str),flush=True)
        print("HTF_PERIOD_DONE",name,flush=True)
    assert parity==20
    d=pd.DataFrame(summaries);d.to_csv(a.out/"summary.csv",index=False)
    pd.DataFrame(monthly).to_csv(a.out/"monthly.csv",index=False)
    pd.DataFrame(trades).to_csv(a.out/"trades.csv.gz",index=False,compression="gzip")
    fresh=d[d.period.str.startswith("fresh_")].copy()
    # Score complete-data calendar months separately; incomplete 2024
    # months remain in full CSV, including zero-trade periods.
    complete=fresh[fresh.missing_minutes==0]
    rows=[]
    for (v,offer,path),g in complete.groupby(["version","offer","path"]):
        r=dict(version=v,offer=bool(offer),path=path,months=len(g),positive_months=int((g.net_including_unrealized_proxy>0).sum()),negative_months=int((g.net_including_unrealized_proxy<0).sum()),zero_months=int((g.net_including_unrealized_proxy==0).sum()),net_sum_independent_wallets=round(g.net_including_unrealized_proxy.sum(),4),trades=int(g.trades.sum()),worst_month=round(g.net_including_unrealized_proxy.min(),4),worst_closed_dd_pct=g.max_closed_dd_pct.max(),liquidations=int(g.liquidations.sum()),months_with_open_end=int(g.open_at_end.sum()))
        rows.append(r);print("HTF_FRESH_MONTHS",json.dumps(r),flush=True)
    pd.DataFrame(rows).to_csv(a.out/"fresh_month_summary.csv",index=False)
    (a.out/"metadata.json").write_text(json.dumps(dict(data_commit=PIN,versions=VERSIONS,baseline_parity_cases=parity,native_1m_only=True,no_parameter_search=True,closed_htf_bars=True,missing_htf_reject=True,capital=100,margin_budget=10,leverage_ceiling=100,stop_atr=3,tp_R=2,fee_gst=.00059,entry_delay_s=60,funding="excluded",slippage=0,notes="Fresh months are independent wallets, not compounded performance. Mark-to-market proxy adds unrealized P&L before hypothetical exit fee. Annual 2026 ends Nov17 to match original; recent test separate overlapping interval. Missing months flagged; selection in-sample."),indent=2))
    (a.out/"RESEARCH_REPORT.md").write_text("# ETH Fixed 2R — predeclared HTF filters\n\nOriginal engine and exits unchanged, 20 original baseline parity checks. All entries replayed from scratch, not retrospective deletion of trades. Native 1m only. Missing HTF history rejects filtered entries. Fresh-wallet calendar-month test separates capital depletion from monthly performance; open end positions marked as unrealized, not actual exits. No funding, spread, slippage, actual mark or depth. No out-of-sample claim.\n\n"+d[~d.period.str.startswith("fresh_")].to_markdown(index=False)+"\n\n"+pd.DataFrame(rows).to_markdown(index=False)+"\n")
    print("HTF_COMPLETE",len(d),"baseline_parity",parity,flush=True)
if __name__=="__main__":main()
