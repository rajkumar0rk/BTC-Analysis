from pathlib import Path
import pandas as pd
import json
root=Path("scenario-results")
a=pd.read_csv(next(root.rglob("summary_2025.csv")))
b=pd.read_csv(next(root.rglob("summary_2026.csv")))
j=a.merge(b,on="id",suffixes=("_2025","_2026"),validate="one_to_one")
assert len(j)==len(a)==len(b)
j["months_positive"]=j.profitable_months_2025+j.profitable_months_2026
j=j.sort_values(["profitable_months_2025","pf_2025","net_2025"],ascending=False)
j.to_csv(root/"joined.csv",index=False)
cols=["id","net_2025","net_2026","pf_2025","pf_2026","dd_2025","dd_2026","profitable_months_2025","profitable_months_2026","trades_2025","trades_2026","balance_skips_2025","balance_skips_2026","months_positive"]
train=j[(j.net_2025>0)&(j.pf_2025>1)&(j.balance_skips_2025==0)&(j.liq_2025==0)&(j.trades_2025>=30)]
both=train[(train.net_2026>0)&(train.pf_2026>1)&(train.balance_skips_2026==0)&(train.liq_2026==0)&(train.trades_2026>=30)]
print("SCENARIO_COUNTS",json.dumps(dict(total=len(j),positive_2025=int((j.net_2025>0).sum()),positive_2026=int((j.net_2026>0).sum()),positive_both=int(((j.net_2025>0)&(j.net_2026>0)).sum()),train_qualified=len(train),both_qualified=len(both))),flush=True)
print("TRAIN_TOP",j[cols].head(15).to_json(orient="records"),flush=True)
print("BOTH_QUALIFIED",both[cols].head(20).to_json(orient="records"),flush=True)
print("ENTRY_ONLY",j[(j.time_stop_2025==0)&(j.risk_budget_2025==0)][cols].to_json(orient="records"),flush=True)
print("TIME_AND_RISK_ONLY",j[j.filter_2025=="baseline"][cols].to_json(orient="records"),flush=True)
print("BEST_MONTHS_EXPLORATORY",j.sort_values(["months_positive","net_2025"],ascending=False)[cols].head(15).to_json(orient="records"),flush=True)
