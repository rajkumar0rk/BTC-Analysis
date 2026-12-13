"""Frozen Strategy 4D: public option candle proxy, NOT observed BBO.
No trading endpoints, credentials, leverage, or optimization.
All timestamps are UTC; month boundaries are IST.
"""
import argparse, calendar, csv, json, math, time
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError
import numpy as np
import pandas as pd

API="https://api.india.delta.exchange"
MIN=60
DAY=86400
FEE_RATE=.0001
CAP=.035
GST=1.18
SPREAD_LIMIT=.03
BUDGET=50.
STARTING=100.
MAX_HOLD=240*MIN
MAX_DELAY=90
CACHE=Path("scratch/options-4d-cache")

def get(path, params):
    query=urlencode({k:v for k,v in params.items() if v is not None})
    url=API+path+"?"+query
    for attempt in range(5):
        try:
            with urlopen(Request(url,headers={"Accept":"application/json","User-Agent":"BTC-Analysis-research/1.0"}),timeout=30) as res:
                payload=json.load(res)
            if payload.get("success") is not True or not isinstance(payload.get("result"),list):
                raise RuntimeError("Unsuccessful Delta response: "+path)
            return payload
        except (HTTPError,URLError,TimeoutError) as e:
            if attempt==4 or isinstance(e,HTTPError) and e.code not in (429,500,502,503,504): raise
            time.sleep(2**attempt)

def cached(key, fn):
    p=CACHE/(key+".json")
    if p.is_file(): return json.loads(p.read_text())
    result=fn()
    p.parent.mkdir(parents=True,exist_ok=True)
    tmp=p.with_suffix(".tmp")
    tmp.write_text(json.dumps(result,allow_nan=False))
    tmp.replace(p)
    return result

def candles(symbol,start,end,res):
    def fetch():
        return get("/v2/history/candles",{"symbol":symbol,"start":start,"end":end,"resolution":res})["result"]
    rows=cached(f"candles/{res}/{symbol}/{start}-{end}",fetch)
    by_time={}
    for row in rows:
        t=int(row["time"])
        if start<=t<end:
            if t in by_time and by_time[t]!=row: raise ValueError("Conflicting candle duplicate")
            by_time[t]=row
    return [by_time[t] for t in sorted(by_time)]

def epoch(s):
    return int(pd.Timestamp(s).timestamp())

def month_bounds(month):
    a=pd.Timestamp(month+"-01",tz="Asia/Kolkata")
    return int(a.timestamp()),int((a+pd.offsets.MonthBegin(1)).timestamp())

