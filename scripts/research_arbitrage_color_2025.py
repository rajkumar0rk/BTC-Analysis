"""2025 two-venue BTC futures Color proxy. Not executable bid/ask or funding-adjusted P&L."""
import hashlib, io, json, pathlib, urllib.request, zipfile, time
import numpy as np
import pandas as pd

OUT=pathlib.Path('analysis/arbitrage_color_2025')
OUT.mkdir(parents=True,exist_ok=True)
ROOT=pathlib.Path('data/delta_india/BTCUSD/1m')
MONTHS=pd.period_range('2025-01','2025-12',freq='M').astype(str)
START=1735689600
END=1767225600
QTY=.005
manifest=json.loads((ROOT/'manifest.json').read_text())
mp={p['file']:p for p in manifest['partitions']}
def fetch(url):
    for i in range(3):
        try:
            with urllib.request.urlopen(urllib.request.Request(url,headers={'User-Agent':'BTC-Analysis-Research/1.0'}),timeout=90) as r: return r.read()
        except Exception:
            if i==2: raise
            time.sleep(2**i)
def paths(x):
    o,h,l,c=x.T
    low_first=(c>o)|((c==o)&((o-l)<=(h-o)))
    return np.column_stack((o,np.where(low_first,l,h),np.where(low_first,h,l),c)).ravel()
def check(df,label,expected):
    if not np.array_equal(df.time.to_numpy(),expected):
        raise ValueError(f'{label}: missing/duplicate/unsorted timestamps; no fills fabricated')
    x=df[['open','high','low','close']].to_numpy(float)
    if not np.isfinite(x).all() or (x<=0).any() or (x[:,1]<x.max(axis=1)).any() or (x[:,2]>x.min(axis=1)).any(): raise ValueError(label+' invalid OHLC')
    return paths(x)
def load():
    bs=[]; ds=[]; audit=[]
    for m in MONTHS:
        start=int(pd.Timestamp(m,tz='UTC').timestamp())
        end=int((pd.Timestamp(m,tz='UTC')+pd.offsets.MonthBegin()).timestamp())
        expected=np.arange(start,end,60)
        file=m+'.csv.gz'
        raw=(ROOT/file).read_bytes()
        dh=hashlib.sha256(raw).hexdigest()
        if dh!=mp[file]['sha256_gzip']: raise ValueError('Delta hash mismatch '+m)
        d=pd.read_csv(io.BytesIO(raw),compression='gzip')
        url=f'https://data.binance.vision/data/futures/um/monthly/klines/BTCUSDT/1m/BTCUSDT-1m-{m}.zip'
        zraw=fetch(url)
        zh=hashlib.sha256(zraw).hexdigest()
        published=fetch(url+'.CHECKSUM').decode().split()[0].lower()
        if zh!=published: raise ValueError('Binance checksum mismatch '+m)
        with zipfile.ZipFile(io.BytesIO(zraw)) as z:
            names=[n for n in z.namelist() if n.endswith('.csv')]
            if len(names)!=1: raise ValueError('invalid archive '+m)
            with z.open(names[0]) as f:
                b=pd.read_csv(f,header=None,usecols=[0,1,2,3,4],names=['time','open','high','low','close'],dtype=str)
        if not str(b.iloc[0,0]).isdigit(): b=b.iloc[1:]
        b=b.apply(pd.to_numeric,errors='raise')
        if (b.time%60000!=0).any(): raise ValueError('unexpected Binance timestamp unit '+m)
        b['time']=b.time.astype('int64')//1000
        ds.append(check(d,'Delta '+m,expected));bs.append(check(b,'Binance '+m,expected))
        audit.append(dict(month=m,rows=len(expected),delta_sha256=dh,binance_sha256=zh,binance_url=url))
        print('Verified',m,len(expected),flush=True)
    (OUT/'coverage.json').write_text(json.dumps(audit,indent=2))
    return np.concatenate(bs),np.concatenate(ds)

def trades(sp,entry,exit):
    entries=np.flatnonzero(abs(sp)>=entry)
    exits=[np.flatnonzero(sp<=exit),np.flatnonzero(sp>=-exit)]
    i=0; result=[]; end=len(sp)-1
    while i<end:
        k=np.searchsorted(entries,i)
        if k==len(entries): break
        a=int(entries[k])
        if a==end:break
        sign=1 if sp[a]>0 else -1
        x=exits[0 if sign==1 else 1]
        k=np.searchsorted(x,a+1); forced=k==len(x)
        b=end if forced else int(x[k])
        result.append((a,b,sign,forced))
        i=b+1
    return np.asarray(result,dtype=np.int64).reshape(-1,4)


