"""Compare the four frozen BTC RSI profiles on identical 2026 coverage; no tuning."""
import json,math
from pathlib import Path
from datetime import datetime
import numpy as np
import research_rsi_swing_best_frozen_2026 as data
import research_rsi14_entry_exit_diagnostics as r
import research_rsi_swing_quality_combinations as frozen
from research_rsi14_depth_stability import q,checks
OUT=Path("scratch/btc_rsi_abcd_frozen_2026")
def run():
    checks();OUT.mkdir(parents=True,exist_ok=True)
    q.candles=data.candles
    bars,signals,snapshots,extra,rec=data.load()
    ind=q.indicators(bars,snapshots);atr=ind[-1];ST=np.full(len(atr),np.nan);LINE=ST.copy();avg=ST.copy()
    for k in range(20,len(atr)):avg[k]=np.mean(atr[k-20:k])
    for minute,v in extra.items():
        if minute%15==0:
            if v[1] is not None:ST[minute//15]=v[1]
            if v[2] is not None:LINE[minute//15]=v[2]
    setups=q.setup_rows(bars,signals,snapshots,extra)
    results={}
    for name,base,idea in (("A","80-retest-invalidation","baseline"),("B","80-chandelier","baseline"),("C","80-retest-invalidation","continuation-exit"),("D",None,None)):
        if name=="D":
            ts=frozen.replay(bars,ind,frozen.build(bars,ind,signals,snapshots,extra),data.START,data.END,(False,False,False,True,True,True),ST,LINE,snapshots)
        else:
            ts=r.replay(bars,ind,setups,data.START,data.END,base,idea,snapshots,extra,avg,ST,LINE,None,None)
        assert all(data.EVAL<=int(datetime.fromisoformat(t["entry_utc"]).timestamp())<data.END for t in ts)
        s=data.summarize(ts);st=data.summarize(ts,50)
        if name!="C":
            assert math.isclose(s["net"],{"A":7221.28426,"B":7709.41642,"D":10661.23388}[name],abs_tol=1e-5),(name,s["net"])
        s["stress_net"]=st["net"];s["stress_months"]=st["profitable_months"]
        results[name]=dict(summary=s,trades=ts)
        print("COMPARE",json.dumps(dict(version=name,**s),allow_nan=False))
    (OUT/"all_results.json").write_text(json.dumps(results,allow_nan=False,separators=(",",":")))
if __name__=="__main__":run()