def underlying(start,end):
    lo=(start-7*DAY)//DAY*DAY
    hi=((end+MAX_HOLD+2*MIN)//DAY+1)*DAY
    rows=[]
    for d in range(lo,hi,DAY):
        rows.extend(candles("BTCUSD",d,d+DAY,"5m"))
    df=pd.DataFrame(rows)
    if df.empty: raise RuntimeError("No BTCUSD candles")
    df["t"]=df["time"].astype("int64")+300
    df=df.set_index("t").sort_index()
    df=df.loc[(df.index>lo)&(df.index<=hi),["open","high","low","close","volume"]].astype(float)
    expected=np.arange(lo+300,hi+1,300)
    if not np.array_equal(df.index.to_numpy(),expected): raise RuntimeError("Missing or duplicate underlying bars: cannot certify full month")
    if not np.isfinite(df.to_numpy()).all() or (df[["open","high","low","close"]]<=0).any().any() or (df.volume<0).any(): raise ValueError("Invalid OHLCV")
    if ((df.high<df[["open","close","low"]].max(axis=1))|(df.low>df[["open","close","high"]].min(axis=1))).any(): raise ValueError("Invalid OHLC bounds")
    return df

def smooth(s,n,alpha):
    x=s.to_numpy(float)
    y=np.full(len(x),np.nan)
    if len(x)>=n:
        y[n-1]=x[:n].mean()
        for i in range(n,len(x)): y[i]=alpha*x[i]+(1-alpha)*y[i-1]
    return pd.Series(y,index=s.index)

def bos(high,low,close):
    # Strict unique 3-left/3-right pivots; confirm at p+3 only.
    bull=np.zeros(len(close),bool); bear=bull.copy()
    high_level=low_level=None
    high_broken=low_broken=False
    for i in range(len(close)):
        if i>=6:
            p=i-3
            others=[j for j in range(i-6,i+1) if j!=p]
            if all(high[p]>high[j] for j in others):
                high_level=high[p]; high_broken=False
            if all(low[p]<low[j] for j in others):
                low_level=low[p]; low_broken=False
        if high_level is not None and not high_broken and close[i]>high_level*1.001:
            bull[i]=True; high_broken=True
        if low_level is not None and not low_broken and close[i]<low_level*.999:
            bear[i]=True; low_broken=True
    return bull,bear

def signals(df):
    c=df.close
    for n in (9,20,50,200): df[f"e{n}"]=smooth(c,n,2/(n+1))
    prev=c.shift(1)
    tr=pd.concat([df.high-df.low,(df.high-prev).abs(),(df.low-prev).abs()],axis=1).max(axis=1)
    df["atr"]=smooth(tr,14,1/14)
    session=pd.to_datetime(df.index,unit="s",utc=True).tz_convert("Asia/Kolkata").date
    # End-labelled candles belong to the session in which they opened.
    session=pd.to_datetime(df.index-300,unit="s",utc=True).tz_convert("Asia/Kolkata").date
    vol=df.volume
    df["vwap"]=(((df.high+df.low+c)/3*vol).groupby(session).cumsum()/vol.groupby(session).cumsum().replace(0,np.nan))
    df["vr"]=vol/vol.shift(1).rolling(20).mean().replace(0,np.nan)
    b,s=bos(df.high.to_numpy(),df.low.to_numpy(),c.to_numpy())
    df["bull_bos"]=b; df["bear_bos"]=s
    df["enter"]=(df.e9>df.e20*1.001)&(df.e20>df.e50*1.002)&(df.e50>df.e200)&(df.e200>df.e200.shift())&(c>df.e200*1.0025)&(c>df.vwap)&(df.vr>=1.5)&(df.atr>df.atr.shift())&df.bull_bos
    def cross(a,b): return (a<b)&(a.shift()>=b.shift())
    df["exit"]=cross(df.e9,df.e20)|cross(c,df.vwap)|df.bear_bos|cross(df.e50,df.e200)
    return df

def products(day):
    def fetch():
        rows=[]; after=None; cursors=set()
        while True:
            res=get("/v2/products",{"contract_types":"call_options","states":"upcoming,live,expired,settled","expiry":day,"underlying_asset_symbols":"BTC","page_size":100,"after":after})
            rows.extend(res["result"])
            after=(res.get("meta") or {}).get("after")
            if not after or not res["result"]: break
            if after in cursors: raise RuntimeError("Product pagination repeated")
            cursors.add(after)
        return rows
    return cached("products/"+day,fetch)

def choose(t,spot):
    # Deterministic ATM on nearest eligible expiry, lower strike breaks ties.
    opts={}
    for d in pd.date_range(pd.Timestamp(t,unit="s",tz="UTC").normalize(),pd.Timestamp(t+3*DAY,unit="s",tz="UTC").normalize()):
        for p in products(d.date().isoformat()):
            if p.get("contract_type")!="call_options" or (p.get("underlying_asset") or {}).get("symbol")!="BTC": continue
            try:
                launch=epoch(p.get("launch_time") or p["created_at"])
                expiry=epoch(p["settlement_time"])
                strike=float(p["strike_price"]); cv=float(p["contract_value"]); tick=float(p["tick_size"])
                sym=str(p["symbol"])
            except (KeyError,ValueError,TypeError): continue
            if launch<=t and .5*DAY<=expiry-t<=3*DAY and min(strike,cv,tick)>0:
                opts[sym]=(expiry,strike,cv,tick,sym)
    return min(opts.values(),key=lambda p:(p[0],abs(p[1]-spot),p[1],p[4])) if opts else None

def fee(spot,premium,n,cv):
    return min(spot*n*cv*FEE_RATE,premium*n*cv*CAP)*GST

def quote(mid,tick,spread):
    bid=max(tick,math.floor(mid*(1-spread/2)/tick+1e-9)*tick)
    ask=max(bid+tick,math.ceil(mid*(1+spread/2)/tick-1e-9)*tick)
    return bid,ask

def option_rows(sym,t):
    rows=[]
    lo=t//DAY*DAY; hi=(t+MAX_HOLD+2*MAX_DELAY)//DAY*DAY
    for d in range(lo,hi+DAY,DAY):
        rows.extend(candles(sym,d,d+DAY,"1m"))
    result=[]
    for r in rows:
        qt=int(r["time"])+60; price=float(r["close"])
        if qt>t and qt<=t+MAX_HOLD+2*MAX_DELAY and math.isfinite(price) and price>0 and float(r.get("volume") or 0)>0:
            result.append((qt,price))
    return sorted(result)

def replay(df,start,end,spread):
    cash=STARTING; peak_cash=cash; dd=0.; free_at=start
    trades=[]; rejected={}; unresolved=None
    entries=df.index[(df.index>=start)&(df.index<end)&df.enter].tolist()
    exits=df.index[df.exit].to_numpy()
    def reject(reason): rejected[reason]=rejected.get(reason,0)+1
    def spot_at(t): return float(df.close.iloc[df.index.searchsorted(t,side="right")-1])
    for t in entries:
        if t<=free_at and free_at!=start: reject("position_open"); continue
        spot=spot_at(t); p=choose(t,spot)
        if p is None: reject("no_eligible_metadata"); continue
        expiry,strike,cv,tick,sym=p
        rows=option_rows(sym,t)
        first=next(((qt,mid) for qt,mid in rows if qt<=t+MAX_DELAY),None)
        if first is None: reject("no_entry_candle_within_90s"); continue
        et,mid=first; bid,ask=quote(mid,tick,spread)
        if (ask-bid)/((ask+bid)/2)>SPREAD_LIMIT: reject("spread"); continue
        n=min(math.floor(BUDGET/(ask*cv)),math.floor(cash/(ask*cv+fee(spot_at(et),ask,1,cv))))
        if n<1: reject("insufficient_cash"); continue
        entry_fee=fee(spot_at(et),ask,n,cv)
        eidx=exits.searchsorted(et,side="right")
        signal_exit=int(exits[eidx]) if eidx<len(exits) else 2**62
        deadline=min(et+MAX_HOLD,signal_exit)
        best=0.; done=None
        last_q=et; max_gap=0
        for qt,mid in rows:
            if qt<=et: continue
            if qt>=expiry or qt>deadline+MAX_DELAY: break
            max_gap=max(max_gap,qt-last_q); last_q=qt
            b,_=quote(mid,tick,spread)
            ret=(b/ask-1)*100
            best=max(best,ret)
            reason=None
            if ret<=-15: reason="stop"
            elif best>=20 and ret<=best-10: reason="trailing"
            elif qt>signal_exit: reason="condition"
            elif qt>=et+MAX_HOLD: reason="timeout"
            if reason: done=(qt,b,reason); break
        if done is None:
            unresolved={"signal":t,"entry":et,"symbol":sym,"exit_deadline":deadline,"reason":"no eligible exit candle"}
            break
        xt,b,reason=done
        exit_fee=fee(spot_at(xt),b,n,cv)
        gross=(b-ask)*n*cv; net=gross-entry_fee-exit_fee
        cash+=net; peak_cash=max(peak_cash,cash); dd=max(dd,(peak_cash-cash)/peak_cash*100)
        free_at=xt
        trades.append(dict(signal=t,entry=et,exit=xt,symbol=sym,strike=strike,quantity=n,contract_value=cv,entry_ask=ask,exit_bid=b,gross=gross,fees=entry_fee+exit_fee,net=net,reason=reason,max_quote_sample_gap_seconds=max_gap,balance=cash))
    wins=[x["net"] for x in trades if x["net"]>0]; losses=[x["net"] for x in trades if x["net"]<0]
    valid=unresolved is None and rejected.get("no_eligible_metadata",0)==0
    return dict(fidelity="LOW_FIDELITY_SYNTHETIC_SPREAD", complete=valid, unresolved=unresolved, signal_count=len(entries), rejected=rejected, trades=len(trades), wins=len(wins), losses=len(losses), gross=sum(x["gross"] for x in trades),fees=sum(x["fees"] for x in trades),net=cash-STARTING if valid else None, closed_trade_net_partial=cash-STARTING, ending_cash=cash if valid else None, realized_drawdown_percent=dd, win_rate_percent=100*len(wins)/len(trades) if trades else None, profit_factor=sum(wins)/-sum(losses) if losses else None, net_without_largest_win=(cash-STARTING-max(wins,default=0)) if valid else None),trades

def self_test():
    x=pd.Series([1.,2.,3.,4.]); assert smooth(x,3,.5).iloc[2]==2
    assert smooth(x,3,.5).iloc[3]==3
    assert abs(fee(80000,100,1,.001)-.0035*1.18)<1e-12
    h=np.array([1,2,3,10,3,2,1,11,12],float)
    b,_=bos(h,h-1,h)
    assert not b[:7].any() and b[7] and not b[8]
    assert quote(100,1,.02)==(99,101)
    assert month_bounds("2026-01")[1]-month_bounds("2026-01")[0]==31*DAY

def main():
    ap=argparse.ArgumentParser(); ap.add_argument("--month"); ap.add_argument("--output",type=Path); ap.add_argument("--self-test",action="store_true")
    a=ap.parse_args(); self_test()
    if a.self_test: print("Self-tests passed"); return
    if not a.month or not a.output: ap.error("month and output required")
    start,end=month_bounds(a.month); a.output.mkdir(parents=True,exist_ok=True)
    df=signals(underlying(start,end))
    df.loc[(df.index>=start)&(df.index<end)&df.enter].to_csv(a.output/"signals.csv")
    for spread in (.01,.02,.03):
        summary,trades=replay(df,start,end,spread)
        summary.update(month=a.month,synthetic_spread_percent=spread*100,initial_cash=STARTING,budget=BUDGET,quote_source="completed positive-volume public option trade candles; not observed BBO",execution="synthetic tick-rounded ask/bid; one-minute observations; no actual depth; fee spot proxy is last completed BTCUSD 5m close; independent monthly account")
        name=str(int(spread*100))
        (a.output/f"summary-{name}.json").write_text(json.dumps(summary,indent=2,allow_nan=False)+"\n")
        pd.DataFrame(trades).to_csv(a.output/f"trades-{name}.csv",index=False)
        print(json.dumps(summary,allow_nan=False),flush=True)

if __name__=="__main__": main()
