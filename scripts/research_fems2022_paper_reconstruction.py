"""FEMS paper reconstruction, BTC only. Not an exact replication."""
from pathlib import Path
import numpy as np
import pandas as pd
import json, hashlib
ROOT=Path("data/delta_india")
OUT=Path("analysis/fems2022_paper_reconstruction")
FEE=.00059
def load_2024(sym):
    import hashlib
    source=ROOT/sym/"2024_verified_archive"
    manifest=json.loads((source/"manifest.json").read_text())
    assert manifest["synthetic_rows"]==0
    pieces=[]
    for meta in manifest["months"]:
        if meta["series"]!="trade_1m":continue
        p=source/"trade_1m"/(meta["month"]+".csv.gz")
        assert hashlib.sha256(p.read_bytes()).hexdigest()==meta["sha256"]
        d=pd.read_csv(p)
        assert len(d)==meta["observed"]
        pieces.append(d)
    raw=pd.concat(pieces,ignore_index=True)
    raw.index=pd.to_datetime(raw.time,unit="s",utc=True).astype("datetime64[ns, UTC]")
    assert raw.index.is_unique and raw.index.is_monotonic_increasing
    parts=[]
    for m in range(1,13):
        key=f"2024-{m:02d}"
        a=pd.Timestamp(key+"-01",tz="UTC");b=a+pd.offsets.MonthBegin()
        expected=pd.date_range(a,b,freq="min",inclusive="left").astype("datetime64[ns, UTC]")
        d=raw.loc[(raw.index>=a)&(raw.index<b)]
        p=ROOT/"2024_recovery_candidates"/sym/key/"trade_1m.csv.gz"
        if p.exists():
            meta=next(x for x in json.loads((p.parent/"manifest.json").read_text())["series"] if x["series"]=="trade_1m")
            assert hashlib.sha256(p.read_bytes()).hexdigest()==meta["sha256"]
            q=pd.read_csv(p)
            q.index=pd.to_datetime(q.time,unit="s",utc=True).astype("datetime64[ns, UTC]")
            if np.array_equal(q.index.asi8,expected.asi8):d=q
        d=d[["open","high","low","close"]]
        if not np.array_equal(d.index.asi8,expected.asi8) or not np.isfinite(d.to_numpy()).all() or (d.low<=0).any() or (d.high<d[["open","close"]].max(axis=1)).any() or (d.low>d[["open","close"]].min(axis=1)).any():
            print("SKIP incomplete/invalid",sym,key, "observed",len(d),"expected",len(expected),flush=True);continue
        print("ACCEPT",sym,key,len(d),flush=True)
        parts.append(d)
    if not parts:raise RuntimeError("No complete months")
    return pd.concat(parts)

def load_2025():
    root=ROOT/"BTCUSD"/"1m"
    manifest=json.loads((root/"manifest.json").read_text())
    parts=[]
    for m in manifest["partitions"]:
        if not m["file"].startswith("2025-"):continue
        p=root/m["file"]
        assert hashlib.sha256(p.read_bytes()).hexdigest()==m["sha256_gzip"]
        d=pd.read_csv(p);d.index=pd.to_datetime(d.time,unit="s",utc=True).astype("datetime64[ns, UTC]")
        expected=pd.date_range(m["utc_start"],m["utc_end_exclusive"],freq="min",inclusive="left").astype("datetime64[ns, UTC]")
        if not np.array_equal(d.index.asi8,expected.asi8):raise ValueError("incomplete 2025 "+str(p))
        parts.append(d[["open","high","low","close"]])
    assert len(parts)==12
    return pd.concat(parts)
def forecasts(close):
    # Fixed architecture from paper; chronological expanding fit every 90 days,
    # only observed past closes; scaling fitted only on training prefix.
    import torch
    torch.manual_seed(42);torch.set_num_threads(1)
    values=close.to_numpy(dtype=np.float32)
    pred=np.full(len(values),np.nan)
    model=None
    for i in range(90,len(values)):
        if model is None or (i-90)%90==0:
            history=values[:i];mu=history.mean();sd=max(history.std(),1.)
            z=(history-mu)/sd
            X=torch.tensor(np.stack([z[j-20:j] for j in range(20,len(z))]))[:,:,None]
            Y=torch.tensor(z[20:])[:,None]
            model=torch.nn.LSTM(1,128,8,batch_first=True)
            head=torch.nn.Linear(128,1)
            opt=torch.optim.Adam(list(model.parameters())+list(head.parameters()),lr=.001)
            for epoch in range(10):
                for j in range(0,len(X),32):
                    opt.zero_grad();loss=((head(model(X[j:j+32])[0][:,-1,:])-Y[j:j+32])**2).mean();loss.backward();opt.step()
        with torch.no_grad():
            x=torch.tensor((values[i-19:i+1]-mu)/sd)[None,:,None]
            pred[i]=head(model(x)[0][:,-1,:]).item()*sd+mu
    return pd.Series(pred,index=close.index)
