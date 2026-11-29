"""Round 21: fixed-entry, executable exit-horizon audit of immutable R19 ledgers.
No entry re-selection, no extra entries after earlier exits. Counterfactual exit
paths only, not a new portfolio strategy. Same fills, fees, funding and gap
recovery as R19. Shorter horizons predefined for descriptive measurement.
"""
import argparse,collections,json,math
from pathlib import Path
import verified_replay_cache as cache
from research_order_flow_v2 import NS,FEE,LOT,files,stamp,day,walk
from research_order_flow_v12_frozen_validation import public_data,INTERVAL,CAP
from research_order_flow_v19_frozen_reversal import SCENARIOS

HORIZONS=(60,300,900,1800,2700,3600)
CHECKPOINTS=(300,900,1800)
class Exit:
    def __init__(self,r,sc,h):
        self.r=r;self.lat=sc[0]*1000000;self.slip=sc[1];self.depth=sc[2];self.h=h
        self.d=r['side'];self.ep=r['entry'];self.et=r['entry_ns']
        self.fund=0.;self.next_funding=(self.et//INTERVAL+1)*INTERVAL
        self.gap=False;self.pending=None;self.result=None;self.missing=0
    def boundary(self):
        if self.result is None:self.gap=True;self.pending=None
    def step(self,t,b,a,settlements):
        if self.result is not None:return
        mid=(b[0][0]+a[0][0])/2
        while self.next_funding<=t:
            v=settlements.get(self.next_funding)
            if v is None:self.fund-=LOT*max(mid,self.ep)*CAP;self.missing+=1
            else:rate,index=v;self.fund-=self.d*LOT*index*rate
            self.next_funding+=INTERVAL
        if self.gap and self.pending is None:self.pending=(t+self.lat,'gap_recovery')
        if self.pending and t>=self.pending[0]:
            _,why=self.pending;self.pending=None
            p=walk(b if self.d==1 else a,-self.d*self.slip,self.depth)
            if p is None:self.pending=(t+self.lat,why)
            else:
                gross=self.d*(p-self.ep)*LOT;fee=(p+self.ep)*LOT*FEE
                self.result=dict(entry_ns=self.et,exit_ns=t,side=self.d,reason=why,exit=p,gross=gross,fee=fee,funding=self.fund,net=gross-fee+self.fund,missing_funding=self.missing)
                return
        if self.pending is None and t>=self.et+self.h*NS:
            self.pending=(self.et+self.h*NS+self.lat,'timeout')
def metrics(rows):
    n=len(rows);gp=sum(max(0,r['net']) for r in rows);gl=-sum(min(0,r['net']) for r in rows)
    return dict(n=n,net=sum(r['net'] for r in rows),gross=sum(r['gross'] for r in rows),fees=sum(r['fee'] for r in rows),funding=sum(r['funding'] for r in rows),wins=sum(r['net']>0 for r in rows),losses=sum(r['net']<0 for r in rows),pf=gp/gl if gl else None,mean_net=(gp-gl)/n if n else None,gap_exits=sum(r['reason']=='gap_recovery' for r in rows),daily=dict(collections.Counter())) | {'daily':{d:sum(r['net'] for r in rows if day(r['exit_ns'])==d) for d in sorted({day(r['exit_ns']) for r in rows})}}
def audit(archive,cache_path,ledger_dir,lo,hi):
    paths=[files(archive,v,lo,hi) for v in ('delta','delta_backup','delta_rest')]
    _,_,settlements,_=public_data(paths[0],paths[1],lo,hi)
    original=[json.loads((ledger_dir/f'ledger-{i}.json').read_text()) for i in range(3)]
    for rs in original:
        assert all(a['exit_ns']<=b['entry_ns'] for a,b in zip(rs,rs[1:]))
        assert all(lo<=r['entry_ns']<r['exit_ns']<hi for r in rs)
    cursor=[0]*3;active=[[] for _ in SCENARIOS];results=[collections.defaultdict(list) for _ in SCENARIOS]
    stats=collections.Counter();last=None
    def boundary():
        for exits in active:
            for x in exits:x.boundary()
    for t,k,m in cache.events(cache_path,*paths,lo,hi,stats):
        if k=='boundary':boundary();last=None;continue
        if k!='book':continue
        if last is not None and t-last>5*NS:boundary();stats['book_silences']+=1
        last=t;b,a=m.levels()
        for i,sc in enumerate(SCENARIOS):
            for x in active[i]:
                x.step(t,b,a,settlements)
                if x.result is not None:results[i][x.h].append(x.result)
            active[i]=[x for x in active[i] if x.result is None]
            if cursor[i]>=len(original[i]):continue
            r=original[i][cursor[i]]
            if t<r['entry_ns']:continue
            assert t==r['entry_ns'],('missing original entry quote',i,t,r['entry_ns'])
            assert not active[i],('overlapping original entry',i,t)
            px=walk(a if r['side']==1 else b,r['side']*sc[1],sc[2])
            assert px is not None and math.isclose(px,r['entry'],abs_tol=1e-9,rel_tol=0)
            cursor[i]+=1;active[i]=[Exit(r,sc,h) for h in HORIZONS]
    assert cursor==list(map(len,original))
    assert not any(active), 'unresolved fixed-entry exit'
    reports=[]
    for i,sc in enumerate(SCENARIOS):
        base=original[i];n=len(base)
        for h in HORIZONS:assert len(results[i][h])==n
        for r,x in zip(base,results[i][3600]):
            for k in ('entry_ns','exit_ns','side','reason'):assert r[k]==x[k],(i,k,r[k],x[k])
            for k in ('exit','gross','fee','funding','net'):assert math.isclose(r[k],x[k],abs_tol=1e-9,rel_tol=0),(i,k,r[k],x[k])
        curves=[]
        for h in HORIZONS:
            rows=results[i][h]
            assert all(r['entry_ns']==x['entry_ns'] for r,x in zip(base,rows))
            curves.append(dict(horizon_seconds=h,**metrics(rows),missing_funding=sum(x['missing_funding'] for x in rows)))
        checkpoints=[]
        for h in CHECKPOINTS:
            # At checkpoint only examine trades still observable at the scheduled timeout.
            # Gap-recovery exits are separately reported; no post-gap quote imputation.
            groups=collections.defaultdict(list)
            for x,r in zip(results[i][h],base):
                key='gap_before_checkpoint' if x['reason']!='timeout' else 'net_positive' if x['net']>0 else 'net_nonpositive'
                groups[key].append((x,r))
            for key,pairs in sorted(groups.items()):
                checkpoints.append(dict(horizon_seconds=h,checkpoint_group=key,n=len(pairs),checkpoint_net=sum(x['net'] for x,r in pairs),final_net=sum(r['net'] for x,r in pairs),final_wins=sum(r['net']>0 for x,r in pairs),mean_remaining_pnl=sum(r['net']-x['net'] for x,r in pairs)/len(pairs)))
        reports.append(dict(latency_ms=sc[0],baseline_exact_match=True,original_trades=n,curves=curves,checkpoints=checkpoints))
    return dict(stats=dict(stats),results=reports,scope='fixed original entries; no replacement trades; gap exits modeled; original 60-minute ledger exactly reconciled')
def main():
    p=argparse.ArgumentParser()
    for k in ('archive','cache','output','ledger'):p.add_argument('--'+k,type=Path,required=True)
    for k in ('start','end'):p.add_argument('--'+k,required=True)
    a=p.parse_args();out=audit(a.archive,a.cache,a.ledger,stamp(a.start),stamp(a.end))
    out['window']=[a.start,a.end];a.output.mkdir(parents=True,exist_ok=True)
    (a.output/'summary.json').write_text(json.dumps(out,indent=2))
if __name__=='__main__':main()
