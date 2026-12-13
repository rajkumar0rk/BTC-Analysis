#!/usr/bin/env python3
from pathlib import Path
import json, numpy as np, pandas as pd
from ta.trend import EMAIndicator, ADXIndicator
from ta.volatility import AverageTrueRange

DATA=Path('data/delta_india/BTCUSD/1m'); OUT=Path('analysis/btc_orb_vwap_ema_adx_scalper')
TZ='Asia/Kolkata'; FEE=.0005*1.18; SLIP=5.; QTY=.005; START=100.; DAILY_STOP=.03

def load():
    fs=sorted(DATA.glob('20??-??.csv.gz')); xs=[]
    for p in fs:
        x=pd.read_csv(p,compression='gzip'); x['time']=pd.to_numeric(x.time).astype('int64')
        for c in ['open','high','low','close','volume']: x[c]=pd.to_numeric(x[c])
        xs.append(x[['time','open','high','low','close','volume']])
    d=pd.concat(xs).sort_values('time').drop_duplicates('time'); d.index=pd.to_datetime(d.time,unit='s',utc=True)
    return d,[p.name for p in fs]

def bars(d):
    b=d[['open','high','low','close','volume']].resample('3min',closed='left',label='right').agg({'open':'first','high':'max','low':'min','close':'last','volume':'sum'})
    b['n']=d.close.resample('3min',closed='left',label='right').count(); b=b[b.n==3].copy()
    b['ema9']=EMAIndicator(b.close,9).ema_indicator(); b['ema21']=EMAIndicator(b.close,21).ema_indicator()
    adx=ADXIndicator(b.high,b.low,b.close,14); b['adx']=adx.adx(); b['pdi']=adx.adx_pos(); b['mdi']=adx.adx_neg()
    b['atr']=AverageTrueRange(b.high,b.low,b.close,14).average_true_range(); b['vsma']=b.volume.rolling(20).mean()
    loc=b.index.tz_convert(TZ); b['day']=[str(x.date()) for x in loc]; m=np.array([x.hour*60+x.minute for x in loc])
    b['orb']=(m>555)&(m<=570); b['trade']=(m>570)&(m<=915)
    tp=(b.high+b.low+b.close)/3; b['vwap']=np.nan; elig=(m>555)&(m<=930)
    for _,ii in b[elig].groupby('day').groups.items():
        ii=pd.Index(ii); b.loc[ii,'vwap']=((tp.loc[ii]*b.loc[ii,'volume']).cumsum()/b.loc[ii,'volume'].cumsum().replace(0,np.nan)).to_numpy()
    o=b[b.orb].groupby('day').agg(oh=('high','max'),ol=('low','min'),ob=('close','size')); b=b.join(o,on='day'); b['ready']=b.ob.eq(5)&(~b.orb)
    return b

def run(d,b):
    idx=d.index; hi=d.high.to_numpy(float); lo=d.low.to_numpy(float); op=d.open.to_numpy(float); rows=[]
    prev=b.close.shift(1); last_exit=-1; cooldown=pd.Timestamp.min.tz_localize('UTC'); eq=START; day0={}; dayp={}
    for ts,r in b.iterrows():
        if not (r.trade and r.ready) or ts<=cooldown or not np.isfinite(r.vsma) or r.vsma<=0 or r.adx<20: continue
        k=int(idx.searchsorted(ts))
        if k>=len(idx) or idx[k]!=ts or k<=last_exit: continue
        if r.day not in day0: day0[r.day]=START; dayp[r.day]=0.
        if dayp[r.day]<=-DAILY_STOP*day0[r.day]: continue
        vok=r.volume>1.2*r.vsma
        long=vok and r.ema9>r.ema21 and r.close>r.vwap and r.pdi>r.mdi and prev.loc[ts]<=r.oh and r.close>r.oh
        short=vok and r.ema9<r.ema21 and r.close<r.vwap and r.mdi>r.pdi and prev.loc[ts]>=r.ol and r.close<r.ol
        if not (long or short): continue
        s=1 if long else -1; stop=r.close-s*r.atr; target=r.close+s*1.5*r.atr
        eod=pd.Timestamp(f'{r.day} 15:15',tz=TZ).tz_convert('UTC'); end=min(len(idx)-1,int(idx.searchsorted(eod)))
        j=end; px=float(op[end]); why='eod'
        for q in range(k,end+1):
            sh=lo[q]<=stop if s>0 else hi[q]>=stop; th=hi[q]>=target if s>0 else lo[q]<=target
            if sh: j=q; px=float(stop); why='stop'; break
            if th: j=q; px=float(target); why='target'; break
        ent=float(op[k]); fin=ent+s*SLIP; fout=px-s*SLIP; gross=s*(fout-fin); fee=FEE*(fin+fout); net=gross-fee; pnl=net*QTY
        eq+=pnl; dayp[r.day]+=pnl; last_exit=j; cooldown=idx[j]+pd.Timedelta(minutes=9)
        rows.append(dict(signal_utc=str(ts),entry_utc=str(idx[k]),exit_utc=str(idx[j]),ist_date=r.day,side='LONG' if s>0 else 'SHORT',reason=why,adx=round(r.adx,2),volume_ratio=round(r.volume/r.vsma,3),atr=round(r.atr,2),gross_pts=round(gross,3),fee_pts=round(fee,3),net_pts=round(net,3),pnl_usd=round(pnl,6),equity_usd=round(eq,6)))
    return pd.DataFrame(rows),eq

