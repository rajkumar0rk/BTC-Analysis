import csv,gzip,hashlib,io,json,os,sys,time,urllib.request,urllib.parse,urllib.error,datetime as d,random
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from pathlib import Path
API='https://api.india.delta.exchange/v2/history/candles'
COLS=('time','open','high','low','close','volume')
def ep(t):return int(d.datetime.fromisoformat(t.replace('Z','+00:00')).timestamp())
def stamp(n):return d.datetime.fromtimestamp(n,d.timezone.utc).isoformat()
def request(start,end):
 q=urllib.parse.urlencode(dict(resolution='5s',symbol='BTCUSD',start=start,end=end-5))
 for i in range(5):
  try:
   with urllib.request.urlopen(urllib.request.Request(API+'?'+q,headers={'User-Agent':'BTC-Analysis public market data research'}),timeout=25) as resp:
    obj=json.load(resp,parse_float=Decimal)
   if not obj.get('success') or not isinstance(obj.get('result'),list):raise ValueError('unexpected exchange response')
   data=[]
   for row in obj['result']:
    t,o,h,l,c,v=(row[k] for k in COLS)
    if not isinstance(t,int) or t%5 or not start<=t<end or not (0<l<=min(o,c)<=max(o,c)<=h) or not v>=0:raise ValueError(('bad row',t,start,end))
    data.append((t,o,h,l,c,v))
   return data
  except (OSError,ValueError,KeyError,TypeError) as e:
   if i==4:raise
   ra=e.headers.get('Retry-After') if isinstance(e,urllib.error.HTTPError) and e.code==429 else None
   try: delay=float(ra or 0)
   except ValueError: delay=0
   time.sleep(max(min(delay,120),.7*2**i)+random.random())
def save(path,data):
 b=io.StringIO(newline='');w=csv.writer(b,lineterminator='\n');w.writerow(COLS);w.writerows(data)
 raw=gzip.compress(b.getvalue().encode(),compresslevel=7,mtime=0);path.write_bytes(raw)
 return hashlib.sha256(raw).hexdigest(),len(raw)
def spans(ts,start,end):
 prior=start-5; gaps=[]
 for i in [*ts,end]:
  if i>prior+5:gaps.append([stamp(prior+5),stamp(i),(i-prior-5)//5])
  prior=i
 return gaps
if __name__=='__main__':
 from argparse import ArgumentParser
 p=ArgumentParser();p.add_argument('--start',required=True);p.add_argument('--end',required=True);p.add_argument('--out',required=True);p.add_argument('--jobs',type=int,default=4);a=p.parse_args()
 lo,hi=ep(a.start),ep(a.end); assert lo<hi and lo%5==hi%5==0 and hi<=int(time.time())//5*5
 out=Path(a.out);out.mkdir(parents=True,exist_ok=True);meta=[];fail=[]
 ds=range(lo//86400*86400,(hi+86399)//86400*86400,86400)
 def day(midnight):
  start,end=max(lo,midnight),min(hi,midnight+86400); day=stamp(midnight)[:10]; path=out/(day+'.csv.gz')
  records={};errors=[]
  for sub in range(start,end,9900):
   till=min(sub+9900,end)
   try:
    for row in request(sub,till):
     key=row[0]
     if key in records and row!=records[key]:raise ValueError('conflicting duplicate')
     records[key]=row
   except Exception as e:errors.append((stamp(sub),stamp(till),type(e).__name__,str(e)[:100]))
  if errors:return {'date':day,'errors':errors}
  times=sorted(records);sha=None;size=0
  if times:sha,size=save(path,[records[i] for i in times])
  return {'date':day,'first':stamp(times[0]) if times else None,'last_open':stamp(times[-1]) if times else None,'rows':len(times),'missing':(end-start)//5-len(times),'gaps':spans(times,start,end),'sha256_gzip':sha,'bytes':size}
 with ThreadPoolExecutor(max_workers=a.jobs) as pool:
  for m in pool.map(day,ds):
   (fail if 'errors' in m else meta).append(m)
   print(json.dumps({k:v for k,v in m.items() if k!='gaps'}),flush=True)
 present=[x for x in meta if x['rows']]
 summary={'source':API,'venue':'Delta Exchange India','symbol':'BTCUSD','series':'exchange trade OHLCV', 'resolution':'5s','timezone':'UTC','time_basis':'Unix epoch seconds at start of completed candle','requested_start':stamp(lo),'requested_end_exclusive':stamp(hi),'first_available':present[0]['first'] if present else None,'last_available_open':present[-1]['last_open'] if present else None,'rows':sum(x['rows'] for x in present),'request_failures':fail,'days':meta,'synthetic_rows':0,'note':'5s was observed working on the exchange endpoint but is not listed in the public resolution table. No rows were fabricated. Empty pre-retention dates and internal gaps are included in the audit.'}
 (out/'manifest.json').write_text(json.dumps(summary,indent=2)+'\n')
 print(json.dumps({k:v for k,v in summary.items() if k!='days'}),flush=True)
 if fail:sys.exit(2)
