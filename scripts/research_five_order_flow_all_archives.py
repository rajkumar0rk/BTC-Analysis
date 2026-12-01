"""Five-strategy public-event replay over sealed BTC/ETH archives.
Existing rules retained. One contract per instrument. R2 absorption/OBI:
predeclared original 5-minute hold, zero persistence configuration.
No parameter selection. Incomplete P&L and missing funding remain explicit.
"""
import argparse, datetime as dt, json, os, shutil, subprocess, sys
from pathlib import Path

def run():
    p=argparse.ArgumentParser()
    p.add_argument('--asset',choices=('BTC','ETH'),required=True)
    for k in ('archive','output','cache'):p.add_argument('--'+k,type=Path,required=True)
    a=p.parse_args();a.output.mkdir(parents=True,exist_ok=True)
    root=a.archive.resolve();out=a.output.resolve();cache=a.cache.resolve()
    venues=('delta','delta_backup','delta_rest') if a.asset=='BTC' else ('eth_delta','eth_delta_backup','eth_delta_rest')
    normalized=out/'archive-links';normalized.mkdir(exist_ok=True)
    for v,n in zip(venues,('delta','delta_backup','delta_rest')):
        (normalized/n).symlink_to(root/v,target_is_directory=True)
    spans=[]
    for m in (root/venues[0]).glob('*/*.jsonl.gz.manifest.json'):
        x=json.loads(m.read_text());spans.append((x['first_recv_ns'],x['last_recv_ns']))
    if not spans:
        print('FIVE_BLOCKED',json.dumps({'asset':a.asset,'reason':'no sealed primary archive'}));return
    # Use the actual sealed interval; include all observations, including partial days.
    lo=min(x[0] for x in spans)//1000;hi=(max(x[1] for x in spans)//1000)+1
    def iso(us):return (dt.datetime(1970,1,1,tzinfo=dt.timezone.utc)+dt.timedelta(microseconds=us)).isoformat()
    start,end=iso(lo),iso(hi)
    print('FIVE_WINDOW',json.dumps(dict(asset=a.asset,start=start,end=end,sealed_primary_files=len(spans),lot=.001 if a.asset=='BTC' else .01)),flush=True)
    scripts=out/'adapted-source';shutil.copytree(Path(__file__).parent,scripts,ignore=shutil.ignore_patterns('__pycache__'))
    def change(name,fn):
        f=scripts/name;f.write_text(fn(f.read_text()))
    if a.asset=='ETH':
        # Symbol selection and one-lot monetary conversion only. Raw bytes/CRC intact.
        for f in scripts.glob('*.py'):
            if f.name==Path(__file__).name:continue
            x=f.read_text().replace('BTCUSD','ETHUSD').replace('.DEXBTUSD','.DEETHUSD').replace('LOT=.001','LOT=.01')
            f.write_text(x)
    # R23 includes R19 equivalent FROZEN_HOLD portfolio. Preserve exact two modes.
    def reversal(s):
        s=s.replace("REGIMES=('FROZEN_HOLD','WARM_BASELINE','LOW','MIDDLE','HIGH')","REGIMES=('FROZEN_HOLD','MIDDLE')")
        old='    _,_,settlements,_=public_data(primary,backup,lo,hi)'
        assert old in s
        return s.replace(old,"    try:_,_,settlements,_=public_data(primary,backup,lo,hi)\n    except RuntimeError as e:\n        if str(e)!='missing public rate/index archive':raise\n        settlements={t:None for t in range((lo//INTERVAL+1)*INTERVAL,hi+1,INTERVAL)}")
    change('research_order_flow_v23_volatility_regime.py',reversal)
    # Use the original R2 signal/exit logic, with the original 5m/zero persistence
    # baseline selected before replay, not the highest profit configuration.
    def baseline(s):
        old="sims=[Sim(n,.25,0,1,h,p) for n in NAMES for h in (300,900,1800,3600) for p in (0,10)]"
        assert old in s
        s=s.replace(old,"sims=[Sim(n,l,sl,d,300,0) for n in ('ABSORPTION','OBI') for l,sl,d in ((.25,0,1),(.5,2,.5),(1.,5,.25))]")
        old="for t,k,m in merged(paths,backup,rest,lo,hi,stats):"
        assert old in s
        s=s.replace(old,"import verified_replay_cache as cache\n    for t,k,m in cache.events(Path(__import__('os').environ['FIVE_CACHE']),paths,backup,rest,lo,hi,stats):")
        a=s.index('        b=[(float(p),float(q)) for p,q in heapq.nlargest(10,book.bids.items()')
        b=s.index('        bp,bq=b[0]',a)
        s=s[:a]+'        b,a=m.levels()\n'+s[b:]
        s=s.replace("f'{s.name}_{s.hold}_{s.persistence}.json'","f'{s.name}_{s.hold}_{s.persistence}_{s.latency}.json'")
        return s
    # Cache identity includes v2 file bytes; use a separate baseline script without
    # changing v2's cache-building module or original imported helpers.
    (scripts/'five_baseline.py').write_text(baseline((scripts/'research_order_flow_v2.py').read_text()).replace("if __name__=='__main__':main()","if __name__=='__main__':main()"))
    env=dict(os.environ,PYTHONPATH=str(scripts)+os.pathsep+os.environ.get('GITHUB_WORKSPACE',''),FIVE_CACHE=str(cache))
    common=['--archive',str(normalized),'--start',start,'--end',end]
    def invoke(name,args,log):
        with log.open('w') as f:
            r=subprocess.run([sys.executable,'-u',str(scripts/name),*args],env=env,stdout=f,stderr=subprocess.STDOUT)
        if r.returncode:
            print('FIVE_BLOCKED',json.dumps(dict(asset=a.asset,script=name,returncode=r.returncode,tail=log.read_text()[-3500:])),flush=True)
        return r.returncode==0
    if not invoke('research_order_flow_v5_cached.py',common+['--cache',str(cache),'--mode','build'],out/'cache.log'):
        raise SystemExit(1)
    # Keep each result/ledger isolated, so one missing feed cannot suppress others.
    tasks=[('R6','research_order_flow_r6_nov29.py',['--window','5','--cache',str(cache)]),
           ('R19_R23','research_order_flow_v23_volatility_regime.py',['--cache',str(cache)]),
           ('ABSORPTION_OBI','five_baseline.py',[])]
    failures=[]
    for label,script,extra in tasks:
        dest=out/label;dest.mkdir(exist_ok=True)
        if not invoke(script,common+['--output',str(dest)]+extra,dest/'run.log'):
            failures.append(label);continue
        d=json.loads((dest/'summary.json').read_text())
        meta={k:v for k,v in d.items() if k not in ('results','rules','settlement_proxies')}
        print('FIVE_META',json.dumps(dict(asset=a.asset,group=label,meta=meta)),flush=True)
        for r in d['results']:
            r=dict(r)
            if r.get('strategy')=='FROZEN_HOLD':r['strategy']='R19'
            elif r.get('strategy')=='MIDDLE':r['strategy']='R23'
            elif r.get('strategy')=='OI_EXPANSION':r['strategy']='R6'
            if 'gross_usd' in r and 'fees_usd' in r:r['net_before_funding_usd']=r['gross_usd']-r['fees_usd']
            print('FIVE_RESULT',json.dumps(dict(asset=a.asset,group=label,result=r)),flush=True)
    # Do not upload raw archives or symlinks to them.
    shutil.rmtree(scripts)
    shutil.rmtree(normalized)
    print('FIVE_COMPLETE',json.dumps(dict(asset=a.asset,failed=failures)),flush=True)
    if failures:raise SystemExit(1)
if __name__=='__main__':run()
