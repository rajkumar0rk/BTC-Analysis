from pathlib import Path
import pandas as pd
import json
root=Path("frozen-results")
df=pd.concat([pd.read_csv(p) for p in root.rglob("summary_*.csv")],ignore_index=True)
df.to_csv(root/"all_results.csv",index=False)
v=df[df.year==2024].copy()
agg=v.groupby(["id","variant"],as_index=False).agg(net_sum=("net","sum"),segments=("segment","nunique"),positive_segments=("net",lambda s:int((s>0).sum())),trades=("trades","sum"),max_segment_dd=("dd","max"),balance_skips=("balance_skips","sum"),liq=("liq","sum"))
agg.to_csv(root/"validation_2024_aggregate.csv",index=False)
print("FROZEN_2024",agg[agg.variant=="frozen"].to_json(orient="records"),flush=True)
print("FROZEN_2024_SEGMENTS",v[v.variant=="frozen"].to_json(orient="records"),flush=True)
print("SENSITIVITY_2024",agg[agg.variant!="frozen"].to_json(orient="records"),flush=True)
print("SENSITIVITY_PRIOR",df[(df.year!=2024)&(df.variant!="frozen")][["year","id","variant","net","pf","dd","trades","profitable_months","liq","balance_skips"]].to_json(orient="records"),flush=True)
