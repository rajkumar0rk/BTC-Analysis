"""Versioned lossless selected-event cache for research replay, not production storage.
Full original timestamps, sequence/CRC-verified top-ten execution ladders, trades,
OI and discontinuity events. No bar aggregation or price rounding.
"""
import collections,gzip,hashlib,json,os,struct
from pathlib import Path
import research_order_flow_v2 as replay
from indexed_replay_book import IndexedBook
MAGIC=b'OFREPLAY1\n'
HEAD=struct.Struct('<qBI')
COUNTS=struct.Struct('<BB')
LEVEL=struct.Struct('<dd')
FLOAT=struct.Struct('<d')
KINDS={'book':1,'trade':2,'oi':3,'boundary':4}
REVERSE={v:k for k,v in KINDS.items()}
class CachedBook:
    def __init__(self,bids,asks):self.bids=bids;self.asks=asks
    def levels(self):return self.bids,self.asks
def sha(path):
    h=hashlib.sha256()
    with Path(path).open('rb') as f:
        for chunk in iter(lambda:f.read(1024*1024),b''):h.update(chunk)
    return h.hexdigest()
def identity(primary,backup,rest,lo,hi):
    root=Path(__file__).parent
    import collector
    sources=[root/'research_order_flow_v2.py',root/'indexed_replay_book.py',Path(__file__),Path(collector.__file__)]
    return {'version':1,'lo':lo,'hi':hi,'source_sha256':[sha(p) for p in sources],
            'archives':[[[p.name,sha(str(p)+'.manifest.json')] for p in lane] for lane in (primary,backup,rest)]}
def key(primary,backup,rest,lo,hi):
    ident=identity(primary,backup,rest,lo,hi)
    return hashlib.sha256(json.dumps(ident,sort_keys=True,separators=(',',':')).encode()).hexdigest()
def encode(k,m):
    if k=='book':
        b,a=m.levels()
        return COUNTS.pack(len(b),len(a))+b''.join(LEVEL.pack(p,q) for p,q in b+a)
    if k=='oi':return FLOAT.pack(m)
    return json.dumps(m,separators=(',',':'),ensure_ascii=False).encode()
def decode(k,payload):
    if k=='book':
        nb,na=COUNTS.unpack_from(payload)
        if not 1<=nb<=10 or not 1<=na<=10 or len(payload)!=COUNTS.size+LEVEL.size*(nb+na):raise ValueError('invalid cached book')
        vals=list(LEVEL.iter_unpack(payload[COUNTS.size:]))
        return CachedBook(vals[:nb],vals[nb:])
    if k=='oi':return FLOAT.unpack(payload)[0]
    return json.loads(payload)
def build(folder,primary,backup,rest,lo,hi):
    folder=Path(folder);folder.mkdir(parents=True,exist_ok=True)
    k=key(primary,backup,rest,lo,hi);data=folder/(k+'.bin.gz');meta=folder/(k+'.json')
    if data.exists() and meta.exists():return data,meta
    tmp=data.with_suffix('.tmp');stats=collections.Counter();counts=collections.Counter()
    replay.DeltaBook=IndexedBook
    with gzip.open(tmp,'wb',compresslevel=1) as f:
        f.write(MAGIC)
        for t,kind,m in replay.merged(primary,backup,rest,lo,hi,stats):
            payload=encode(kind,m)
            f.write(HEAD.pack(t,KINDS[kind],len(payload)));f.write(payload);counts[kind]+=1
    tmp.replace(data)
    obj={'key':k,'sha256':sha(data),'bytes':data.stat().st_size,'replay_stats':dict(stats),'event_counts':dict(counts)}
    mt=meta.with_suffix('.tmp');mt.write_text(json.dumps(obj,sort_keys=True));mt.replace(meta)
    return data,meta
def events(folder,primary,backup,rest,lo,hi,stats):
    k=key(primary,backup,rest,lo,hi);folder=Path(folder);data=folder/(k+'.bin.gz');meta=folder/(k+'.json')
    obj=json.loads(meta.read_text())
    if obj['key']!=k or obj['bytes']!=data.stat().st_size or obj['sha256']!=sha(data):raise ValueError('cache identity or digest mismatch')
    stats.update(obj['replay_stats']);counts=collections.Counter();prev=lo
    with gzip.open(data,'rb') as f:
        if f.read(len(MAGIC))!=MAGIC:raise ValueError('invalid cache magic')
        while h:=f.read(HEAD.size):
            if len(h)!=HEAD.size:raise ValueError('truncated cache header')
            t,code,size=HEAD.unpack(h)
            if t<prev or not lo<=t<hi or code not in REVERSE or size>16*1024*1024:raise ValueError('invalid cache event')
            prev=t;knd=REVERSE[code];payload=f.read(size)
            if len(payload)!=size:raise ValueError('truncated cache payload')
            counts[knd]+=1;yield t,knd,decode(knd,payload)
    if dict(counts)!=obj['event_counts']:raise ValueError('cache event count mismatch')
