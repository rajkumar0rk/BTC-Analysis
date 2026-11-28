"""Select all gap-free segments by coverage alone, before running any candidate."""
import os, subprocess, sys
from pathlib import Path
import pandas as pd
import numpy as np
root=Path("data/delta_india/2024_recovery_candidates/ETHUSD")
def stamps(name):
    vals=[]
    for p in sorted(root.glob("2024-*/"+name)):
        x=pd.read_csv(p)
        if len(x):vals.append(pd.to_numeric(x.time).astype("int64").to_numpy())
    return np.unique(np.concatenate(vals))
a=stamps("trade_1m.csv.gz");b=stamps("mark_1m.csv.gz")
common=np.intersect1d(a,b)
splits=np.split(common,np.where(np.diff(common)!=60)[0]+1)
endcap=int(pd.Timestamp("2025-01-01",tz="Asia/Kolkata").timestamp())
segs=[]
for s in splits:
    if not len(s):continue
    # 12 days warmup, start rounded up to 15-minute boundary for original signal clock.
    start=((int(s[0])+12*86400+899)//900)*900
    end=min(int(s[-1])+60,endcap)
    if end-start<7*86400:continue
    segs.append(dict(segment=f"S{len(segs)+1:02}",start=pd.Timestamp(start,unit="s",tz="UTC").isoformat(),end=pd.Timestamp(end,unit="s",tz="UTC").isoformat(),days=(end-start)/86400))
assert segs,"No qualifying 2024 coverage"
out=Path("frozen_output");out.mkdir(exist_ok=True)
pd.DataFrame(segs).to_csv(out/"coverage_2024.csv",index=False)
print("SEGMENTS",segs,"total_days",sum(x["days"] for x in segs),flush=True)
for x in segs:
    env=dict(os.environ,REPLAY_YEAR="2024",SEGMENT_ID=x["segment"],SEGMENT_START=x["start"],SEGMENT_END=x["end"])
    subprocess.run([sys.executable,str(Path(__file__).parent/"frozen_validate.py")],env=env,check=True)