def delta_only(B,D):
    """Binance signal only, all P&L from Delta; directional exposure, not arbitrage."""
    rows=[]; monthly=[]
    for model in ['color_proxy','confirmed_close_next_open']:
      if model=='color_proxy':
        signal=B-D
      else:
        signal=B[3::4]-D[3::4]
      for en in [100,200,300,400,500,750,1000]:
        for ex in [0,25,50,100,150,200,250]:
          if ex>=en: continue
          if model=='color_proxy':
            a,b,s,forced=trades(signal,en,ex).T
            secs=((b//4)-(a//4))*60+((b%4)-(a%4))*20
          else:
            # Signals from completed closes, fill next minute's open.
            # One position, do not reuse exit signal as entry; no missing candles.
            aa,bb,ss,ff=trades(signal,en,ex).T
            a=4*(aa+1); b=np.minimum(4*(bb+1),len(D)-1)
            s=ss; forced=ff
            secs=((b//4)-(a//4))*60+((b%4)-(a%4))*20
          gross=s*(D[b]-D[a])
          month=pd.to_datetime(START+(b//4)*60,unit='s',utc=True).strftime('%Y-%m')
          for mode,rate in [('maker',.0002),('taker',.0005)]:
            for scalper in [False,True]:
              waiver=scalper&(secs<1800)
              fee=1.18*rate*(D[a]+D[b]*(~waiver))
              for slip in [0,10,50,100]:
                net=(gross-fee-slip)*QTY
                m=pd.Series(net,index=month,dtype=float).groupby(level=0).sum().reindex(MONTHS,fill_value=0)
                eq=np.r_[0,np.cumsum(net)]
                win=net[net>0].sum(); loss=-net[net<0].sum()
                cfg=dict(model=model,entry=en,exit=ex,fee_mode=mode,assume_scalper=scalper,total_delta_slippage_points=slip)
                rows.append(dict(**cfg,trades=len(net),net_usd=net.sum(),gross_points=gross.sum(),net_points=net.sum()/QTY,win_rate_pct=100*(net>0).mean() if len(net) else None,profitable_months=int((m>0).sum()),max_closed_drawdown_usd=(np.maximum.accumulate(eq)-eq).max(),profit_factor=win/loss if loss else None,forced_year_end_exits=int(forced.sum())))
                monthly.extend(dict(**cfg,month=k,net_usd=v) for k,v in m.items())
    pd.DataFrame(rows).sort_values('net_usd',ascending=False).to_csv(OUT/'delta_only_summary.csv',index=False)
    pd.DataFrame(monthly).to_csv(OUT/'delta_only_monthly.csv',index=False)
    print('Delta-only research complete',len(rows),flush=True)

def main():
    B,D=load(); delta_only(B,D); sp=B-D; rows=[]; monthly=[]
    # Both markets use independent color paths with synthetic shared vertices at 0/20/40/60 sec.
    # Entry is detected/fills at a synthetic vertex, not proof of simultaneous quotes.
    for en in [100,200,300,400,500,750,1000]:
      for ex in [0,25,50,100,150,200,250]:
        if ex>=en:continue
        a,b,s,forced=trades(sp,en,ex).T
        gross=s*(sp[a]-sp[b])
        secs=((b//4)-(a//4))*60+((b%4)-(a%4))*20
        month=pd.to_datetime(START+(b//4)*60,unit='s',utc=True).strftime('%Y-%m')
        for mode,rate in [('maker',.0002),('taker',.0005)]:
          for scalper in [False,True]:
            waiver=scalper&(secs<1800)
            fee=rate*(B[a]+B[b]+1.18*(D[a]+D[b]*(~waiver)))
            for slip in [0,10,50,100]:
                net=(gross-fee-slip)*QTY
                m=pd.Series(net,index=month,dtype=float).groupby(level=0).sum().reindex(MONTHS,fill_value=0)
                eq=np.r_[0,np.cumsum(net)]
                win=net[net>0].sum();loss=-net[net<0].sum()
                cfg=dict(entry=en,exit=ex,fee_mode=mode,assume_scalper=scalper,total_slippage_points=slip)
                rows.append(dict(**cfg,trades=len(net),net_usd=net.sum(),net_points=net.sum()/QTY,gross_points=gross.sum(),win_rate_pct=100*(net>0).mean() if len(net) else None,profitable_months=int((m>0).sum()),max_closed_drawdown_usd=(np.maximum.accumulate(eq)-eq).max(),profit_factor=win/loss if loss else None,forced_year_end_exits=int(forced.sum())))
                monthly.extend(dict(**cfg,month=k,net_usd=v) for k,v in m.items())
    r=pd.DataFrame(rows).sort_values('net_usd',ascending=False)
    r.to_csv(OUT/'summary.csv',index=False)
    pd.DataFrame(monthly).to_csv(OUT/'monthly.csv',index=False)
    notes={'period':'2025 UTC','matched_minutes':len(B)//4,'qty_each_btc':QTY,'max_abs_synthetic_spread':float(abs(sp).max()),'configuration_count':len(r),'limitations':['synthetic simultaneous path vertices, not real executable quotes','maker fills and scalper eligibility assumed','fee schedule assumptions not historical verification','funding, liquidation, USD/USDT conversion and INR collateral excluded','closed-trade drawdown only','2025 research grid not out of sample']}
    (OUT/'method.json').write_text(json.dumps(notes,indent=2))
    print(json.dumps(notes),flush=True)
    print(r.head(15).to_string(index=False),flush=True)
if __name__=='__main__': main()