def run(d, use_lstm):
    bars=d.resample("D").agg({"open":"first","high":"max","low":"min","close":"last"})
    assert (d.close.resample("D").count()==1440).all()
    c=bars.close;delta=c.diff()
    gain=delta.clip(lower=0).rolling(14).sum();loss=(-delta.clip(upper=0)).rolling(14).sum()
    rsi=100*gain/(gain+loss).replace(0,np.nan)
    lo=bars.low.rolling(9).min();hi=bars.high.rolling(9).max()
    rsv=100*(c-lo)/(hi-lo).replace(0,np.nan)
    k=rsv.ewm(alpha=1/3,adjust=False).mean();q=k.ewm(alpha=1/3,adjust=False).mean()
    up=(k>q)&(k.shift()<=q.shift());down=(k<q)&(k.shift()>=q.shift())
    slope=c.pct_change(5);change=c.pct_change()
    pred=forecasts(c) if use_lstm else pd.Series(np.nan,index=c.index)
    cash=1000.;qty=0.;basis=0.;trades=[];curve=[];buys=0
    for i in range(1,len(bars)):
        t=bars.index[i];prior=bars.index[i-1];price=float(bars.open.iloc[i])
        reason=None
        # Daily decisions at prior close; execute next minute open.
        if qty and down.iloc[i-1] and not (-.016<=change.iloc[i-1]<0 and slope.iloc[i-1]>0):
            reason="KD bearish"
        elif qty and rsi.iloc[i-1]>70 and k.iloc[i-1]<q.iloc[i-1]:
            reason="RSI overbought and bearish KD"
        if reason:
            proceeds=qty*price*(1-FEE);pnl=proceeds-basis;cash+=proceeds
            trades.append(dict(exit=str(t),reason=reason,pnl=pnl));qty=0.;basis=0.
        # Proxy: positive 5-day slope, bullish crossover or tolerated pullback
        # with bullish KD; RSI abnormal range evaluated directionally.
        eligible=(slope.iloc[i-1]>0 and (up.iloc[i-1] or (-.016<=change.iloc[i-1]<0 and k.iloc[i-1]>q.iloc[i-1])) and rsi.iloc[i-1]<=70)
        if use_lstm:eligible=eligible and pred.iloc[i-1]>c.iloc[i-1]
        if eligible and not reason:
            equity=cash+qty*price
            # Deterministic liquidity-based sizing proxy, no leverage.
            fraction=cash/equity if equity>0 else 0
            spend=min(cash,max(0.,cash*(1-fraction+.1)))
            if spend>=5:
                qty+=spend/(price*(1+FEE));basis+=spend;cash-=spend;buys+=1
        if qty:
            # 20% net return on cumulative acquisition cost.
            target=1.2*basis/(qty*(1-FEE))
            day=d.loc[t:t+pd.Timedelta(days=1)-pd.Timedelta(minutes=1)]
            hits=day[day.high>=target]
            if len(hits):
                h=hits.iloc[0];fill=max(target,float(h.open))
                proceeds=qty*fill*(1-FEE);pnl=proceeds-basis;cash+=proceeds
                trades.append(dict(exit=str(hits.index[0]),reason="20% target",pnl=pnl));qty=0.;basis=0.
        curve.append((t,cash+qty*float(c.iloc[i])*(1-FEE)))
    e=pd.Series(dict(curve));monthly=e.groupby(e.index.strftime("%Y-%m")).last()
    returns=monthly.pct_change();returns.iloc[0]=monthly.iloc[0]/1000-1
    tr=pd.DataFrame(trades,columns=["exit","reason","pnl"])
    peak=np.maximum.accumulate(np.r_[1000,e.to_numpy()])[1:]
    return dict(final_equity=float(e.iloc[-1]),net_pct=100*(float(e.iloc[-1])/1000-1),buys=buys,closed_positions=len(tr),max_daily_dd_pct=float(np.max(1-e.to_numpy()/peak)*100),positive_months=int((returns>0).sum()),negative_months=int((returns<0).sum()),months=len(returns)),returns,tr
def main():
    OUT.mkdir(parents=True,exist_ok=True)
    d=pd.concat([load_2024("BTCUSD"),load_2025()])
    assert d.index.is_unique and (d.index.to_series().diff().iloc[1:]==pd.Timedelta(minutes=1)).all()
    rows=[];months=[]
    for use in (False,True):
        name="indicator_proxy" if not use else "lstm_confirmation_proxy"
        s,m,t=run(d,use);rows.append(dict(variant=name,**s))
        months.extend(dict(variant=name,month=k,net_pct=100*v) for k,v in m.items())
        t.to_csv(OUT/(name+"_trades.csv"),index=False)
    pd.DataFrame(rows).to_csv(OUT/"summary.csv",index=False)
    pd.DataFrame(months).to_csv(OUT/"monthly.csv",index=False)
    (OUT/"README.md").write_text("BTC-only, daily, long-only, 1000 USD cash, 20% net target, 1.6% pullback tolerance, KD/RSI and liquidity sizing. Reconstruction NOT exact: KD9, RSI14, 5-day positive slope proxy, deterministic sizing cash*(1-cash/equity+0.1) capped at cash, explicit RSI/KD precedence, LSTM confirmation as hard gate with 90-day initial training and refits, 10 epochs and batch 32 (unspecified paper details). Also indicator-only ablation. 1x cash-backed perpetual approximation; fees 0.059% each side. No verified funding settlements, slippage, mark risk or historical scalper waiver; daily mark-to-trade equity and daily drawdown, not tick drawdown. Target checked on 1m high after next-open decision; single price threshold so Color ordering immaterial. Open holdings marked net of estimated exit fee. No 2026. No parameter optimization.\n")
    print(rows)
if __name__=="__main__":main()
