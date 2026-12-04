"""Regenerable, versioned local suitability cache and detached reference input.

Only derived module scoring inputs, ranking results and peer distributions are
persisted. No native documents, player records, game files or overlay copies.
Disk/heartbeat metadata is a cheap change hint, never a ranking identity.
"""
from __future__ import annotations
import copy, hashlib, json, math, sqlite3, time
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

from .backups import inside, unsafe
from .foundation import atomic_text
from .reference_maintenance import version_digest

CACHE_VERSION=1
MAX_CACHE=48*1024*1024


def encoded(value):
    return json.dumps(value,sort_keys=True,separators=(',',':'),ensure_ascii=True,allow_nan=False)


def content_key(value):
    return hashlib.sha256(encoded(value).encode('ascii')).hexdigest()


def check_cancel(cancel):
    if cancel is not None and cancel.is_set():raise ValueError('Suitability calculation cancelled')


def load_cache(root,name,identity,decode):
    try:
        path=inside(root,'cache/suitability/'+name+'.json')
        if not path.is_file() or path.stat().st_size>MAX_CACHE:return None
        with path.open(encoding='utf-8') as stream:wrapper=json.loads(stream.read(MAX_CACHE+1))
        if set(wrapper)!={'version','identity','sha256','payload'} or wrapper['version']!=CACHE_VERSION or wrapper['identity']!=identity:return None
        if content_key(wrapper['payload'])!=wrapper['sha256']:return None
        return decode(wrapper['payload'])
    except (OSError,ValueError,KeyError,TypeError,AttributeError,OverflowError):return None


def save_cache(root,name,identity,payload):
    path=inside(root,'cache/suitability/'+name+'.json');path.parent.mkdir(parents=True,exist_ok=True)
    raw=encoded(dict(version=CACHE_VERSION,identity=identity,sha256=content_key(payload),payload=payload))
    if len(raw)>MAX_CACHE:raise ValueError('Suitability cache exceeds size limit')
    atomic_text(path,raw)


def file_stamp(path):
    try:
        s=path.stat();return (s.st_dev,s.st_ino,s.st_size,s.st_mtime_ns,s.st_ctime_ns)
    except FileNotFoundError:return None


def overlay_stamp(path):
    # SQLite may be using a WAL. Do not treat unchanged main-file mtime as
    # evidence of unchanged reference inputs if a WAL has changed.
    return file_stamp(path),file_stamp(Path(str(path)+'-wal'))


def game_stamp(game):
    if not game:return None
    try:return version_digest(Path(game))
    except (OSError,ValueError):return None


def readonly(path):
    if unsafe(path) or any(unsafe(Path(str(path)+s)) for s in ('-wal','-shm','-journal')):raise ValueError('Unsafe reference database')
    db=sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True,timeout=.25)
    db.execute('PRAGMA trusted_schema=OFF');db.execute('PRAGMA query_only=ON')
    return db