def main():
    OUT.mkdir(parents=True,exist_ok=True); d,fs=load(); b=bars(d); t,eq=run(d,b)
    if len(t):
        v=t.net_pts.to_numpy(float); wins=v[v>0]; losses=v[v<0]; e=np.r_[0,np.cumsum(t.pnl_usd)]; dd=float(np.max(np.maximum.accumulate(e)-e))
        dt=pd.to_datetime(t.entry_utc,utc=True).dt.tz_convert(TZ); t['month']=dt.dt.to_period('M').astype(str); t['year']=dt.dt.year
        monthly=t.groupby('month').agg(trades=('net_pts','size'),win_pct=('net_pts',lambda x:100*(x>0).mean()),net_pts=('net_pts','sum'),pnl_usd=('pnl_usd','sum')).reset_index()
        yearly=t.groupby('year').agg(trades=('net_pts','size'),win_pct=('net_pts',lambda x:100*(x>0).mean()),net_pts=('net_pts','sum'),pnl_usd=('pnl_usd','sum')).reset_index()
        s=dict(trades=len(t),wins=int((v>0).sum()),win_pct=round(100*(v>0).mean(),2),profit_factor=round(wins.sum()/-losses.sum(),3) if len(losses) else None,total_net_pts=round(v.sum(),3),avg_net_pts=round(v.mean(),3),max_drawdown_usd=round(dd,6),starting_equity_usd=START,ending_equity_usd=round(eq,6),return_pct=round(100*(eq/START-1),3),long_trades=int((t.side=='LONG').sum()),short_trades=int((t.side=='SHORT').sum()),targets=int((t.reason=='target').sum()),stops=int((t.reason=='stop').sum()),eod=int((t.reason=='eod').sum()))
    else:
        monthly=pd.DataFrame(); yearly=pd.DataFrame(); s=dict(trades=0,starting_equity_usd=START,ending_equity_usd=eq,return_pct=0.)
    q=dict(source='Delta Exchange India BTCUSD 1m',files=fs,candles_1m=len(d),bars_3m=len(b),first_utc=str(d.index.min()),last_utc=str(d.index.max()),rules='IST ORB 09:15-09:30; 3m EMA9/21 + session VWAP + ADX14>=20 + volume>1.2x SMA20; ATR14 stop; 1.5R target; 3-bar cooldown',execution='next real 1m open, stop-first same-minute ambiguity',costs='0.059% per side incl GST + 5 points adverse slippage/side',account='USD 100, 0.005 BTC fixed quantity, 3% daily realized-loss gate',limitations=['BTC is 24/7; IST ORB is an adaptation','OHLCV lacks bid/ask, tick sequence, impact, funding and liquidation','session VWAP is OHLCV typical-price approximation'])
    t.to_csv(OUT/'trades.csv',index=False); monthly.to_csv(OUT/'monthly.csv',index=False); yearly.to_csv(OUT/'yearly.csv',index=False)
    (OUT/'summary.json').write_text(json.dumps(s,indent=2)+'\n'); (OUT/'quality.json').write_text(json.dumps(q,indent=2)+'\n')
    (OUT/'REPORT.md').write_text('# BTC ORB + VWAP + EMA + ADX scalper\n\n## Overall\n\n'+json.dumps(s,indent=2)+'\n\n## Yearly\n\n'+(yearly.to_markdown(index=False) if len(yearly) else 'No trades')+'\n\n## Monthly\n\n'+(monthly.to_markdown(index=False) if len(monthly) else 'No trades')+'\n')
    print('BTC_ORB_SCALPER_DONE'); print(json.dumps(s,indent=2)); print('YEARLY'); print(yearly.to_string(index=False)); print('MONTHLY'); print(monthly.to_string(index=False))
if __name__=='__main__': main()
