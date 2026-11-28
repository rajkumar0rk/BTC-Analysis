"""Check preregistered OI Expansion prospective results. Never enables live trading."""
import argparse,datetime as dt,json,math
from pathlib import Path
PLAN=Path(__file__).parent/'fixtures'/'oi_expansion_live_readiness.json'
def evaluate(summary,plan):
    forward=plan['forward'];g=forward['research_gate']
    expected=[forward['start_utc'],forward['end_utc']]
    if summary.get('window')!=expected:raise ValueError('not the pre-registered prospective window')
    if summary.get('signal_minutes')!=5:raise ValueError('wrong signal window')
    start=dt.datetime.fromisoformat(expected[0])+dt.timedelta(hours=5,minutes=30)
    dates=[(start+dt.timedelta(days=i)).date().isoformat() for i in range(forward['days'])]
    coverage=summary['evaluations_by_day']
    coverage_ok=set(coverage)==set(dates) and all(coverage[d]>=5760*g['min_daily_sampling_fraction'] for d in dates)
    rows=[r for r in summary['results'] if r['strategy']=='OI_EXPANSION']
    results=[]
    for s in forward['scenarios']:
        matches=[r for r in rows if all(r.get(k)==v for k,v in s.items())]
        if len(matches)!=1:raise ValueError('missing or duplicate scenario '+str(s))
        r=matches[0]
        if (r['signal_minutes'],r['hold_hours'],r['rr'])!=(5,4,3):raise ValueError('frozen configuration mismatch')
        n=r['closed_trades'];pf=r['pf']
        checks={'coverage':coverage_ok,'sample':n>=g['min_closed_trades_each_scenario'],'net_positive':r['closed_net_usd']>g['min_net_usd_exclusive'],'pf':pf is not None and math.isfinite(pf) and pf>=g['min_pf_each_scenario'],'drawdown':r['observed_dd_pct']<=g['max_observed_dd_pct'],'gap_fraction':n>0 and r['gap_recovery_exits']/n<=g['max_gap_exit_fraction'],'unresolved':r['unresolved']==0 and r['complete_pnl'],'funding_proxy':r['missing_funding_adverse_cap_events']==0}
        results.append({'scenario':s,'checks':checks,'passed':all(checks.values()),'closed_trades':n,'net_usd':r['closed_net_usd'],'pf':pf,'drawdown_pct':r['observed_dd_pct'],'daily_closed_net':r['daily_closed_net']})
    return {'candidate':plan['id'],'prospective_research_gate':'PASS' if all(r['passed'] for r in results) else 'NOT_PASSED','live_status':'LOCKED_PENDING_INDEPENDENT_AUDIT_AND_DEMO_RECONCILIATION','results':results}
def main():
    ap=argparse.ArgumentParser();ap.add_argument('summary',type=Path);a=ap.parse_args()
    report=evaluate(json.loads(a.summary.read_text()),json.loads(PLAN.read_text()))
    print(json.dumps(report,indent=2))
    raise SystemExit(0 if report['prospective_research_gate']=='PASS' else 1)
if __name__=='__main__':main()