def overlay_identity(db,sha,cancel=None):
    """Hash only rows affecting the effective-model reader. No retry counters,
    exchange/heartbeat bookkeeping, prices, or task error text in the rank key.
    A source fingerprint may change for presentation data; the derived model
    projection decides whether any ranking really needs recalculating.
    """
    from .reference_reconciliation import SCHEMA
    tables={r[0] for r in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
    if 'meta' not in tables:return ('historical',None)
    meta=dict(db.execute('SELECT key,value FROM meta'))
    game=meta.get('game')
    if not game or meta.get('schema')!=str(SCHEMA) or meta.get('catalogue')!=sha or game_stamp(game)!=meta.get('version_hash'):
        return ('historical',game)
    h=hashlib.sha256();h.update(encoded(['overlay',sha,meta['version_hash']]).encode('ascii'))
    queries=(
        "SELECT category,identity,data FROM effective_documents WHERE category IN ('vehicles','vehicle_context','research','ammunition') ORDER BY category,identity",
        "SELECT section,row_key,first_key,row_json FROM effective_rows WHERE section IN ('native_document_parts','native_document_fallback') OR (section='native_row_headers' AND row_json IS NULL) ORDER BY section,row_key",
        "SELECT id,sha FROM compact_values ORDER BY id",
        # An absent vs queued pending configuration has identical meaning to
        # effective_model. Only a completed response can change its result.
        "SELECT key,request,status,CASE WHEN json_extract(request,'$.category')='configurations' AND status='observed' THEN result ELSE NULL END FROM tasks WHERE json_extract(request,'$.category')!='configurations' OR status!='pending' ORDER BY key",
        "SELECT DISTINCT n.task,n.field FROM task_needs n JOIN tasks t ON t.key=n.task WHERE json_extract(t.request,'$.category')!='configurations' ORDER BY n.task,n.field",
    )
    for index,query in enumerate(queries):
        h.update(str(index).encode('ascii'));h.update(b'\n')
        for row in db.execute(query):
            check_cancel(cancel);h.update(encoded(row).encode('ascii'));h.update(b'\n')
    return (h.hexdigest(),game)


def live_overlay(path,sha,cancel=None):
    check_cancel(cancel)
    if not path.exists():return ('historical',None)
    with closing(readonly(path)) as db:
        db.execute('BEGIN')
        return overlay_identity(db,sha,cancel)


def detached_overlay(reconciler,pack,sha,cancel=None):
    """Take a short SQLite online snapshot. All decoding/scoring after this
    runs without the live catalogue/player locks or a live DB transaction.
    """
    check_cancel(cancel)
    if not reconciler.path.exists():return None,('historical',None)
    memory=sqlite3.connect(':memory:')
    deadline=time.monotonic()+8
    def progress(status,remaining,total):
        check_cancel(cancel)
        if time.monotonic()>deadline:raise ValueError('Suitability reference snapshot busy; retry')
    try:
        with closing(readonly(reconciler.path)) as source:
            source.backup(memory,pages=64,progress=progress,sleep=.025)
        memory.execute('PRAGMA trusted_schema=OFF');memory.execute('PRAGMA query_only=ON')
        identity=overlay_identity(memory,sha,cancel)
        if identity[0]=='historical':memory.close();return None,identity
        proxy=copy.copy(reconciler)
        proxy.catalogue=SimpleNamespace(pack=pack,sha=sha)
        proxy.connect=lambda:memory
        return proxy,identity
    except BaseException:
        memory.close();raise


def pack_model(model):
    vehicles,configs,stuns,edges=model
    # Retain only the identity fields and already-derived features used by
    # suitability/reachability/current assessment. No native record payloads.
    fields=('level','type','nationID','isPremium','isSecret','isCollectible','userName','name')
    return dict(vehicles=[[i,{k:v[k] for k in fields if k in v}] for i,v in vehicles.items()],
                configurations=[[i,c] for i,c in configs.items()],stuns=list(stuns.items()),edges=list(edges))


def unpack_model(data):
    from .suitability import signature
    def pairs(rows,validator,limit):
        if not isinstance(rows,list) or len(rows)>limit:raise ValueError('Invalid derived cache count')
        result={}
        for item in rows:
            if not isinstance(item,list) or len(item)!=2:raise ValueError('Invalid derived cache entry')
            i,v=item
            if type(i) is not int or i<=0 or i in result or not validator(v):raise ValueError('Invalid derived cache identity')
            result[i]=v
        return result
    def vehicle(v):
        return isinstance(v,dict) and set(v)<=set(('level','type','nationID','isPremium','isSecret','isCollectible','userName','name')) and type(v.get('level')) is int and 1<=v['level']<=11 and isinstance(v.get('type'),str)
    def config(c):
        if not isinstance(c,dict) or set(c)!={'modules','attrs','casemate','stock','shell_id'}:return False
        return signature(c['modules']) is not None and type(c['casemate']) is bool and type(c['stock']) is bool and isinstance(c['attrs'],dict) and len(c['attrs'])<=64 and all(x is None or type(x) in (int,float) and math.isfinite(x) for x in c['attrs'].values()) and (c['shell_id'] is None or type(c['shell_id']) is int)
    def configs(v):
        return isinstance(v,list) and len(v)<=1000 and all(config(c) for c in v) and len({signature(c['modules']) for c in v})==len(v)
    if not isinstance(data,dict) or set(data)!={'vehicles','configurations','stuns','edges'}:raise ValueError('Invalid derived cache shape')
    vehicles=pairs(data['vehicles'],vehicle,20000);configurations=pairs(data['configurations'],configs,20000)
    stuns=pairs(data['stuns'],lambda v:type(v) is bool,100000)
    edges=data['edges']
    if not isinstance(edges,list) or len(edges)>1000000 or any(not isinstance(e,list) or len(e)!=2 or any(type(i) is not int or i<=0 for i in e) for e in edges):raise ValueError('Invalid derived graph')
    if not set(configurations)<=set(vehicles):raise ValueError('Unknown derived vehicle')
    return vehicles,configurations,stuns,[tuple(e) for e in edges]


def rank_identity(tree,configs,artillery,formula):
    from .suitability import is_arty
    # Reachability and eligibility are reflected in the actual peer set.
    # Names, prices, XP, balance, timestamps and unrelated attributes do not
    # affect rank(). The same projection is shared across conventional roles.
    return content_key([formula,[[i,v['level'],v['type'],configs.get(i,[])] for i,v in tree.items() if is_arty(v)==artillery]])


def pack_ranks(entries):
    return {p:dict(key=key,rows=rows,refs=[[list(k),v] for k,v in refs.items()]) for p,(key,rows,refs) in entries.items()}


def unpack_ranks(data):
    from .playstyles import PROFILES
    from .suitability import signature
    if not isinstance(data,dict) or set(data)!=set(PROFILES):raise ValueError('Incomplete suitability cache')
    result={}
    def score(s):
        if not isinstance(s,dict) or set(s)!={'score','coverage','categories','provisional','modules'} or s['provisional'] is not True or signature(s['modules']) is None:return False
        valid=lambda x:type(x) in (int,float) and math.isfinite(x) and 0<=x<=100
        return valid(s['score']) and valid(s['coverage']) and isinstance(s['categories'],dict) and 1<=len(s['categories'])<=12 and all(valid(x) for x in s['categories'].values())
    for p,entry in data.items():
        if not isinstance(entry,dict) or set(entry)!={'key','rows','refs'} or not isinstance(entry['key'],str) or len(entry['key'])!=64:raise ValueError('Invalid suitability key')
        rows=entry['rows'];refs={};ids=set()
        if not isinstance(rows,list) or len(rows)>20000:raise ValueError('Invalid ranking list')
        for row in rows:
            if not isinstance(row,dict) or set(row)!={'id','name','tier','type','potential','natural'} or type(row['id']) is not int or row['id']<=0 or row['id'] in ids or type(row['tier']) is not int or not 1<=row['tier']<=11 or not isinstance(row['name'],str) or not isinstance(row['type'],str) or not score(row['potential']) or (row['natural'] is not None and not score(row['natural'])):raise ValueError('Invalid cached ranking')
            ids.add(row['id'])
        if rows!=sorted(rows,key=lambda r:(-r['potential']['score'],-r['potential']['coverage'],r['id'])):raise ValueError('Invalid cached order')
        if not isinstance(entry['refs'],list) or len(entry['refs'])>2000:raise ValueError('Invalid peer distribution')
        for k,v in entry['refs']:
            if not isinstance(k,list) or len(k)!=3 or type(k[0]) is not int or not 1<=k[0]<=11 or type(k[1]) is not bool or not isinstance(k[2],str) or tuple(k) in refs or not isinstance(v,list) or len(v)>20000 or any(type(x) not in (int,float) or not math.isfinite(x) for x in v) or v!=sorted(v):raise ValueError('Invalid peer values')
            refs[tuple(k)]=v
        result[p]=(entry['key'],rows,refs)
    return result
