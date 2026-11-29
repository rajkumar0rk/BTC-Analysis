import pathlib, json
import numpy as np
import pandas as pd
from sklearn.preprocessing import StandardScaler
from sklearn.decomposition import PCA
from sklearn.linear_model import LogisticRegression
from sklearn.neural_network import MLPClassifier
from sklearn.metrics import accuracy_score

ROOT=pathlib.Path("data/delta_india")
OUT=pathlib.Path("stanford_ml_results")
OUT.mkdir(exist_ok=True)
def load(path, month):
    d=pd.read_csv(path)
    d.columns=d.columns.str.lower()
    col=next(c for c in ("timestamp","time","datetime","date","open_time","ts") if c in d)
    t=pd.to_numeric(d[col],errors="coerce")
    if t.notna().all():
        unit="ms" if t.abs().median()>1e11 else "s"
        t=pd.to_datetime(t,unit=unit,utc=True)
    else: t=pd.to_datetime(d[col],utc=True)
    tz="UTC" if month.startswith("2025") else "Asia/Kolkata"
    d.index=pd.DatetimeIndex(t).tz_convert(tz)
    d=d.sort_index()
    start=pd.Timestamp(month,tz=tz)
    end=start+pd.offsets.MonthBegin(1)
    expected=pd.date_range(start,end,freq="min",inclusive="left")
    if len(d.index)!=len(expected) or not (d.index==expected).all():
        print("SKIP incomplete",path,len(d),len(expected),flush=True)
        return None
    d.index=d.index.tz_convert("Asia/Kolkata")
    d=d[["open","high","low","close","volume"]].astype(float)
    if not np.isfinite(d.to_numpy()).all() or (d[["open","high","low","close"]]<=0).any().any(): raise ValueError(path)
    return d
def features(d):
    c=d.close; v=d.volume; f={}
    for n in (1,2,5,10,20,40,80):
        a=c.rolling(n).mean()
        f[f"H{n}"]=d.high.rolling(n).max()/c
        f[f"L{n}"]=d.low.rolling(n).min()/c
        f[f"A{n}"]=a/c
        f[f"V{n}"]=v.rolling(n).sum()
        f[f"P{n}"]=(c.diff()>0).rolling(n).mean()
        f[f"AC{n}"]=(c.diff().diff()>0).rolling(n).mean()
        f[f"R{n}"]=c.shift(n)/c
        f[f"WAP{n}"]=a.shift(n)/a
        f[f"AP{n}"]=a.shift(n)/c
        f[f"VR{n}"]=v.shift(n)/v.replace(0,np.nan)
    return pd.DataFrame(f,index=d.index).replace([np.inf,-np.inf],np.nan)
def dataset(parts,h):
    out=[]
    for d in parts:
        f=features(d)
        f["entry"]=d.open.shift(-1)
        f["exit"]=d.open.shift(-1-h)
        f["labelret"]=d.close.shift(-h)/d.close-1
        f=f.iloc[160:-h-1].copy()
        f=f.dropna(subset=["entry","exit","labelret"])
        out.append(f)
    return pd.concat(out)
def replay(test,pred,h,fee,asset,model):
    rows=[]; next_time=None; equity=100.; peak=100.; dd=0.
    # Fixed $100 notional (10x isolated on $10 margin); no compounding.
    for i in np.flatnonzero(pred):
        t=test.index[i]+pd.Timedelta(minutes=1)
        if next_time is not None and t<next_time: continue
        r=test.exit.iloc[i]/test.entry.iloc[i]-1
        net=100*(r-fee*(1+test.exit.iloc[i]/test.entry.iloc[i])) if equity>=10 else 0
        if equity<10: break
        equity+=net; peak=max(peak,equity); dd=max(dd,peak-equity)
        next_time=t+pd.Timedelta(minutes=h)
        rows.append((t.isoformat(),next_time.isoformat(),net))
    ledger=pd.DataFrame(rows,columns=["entry_time","exit_time","pnl"])
    ledger.to_csv(OUT/f"{asset}_{model}_{h}_{fee}.csv",index=False)
    p=ledger.pnl
    monthly=ledger.groupby(ledger.exit_time.str[:7]).pnl.sum().to_dict() if len(ledger) else {}
    monthly={str(m):float(monthly.get(str(m),0)) for m in pd.period_range("2025-01","2025-12",freq="M")}
    loss=-p[p<0].sum()
    return dict(asset=asset,model=model,horizon=h,fee_per_side=fee,trades=len(p),net=float(p.sum()),win_rate=float((p>0).mean()) if len(p) else None,pf=float(p[p>0].sum()/loss) if loss else None,closed_trade_dd=dd,profitable_months=sum(x>0 for x in monthly.values()),monthly=monthly)
def main():
    results=[]
    for asset in ("BTCUSD","ETHUSD"):
        parts={2024:[],2025:[]}
        for year in parts:
            for m in range(1,13):
                month=f"{year}-{m:02}"
                if year==2025: path=ROOT/asset/"1m"/f"{month}.csv.gz"
                elif asset=="BTCUSD": path=ROOT/asset/"2024_verified_archive/trade_1m"/f"{month}.csv.gz"
                else: path=ROOT/"2024_recovery_candidates"/asset/month/"trade_1m.csv.gz"
                if path.exists():
                    d=load(path,month)
                    if d is not None: parts[year].append(d)
        if not all(parts.values()): raise ValueError(f"No complete months for {asset}")
        print(asset,{k:[str(d.index[0]) for d in v] for k,v in parts.items()},flush=True)
        for h in (5,10,20):
            train,test=[dataset(parts[y],h) for y in (2024,2025)]
            cols=[c for c in train if c not in ("entry","exit","labelret")]
            a=train[cols]; b=test[cols]
            lo=a.quantile(.0005); hi=a.quantile(.9995); med=a.median().fillna(0)
            a=a.clip(lo,hi,axis=1).fillna(med); b=b.clip(lo,hi,axis=1).fillna(med)
            sc=StandardScaler(); x=sc.fit_transform(a); z=sc.transform(b)
            y=(train.labelret>0).astype(int); w=np.abs(train.labelret.to_numpy()); w=w/max(w.mean(),1e-12)
            reduced=[i for i,c in enumerate(cols) if not c.startswith(("WAP","VR","R"))]
            pca=PCA(n_components=20,random_state=42); xp=pca.fit_transform(x[:,reduced]); zp=pca.transform(z[:,reduced])
            for name,est,xx,zz in [
                ("logistic",LogisticRegression(max_iter=300),x,z),
                ("pca_logistic",LogisticRegression(max_iter=300),xp,zp),
                ("pca_nn",MLPClassifier(hidden_layer_sizes=(10,),activation="relu",alpha=1e-5,max_iter=30,batch_size=3500,random_state=42),xp,zp)]:
                est.fit(xx,y,sample_weight=w)
                pred=est.predict(zz).astype(bool)
                for fee in (0.,.00059):
                    row=replay(test,pred,h,fee,asset,name)
                    row["weighted_accuracy"]=float(accuracy_score(test.labelret>0,pred,sample_weight=test.labelret.abs()))
                    results.append(row)
                (OUT/"summary.json").write_text(json.dumps(results,indent=2,allow_nan=False))
                print(asset,h,name,results[-1]["net"],flush=True)
if __name__=="__main__": main()
