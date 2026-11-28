"""Prepare or consume a reusable binary cache using the unchanged Round 5 strategy."""
import argparse,os,sys
from pathlib import Path
import research_order_flow_v5_indexed as strategy
import verified_replay_cache as cache
from research_order_flow_v2 import files,stamp

def main():
    ap=argparse.ArgumentParser()
    ap.add_argument('--archive',type=Path,required=True)
    ap.add_argument('--start',required=True);ap.add_argument('--end',required=True)
    ap.add_argument('--cache',type=Path,required=True)
    ap.add_argument('--output',type=Path)
    ap.add_argument('--mode',choices=('key','build','replay'),required=True)
    a=ap.parse_args();lo,hi=stamp(a.start),stamp(a.end)
    lanes=[files(a.archive,v,lo,hi) for v in ('delta','delta_backup','delta_rest')]
    if not lanes[0]:raise ValueError('no sealed primary data')
    if a.mode=='key':
        print(cache.key(*lanes,lo,hi));return
    if a.mode=='build':
        data,meta=cache.build(a.cache,*lanes,lo,hi)
        print('CACHE_READY',data.stat().st_size,flush=True);return
    if a.output is None:ap.error('--output required for replay')
    strategy.merged=lambda p,b,r,l,h,stats:cache.events(a.cache,p,b,r,l,h,stats)
    sys.argv=[sys.argv[0],'--archive',str(a.archive),'--start',a.start,'--end',a.end,'--output',str(a.output)]
    strategy.main()
if __name__=='__main__':main()
