from pathlib import Path
import pandas as pd
import json
root=Path("grid-results")
a=pd.read_csv(next(root.rglob("summary_2025.csv")))
b=pd.read_csv(next(root.rglob("summary_2026.csv")))
j=a.merge(b,on="id",suffixes=("_2025","_2026"),validate="one_to_one")
assert len(j)==len(a)==len(b)
j=j.sort_values(["profitable_months_2025","pf_2025","net_2025"],ascending=False)
j.to_csv(root/"joined.csv",index=False)
cols=["id","mode_2025","activation_2025","distance_or_lock_2025","atr_stop_2025","max_stop_pct_2025","net_2025","net_2026","pf_2025","pf_2026","dd_2025","dd_2026","profitable_months_2025","profitable_months_2026","trades_2025","trades_2026","balance_skips_2025","balance_skips_2026"]
qualified=j[(j.net_2025>0)&(j.pf_2025>1)&(j.balance_skips_2025==0)&(j.liq_2025==0)]
both=qualified[(qualified.net_2026>0)&(qualified.pf_2026>1)&(qualified.balance_skips_2026==0)&(qualified.liq_2026==0)]
print("GRID_COUNTS",json.dumps(dict(total=len(j),train_qualified=len(qualified),both_positive=len(both))),flush=True)
print("TRAIN_RANKED_TOP",qualified[cols].head(20).to_json(orient="records"),flush=True)
print("TRAIN_RANKED_ALL_TOP",j[cols].head(10).to_json(orient="records"),flush=True)
print("BOTH_POSITIVE_TRAIN_ORDER",both[cols].head(20).to_json(orient="records"),flush=True)
