from pathlib import Path
import pandas as pd
import numpy as np
import json
root=Path("audit-results")
fs=pd.concat([pd.read_csv(p) for p in root.rglob("features_*.csv")],ignore_index=True)
assert len(fs)==523
fs.to_csv(root/"all_features.csv",index=False)
spec={
"side":None,"body_aligned":None,"ema_slope_aligned":None,"prior_bar_same_side":None,"h1_ema_aligned":None,"h4_ema_aligned":None,"h1_stack_aligned":None,"h4_stack_aligned":None,"h1_slope_aligned":None,"h4_slope_aligned":None,"weekend":None,
"atr_pct":[0,.25,.5,.75,1.,100],"atr_ratio":[0,1.1,1.25,1.5,2.,100],"volume_ratio":[0,2.,3.,5.,1000],"body_pct":[0,25,50,75,101],"ema_reclaim_atr":[-100,.25,.5,1.,100],"entry_gap_pct":[-100,-.05,0,.05,100],"st_distance_atr":[-100,1.,2.,3.,100],"range_atr":[0,1.,1.5,2.,3.,100],"range_location":[-100,0,.25,.75,1.,100],"one_hour_ret":[-100,-.5,0,.5,100],"h1_adx":[0,20,25,40,100],"h4_adx":[0,20,25,40,100],"h1_er":[0,.2,.4,.6,1.01],"h4_er":[0,.2,.4,.6,1.01],"stop_distance_pct":[0,.5,1.,1.5,2.,100],"mark_basis_bps":[-10000,-5,-1,1,5,10000],"mfe_pct":[0,.0625,.125,.1875,.375,1.,100],"mae_pct":[0,.125,.25,.5,1.,100]}
allrows=[]
for feature,edges in spec.items():
    groups=fs[feature] if edges is None else pd.cut(fs[feature],edges,include_lowest=True).astype(str)
    for (label,group),g in fs.assign(bucket=groups).groupby(["label","bucket"],dropna=False,observed=True):
        allrows.append(dict(feature=feature,label=label,bucket=str(group),n=len(g),wins=int((g.net>0).sum()),losses=int((g.net<0).sum()),net=round(g.net.sum(),4),avg=round(g.net.mean(),4),loss_rate=round((g.net<0).mean(),4)))
r=pd.DataFrame(allrows);r.to_csv(root/"buckets.csv",index=False)
for feature in spec:
    print("BUCKETS",feature,r[r.feature==feature].drop(columns="feature").to_json(orient="records"),flush=True)
stats=[]
for (label,win),g in fs.assign(outcome=np.where(fs.net>0,"win","loss")).groupby(["label","outcome"]):
    stats.append(dict(label=label,outcome=win,n=len(g),**{k:round(float(g[k].median()),4) for k in ["atr_pct","atr_ratio","volume_ratio","body_pct","ema_reclaim_atr","range_atr","h1_adx","h4_adx","h1_er","h4_er","mfe_pct","mae_pct","stop_distance_pct","entry_gap_pct"]}))
print("OUTCOME_MEDIANS",json.dumps(stats),flush=True)
print("NOVEMBER_LOSSES",fs[(fs.label=="November")&(fs.net<0)].to_json(orient="records"),flush=True)
