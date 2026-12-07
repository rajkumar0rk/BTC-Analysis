"""Weekday-entry sensitivity of immediate EMA20 touch. Research only.
Saturday/Sunday in Asia/Kolkata; preserve all candles and exit events.
"""
import json
from pathlib import Path
import sys
import pandas as pd
import research_eth15m_fixed2r_ema_touch as base
from research_eth15m_fixed2r_htf_filters import filter_events as original_filter

def weekday(t):
    return pd.Timestamp(t,unit="s",tz="UTC").tz_convert("Asia/Kolkata").weekday()<5

def weekdays_only(f,events):
    # Keep original higher-timeframe indicator calculations unchanged.
    variants=original_filter(f,events)
    result={}
    for v,ev in variants.items():
        filtered={}
        blocked=0
        for t,(s,prior,direction) in ev.items():
            if s is not None and not weekday(t):
                blocked+=1
                s=None
            filtered[t]=(s,prior,direction)
        assert len(filtered)==len(ev)
        assert all(a[1:]==ev[t][1:] for t,a in filtered.items())
        assert all(s is None or weekday(t) for t,(s,_,_) in filtered.items())
        result[v]=filtered
        print("WEEKEND_ENTRIES_BLOCKED",v,blocked,flush=True)
    return result

if __name__=="__main__":
    base.filter_events=weekdays_only
    base.PIN="de81debfd204f2c4c214f54503b90be52745a5dc"
    base.main()
    out=Path(sys.argv[sys.argv.index("--out")+1])
    trades=pd.read_csv(out/"trades.csv.gz")
    assert all(weekday(int(t)) for t in trades.entry_time)
    meta=json.loads((out/"metadata.json").read_text())
    meta.update(entry_days="Monday-Friday",day_timezone="Asia/Kolkata",weekend_exit_policy="All exits remain active 24/7",weekend_candles_retained=True,weekend_entries_verified_zero=True)
    (out/"metadata.json").write_text(json.dumps(meta,indent=2))
    report=out/"RESEARCH_REPORT.md"
    report.write_text("# Weekday-only entry sensitivity (IST)\n\nNo entries Saturday/Sunday IST. All indicators include weekend candles; existing positions can exit on weekends. No bot changes.\n\n"+report.read_text())
    print("WEEKEND_ENTRY_AUDIT_PASSED",len(trades),flush=True)
