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


def audit_delta(B,D):
    # Fixed prior winner and original rules; no new threshold selection.
    base=ROOT.parent/'institutional/history'
    def native(kind,step,cols):
        frames=[pd.read_csv(base/kind/(m+'.csv.gz'),usecols=['time']+cols) for m in MONTHS]
        df=pd.concat(frames,ignore_index=True)
        if not np.array_equal(df.time.to_numpy(),np.arange(START,END,step)): raise ValueError(kind+' alignment')
        if not np.isfinite(df[cols].to_numpy(float)).all():raise ValueError(kind+' invalid')
        return df
    mark=native('mark_1m',60,['open','high','low','close'])
    fr=native('funding_1h',3600,['close']).close.to_numpy(float)/100
    mn=len(mark)
    # Prior completed hourly rate, not a confirmed settlement. Use mark open as notional proxy.
    prev=np.repeat(np.r_[np.nan,fr[:-1]],60)
    ts=START+np.arange(mn)*60
    switch=int(pd.Timestamp('2025-09-08T12:00:00Z').timestamp())
    weight=np.where(ts<switch,1/480,(ts%28800==0).astype(float))
    funding=prev*mark.open.to_numpy()*QTY*weight
    funding[weight==0]=0
    hi=mark.high.to_numpy();lo=mark.low.to_numpy()
    data=[]; ledgers=[]
    for en,ex in [(100,0),(100,25)]:
      for model in ['color_proxy','confirmed_close_next_open']:
        if model=='color_proxy':
            a,b,s,forced=trades(B-D,en,ex).T
        else:
            aa,bb,s,forced=trades(B[3::4]-D[3::4],en,ex).T
            a=4*(aa+1); b=np.minimum(4*(bb+1),len(D)-1)
        # Mark highs/lows of entry and exit minutes are included as conservative bounds;
        # possible breach is not a confirmed liquidation event.
        gross=s*(D[b]-D[a])*QTY
        adverse=np.array([max(0, D[i]-lo[i//4:j//4+1].min() if k==1 else hi[i//4:j//4+1].max()-D[i]) for i,j,k in zip(a,b,s)])
        worstmark=np.where(s==1,D[a]-adverse,D[a]+adverse)
        # Funding interior minute boundaries; entry/exit at boundaries uncertain.
        fund=np.array([-k*np.sum(funding[i//4+1:j//4]) for i,j,k in zip(a,b,s)])
        # Separate boundary exposure count (not included in cash flow approximation).
        ambiguous=np.array([int(weight[i//4]>0)+int(weight[j//4]>0 and j//4!=i//4) for i,j in zip(a,b)])
        secs=((b//4)-(a//4))*60+((b%4)-(a%4))*20
        for i,j,k,g,f,adv,amb in zip(a,b,s,gross,fund,adverse,ambiguous):
            ledgers.append(dict(model=model,entry=en,exit=ex,entry_minute=START+int(i//4)*60,exit_minute=START+int(j//4)*60,direction=int(k),entry_price=D[i],exit_price=D[j],gross_usd=g,funding_proxy_usd=f,max_adverse_mark_points_bound=adv,funding_boundary_uncertainties=amb))
        for mode,rate in [('maker',.0002),('taker',.0005)]:
          for offer in ['none','15m_all_year_assumption','30m_after_oct10_assumption']:
            cutoff=int(pd.Timestamp('2025-10-10T00:00:00Z').timestamp())
            duration=np.where(START+(a//4)*60>=cutoff,1800,900) if offer=='30m_after_oct10_assumption' else 900
            waiver=(offer!='none')&(secs<duration)
            fee=1.18*rate*(D[a]+D[b]*(~waiver))*QTY
            for slip in [0,10,50,100]:
              net=gross-fee-slip*QTY
              adj=net+fund
              eq=np.r_[0,np.cumsum(net)]
              month=pd.to_datetime(START+(b//4)*60,unit='s',utc=True).strftime('%Y-%m')
              monthly=pd.Series(net,index=month).groupby(level=0).sum().reindex(MONTHS,fill_value=0)
              row=dict(model=model,entry=en,exit=ex,fee_mode=mode,offer=offer,slippage_points=slip,trades=len(a),net_before_funding_usd=net.sum(),funding_proxy_usd=fund.sum(),net_after_funding_proxy_usd=adj.sum(),funding_missing_trades=int(np.isnan(fund).sum()),funding_boundary_uncertainties=int(ambiguous.sum()),profitable_months=int((monthly>0).sum()),closed_dd_usd=(np.maximum.accumulate(eq)-eq).max(),max_single_trade_adverse_mark_usd=adverse.max()*QTY)
              for lev in [5,10,20,25,50,100]:
                # Standalone isolated margin, fixed 0.25% maintenance stress, excludes liquidation fees/funding and wallet constraints.
                equity=D[a]*QTY/lev-adverse*QTY-1.18*rate*D[a]*QTY
                row[f'possible_breach_{lev}x']=int((equity<=worstmark*QTY*.0025).sum())
                row[f'max_initial_margin_{lev}x']=float((D[a]*QTY/lev+1.18*rate*D[a]*QTY).max())
              data.append(row)
    pd.DataFrame(data).to_csv(OUT/'delta_audit_summary.csv',index=False)
    pd.DataFrame(ledgers).to_csv(OUT/'delta_audit_ledger.csv',index=False)
    (OUT/'delta_audit_method.json').write_text(json.dumps({'funding':'prior hour observed rate divided by 100; before 2025-09-08 12:00 UTC minute pro-rata /480, after 8h snapshots, mark notional proxy; entry/exit minute funding excluded and boundary uncertainty counted, not actual cash flow','margin':'mark full entry/exit minute bounds, standalone isolated 0.25% MMR assumed; no wallet, fees on liquidation, funding impact or verified historical tier profile; counts potential breaches not confirmed liquidation','maker':'assumed, no queue or actual fills','scalper':'none as baseline, 15m and documented Oct10 announcement 30m scenarios are assumptions, not actual historical eligibility','selection':'only 100/0 and 100/25 fixed prior candidates; 2025 is not OOS'},indent=2))
    print('Delta audit complete',len(data),flush=True)

def main():
    B,D=load(); audit_delta(B,D); delta_only(B,D); sp=B-D; rows=[]; monthly=[]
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
