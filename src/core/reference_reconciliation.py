"""Local effective reference records and durable targeted game requests.

The imported pack is immutable historical evidence. The current reference
database is bound to an exact active pack and completed local file comparison.
No older observation is presented as current merely because it still exists.
"""
from __future__ import annotations
import hashlib,json,math,re,sqlite3,threading,time
from contextlib import closing
from pathlib import Path
from uuid import uuid4
from .qmpack import canonical,digest
from .reference_fields import classify,records,NATIONS,parsed,number,kids,typed,integer
from . import reference_apply as active_data
from .backups import unsafe
from .foundation import atomic_text,game_candidate
from .reference_maintenance import SECTION,rows,read_state,version_digest,Gate

SCHEMA=3
ITEMS={'vehicles','chassis','turrets','guns','engines','radios','ammunition','equipment','consumables','boosters','crew_books','camouflage','styles'}
TERMINAL={'observed','partial','unavailable','rejected'}
def dump(x):return json.dumps(x,ensure_ascii=True,sort_keys=True,separators=(',',':'),allow_nan=False)
def positive(x):return type(x) is int and 0<x<=0xffffffff
def exact_id(s):return isinstance(s,str) and re.fullmatch(r'[0-9]{1,10}',s) is not None and positive(int(s))
def task_key(task):return digest(dump(task).encode('ascii'))
def shape_task(task):
    if not isinstance(task,dict):raise ValueError('Invalid reference task')
    cat=task.get('category');identity=task.get('identity')
    if set(task)=={'category','identity'}:
        if cat in ITEMS|{'vehicle_context','maps'} and exact_id(identity):return
        if cat=='crew_perks' and isinstance(identity,str) and re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]{0,127}',identity) is not None:return
        if cat=='rules' and identity=='global':return
    if set(task)=={'category','identity','modules'} and cat=='configurations' and exact_id(identity):
        m=task['modules']
        if isinstance(m,dict) and set(m)=={'chassis','engine','radio','fuelTank','turrets'} and all(positive(m[k]) for k in ('chassis','engine','radio','fuelTank')) and isinstance(m['turrets'],list) and 0<len(m['turrets'])<=16 and all(isinstance(v,list) and len(v)==2 and all(positive(i) for i in v) for v in m['turrets']):return
    if set(task)=={'category','identity','item_category','item_id'} and cat=='fitting' and exact_id(identity) and task['item_category'] in ('equipment','consumables') and positive(task['item_id']):return
    if set(task)=={'category','identity','target','nation'} and cat=='resolve' and task['target'] in ITEMS|{'maps','crew_perks'} and isinstance(identity,str) and re.fullmatch(r'[A-Za-z0-9_:.~-]{1,200}',identity) is not None and (task['nation'] is None or task['nation'] in NATIONS):return
    raise ValueError('Unsupported reference request')

def decoded_members(pack,gate):
    if SECTION not in pack.sections:return
    member=None;chunks=[];meta=None
    for r in rows(pack,SECTION,gate):
        if len(r)!=7:raise ValueError('Invalid saved definition row')
        if member!=r[0]:
            if member is not None:yield member,meta,json.loads(''.join(chunks)) if meta[1]!='removed' else None
            member=r[0];chunks=[];meta=r[2:6]
        if r[1]!=len(chunks) or r[2:6]!=meta:raise ValueError('Incomplete saved definition')
        chunks.append(r[6])
    if member is not None:yield member,meta,json.loads(''.join(chunks)) if meta[1]!='removed' else None

def source_dicts(pack,section,gate):
    if section not in pack.sections:return
    cols=pack.sections[section][1]
    for row in rows(pack,section,gate):yield dict(zip(cols,row))

def task_for(cat,ident):
    task={'category':cat,'identity':str(ident)}
    try:shape_task(task);return task
    except ValueError:return None

def definition_at(node,path):
    # Paths are from the existing Master Collector. If a sibling moved,
    # use its unique name; never guess between repeated names.
    if not isinstance(path,str) or not path.startswith('/root'):return None
    for part in path.split('/')[2:]:
        m=re.fullmatch(r'(.*)\[([0-9]+)\]',part)
        if not m:return None
        name,i=m.group(1),int(m.group(2));children=kids(node)
        matches=[x for x in children if x.get('name')==name]
        if len(matches)==1:node=matches[0]
        elif len(matches)>1 and i<len(children) and children[i].get('name')==name:node=children[i]
        else:return None
    return node

class Reconciler:
    def __init__(self,catalogue,log):
        self.catalogue=catalogue;self.log=log
        self.path=catalogue.root/'reference-current.sqlite3'
        self.lock=catalogue.lock;self.last={'status':'Not reconciled'}
    def connect(self):
        if unsafe(self.path):raise ValueError('Unsafe reference database')
        db=sqlite3.connect(self.path,timeout=15)
        db.execute('PRAGMA trusted_schema=OFF')
        db.execute('PRAGMA foreign_keys=ON')
        db.executescript("""
        CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY,value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS members(member TEXT PRIMARY KEY,sha TEXT NOT NULL,change_type TEXT,category TEXT,nation TEXT,note TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS entities(member TEXT NOT NULL,path TEXT NOT NULL,category TEXT,nation TEXT,name TEXT,owner TEXT,local_id INTEGER,role TEXT,fields TEXT NOT NULL,PRIMARY KEY(member,path,category));
        CREATE INDEX IF NOT EXISTS entity_name ON entities(category,nation,name);
        CREATE TABLE IF NOT EXISTS tasks(key TEXT PRIMARY KEY,request TEXT NOT NULL,status TEXT NOT NULL,result TEXT,attempts INTEGER NOT NULL DEFAULT 0,due REAL NOT NULL DEFAULT 0,error TEXT);
        CREATE TABLE IF NOT EXISTS dependencies(member TEXT NOT NULL,task TEXT NOT NULL,PRIMARY KEY(member,task),FOREIGN KEY(task) REFERENCES tasks(key));
        CREATE TABLE IF NOT EXISTS field_changes(id INTEGER PRIMARY KEY,member TEXT NOT NULL,record_id INTEGER NOT NULL,field TEXT,path TEXT,old_value TEXT,new_value TEXT,status TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS fact_updates(fact_id INTEGER PRIMARY KEY,category TEXT,identity TEXT,accessor TEXT,value TEXT);
        CREATE TABLE IF NOT EXISTS exchange(id INTEGER PRIMARY KEY CHECK(id=1),request TEXT NOT NULL);
        """)
        active_data.initialize(db)
        return db
    def metadata(self,db):
        return dict(db.execute('SELECT key,value FROM meta'))
    def active(self,db,game=None):
        meta=self.metadata(db)
        if meta.get('schema')!=str(SCHEMA) or meta.get('catalogue')!=self.catalogue.sha:return None
        if game is not None and (meta.get('game')!=str(game) or meta.get('version_hash')!=version_digest(game)):return None
        return meta
    def add(self,db,member,task):
        shape_task(task)
        if task['category'] in ('configurations','fitting'):raise ValueError('Automatic configuration/fitting expansion disabled')
        k=task_key(task)
        db.execute("INSERT OR IGNORE INTO tasks(key,request,status) VALUES(?,?,'pending')",(k,dump(task)))
        if member is not None:db.execute('INSERT OR IGNORE INTO dependencies VALUES(?,?)',(member,k))
        return k
    def summarize(self,db):
        if not self.active(db):return {'status':'Not reconciled'}
        n=db.execute('SELECT count(*) FROM members').fetchone()[0]
        entities=db.execute('SELECT count(*) FROM entities').fetchone()[0]
        tasks=dict(db.execute('SELECT status,count(*) FROM tasks GROUP BY status'))
        waiting=tasks.get('pending',0);review=tasks.get('partial',0)+tasks.get('unavailable',0)
        unresolved=db.execute("SELECT count(*) FROM members m WHERE m.note!='' OR EXISTS(SELECT 1 FROM dependencies d JOIN tasks t ON t.key=d.task WHERE d.member=m.member AND t.status NOT IN ('observed','rejected'))").fetchone()[0]
        return dict(status='Launch World of Tanks to finish updating' if waiting else 'Update incomplete — game information unavailable' if unresolved or review else 'Database up to date',files=n,entities=entities,changed_fields=db.execute('SELECT count(*) FROM field_changes').fetchone()[0],direct_updates=db.execute('SELECT count(*) FROM effective_rows').fetchone()[0],requests=sum(tasks.values()),waiting=waiting,review=review,pending_members=unresolved,observed=tasks.get('observed',0),rejected=tasks.get('rejected',0))
    def status(self):
        # UI reads cached summary only; workers own disk operations.
        if self.last.get('catalogue')!=self.catalogue.sha:return {'status':'Not reconciled'}
        return dict(self.last)
    def refresh_status(self,db):
        self.last=dict(self.summarize(db),catalogue=self.catalogue.sha)
        return dict(self.last)
    def prepare(self,game,cancel,current=lambda:True,closed=None,retry=False):
        game=game_candidate(game)
        if game is None:return {'status':'Game folder unavailable'}
        from .updater import game_closed
        gate=Gate(cancel,current,closed or game_closed)
        gate.check(force=True)
        pack=self.catalogue.pack;sha=self.catalogue.sha
        if pack is None:return {'status':'No catalogue installed'}
        state=read_state(self.catalogue.root/'reference-maintenance.json',sha,game)
        if not state or state.get('version_sha256')!=version_digest(game):return {'status':'File comparison required'}
        with self.lock,closing(self.connect()) as db:
            meta=self.active(db,game)
            if meta:
                if retry:
                    with db:db.execute("UPDATE tasks SET status='pending',due=0,error=NULL WHERE status IN ('partial','unavailable')")
                return self.refresh_status(db)
            # Only changed source members are read/normalised. Old links are
            # streamed from the existing pack; no new game-file audit.
            members={};sources={};record_members={};affected_records=set()
            with db:
                active_data.clear(db)
                for table in ('exchange','dependencies','tasks','field_changes','fact_updates','entities','members','meta'):
                    db.execute('DELETE FROM '+table)
                for member,info,node in decoded_members(pack,gate):
                    gate.check();cat,nat=classify(member)
                    members[member]=(info,cat,nat)
                    db.execute('INSERT INTO members VALUES(?,?,?,?,?,?)',(member,info[0],info[1],cat,nat,''))
                    if node is not None:
                        for row in records(member,cat,nat,node):
                            gate.check()
                            db.execute('INSERT INTO entities VALUES(?,?,?,?,?,?,?,?,?)',(member,*row[:-1],dump(row[-1])))
                changes=active_data.compare_files(db,pack,gate,members,decoded_members,source_dicts,definition_at,records,classify,parsed,typed,integer,kids)
                changed=changes['changed'];known=changes['records']
                from collections import defaultdict
                links=defaultdict(set)
                affected=set(changed)|{x['id'] for _,x in changes['removed']}
                for l in source_dicts(pack,'identity_links',gate):
                    if l['file_record'] in affected:links[l['file_record']].add((l['category'],l['identity']))
                # Reuse the exact invariant equivalences in the existing database.
                by_field={fid:(member,field,old,new) for values in changed.values() for member,fid,field,old,new in values}
                eq=defaultdict(set)
                for e in source_dicts(pack,'file_native_equivalence',gate):
                    if e['field_id'] in by_field:eq[e['fact_id']].add(e['field_id'])
                symbols={x['id']:x['value'] for x in source_dicts(pack,'symbols',gate)}
                applied=set();patches={}
                if eq:
                    for fact in source_dicts(pack,'native_fact_values',gate):
                        if fact['id'] not in eq:continue
                        vals=[by_field[i] for i in eq[fact['id']]]
                        if len({dump(x[3]) for x in vals})!=1:continue
                        member,field,old,new=vals[0]
                        accessor=symbols.get(fact['accessor'],'')
                        if type(old) not in (int,float) or type(new) not in (int,float) or not accessor.startswith('item.descriptor.') or accessor.count('.')!=2:continue
                        cat,ident=symbols.get(fact['category']),symbols.get(fact['identity'])
                        if cat not in ITEMS or ident is None:continue
                        active_data.update_fact(db,pack,fact,new)
                        patches.setdefault((cat,ident),{}).setdefault('descriptor',{})[accessor.split('.')[-1]]={'value':new,'status':'observed'}
                        applied.update(eq[fact['id']])
                for (cat,ident),delta in patches.items():
                    active_data.patch_document(db,pack,cat,ident,delta,'file_reconciled',self.baseline_document)
                # A local price has a known currency interpretation. Update the
                # actual price, then request a sell quote only if it is needed.
                cosmetic={'userString','description','shortDescription','longDescription','icon','shortDescriptionSpecial','longDescriptionSpecial','name','id'}
                presentation=cosmetic|{'price','base_price','level','notInShop'}
                prices=set();requested=set()
                for rid,values in changed.items():
                    gate.check()
                    for member,fid,field,old,new in values:
                        for cat,ident in links[rid]:
                            if cat not in ITEMS|{'maps','crew_perks','vehicle_context'}:continue
                            if field in ('price','base_price') and cat in ITEMS:
                                oldprice=active_data.price_value(old,integer);newprice=active_data.price_value(new,integer)
                                baseline=self.baseline_document(cat,ident) if oldprice is not None and newprice is not None else None
                                if isinstance(baseline,dict):
                                    buy=baseline.get('base_buy')
                                    if isinstance(buy,dict) and {k:v for k,v in buy.items() if v}=={k:v for k,v in oldprice.items() if v}:
                                        money={k:None for k in buy};money.update(newprice)
                                        active_data.patch_document(db,pack,cat,ident,{'base_buy':money},'file_reconciled',self.baseline_document)
                                        prices.add(fid);applied.add(fid);patches.setdefault((cat,ident),{})['base_buy']=money
                                        # The game's sell price can have a distinct
                                        # rule. Keep that request to this item.
                                        if baseline.get('base_sell') is None:continue
                            if field in cosmetic:continue
                            if fid in applied and field not in ('price','base_price'):continue
                            if cat=='vehicle_context' and field in presentation:continue
                            if cat=='vehicles' and field not in presentation:cat='vehicle_context'
                            task={'category':cat,'identity':ident}
                            try:shape_task(task)
                            except ValueError:continue
                            self.add(db,member,task);requested.add((cat,ident))
                # Update the existing price fact (not just the document).
                buy_patches={k:v['base_buy'] for k,v in patches.items() if 'base_buy' in v}
                if buy_patches:
                    for fact in source_dicts(pack,'native_fact_values',gate):
                        if symbols.get(fact['accessor'])!='item.buyPrices.itemPrice.defPrice':continue
                        k=(symbols.get(fact['category']),symbols.get(fact['identity']))
                        if k in buy_patches:active_data.update_fact(db,pack,fact,buy_patches[k])
                # Existing module-to-vehicle links are reused for changed
                # physical fields only. No new combinations or fitting scans.
                physical={'weight','power','maxHealth','maxLoad','rotationSpeed','terrainResistance','reloadTime','aimingTime','circularVisionRadius','shotDispersionRadius','damage/armor','speedLimits','hull','armor','invisibility','unlocks'}
                modules=defaultdict(set)
                for rid,values in changed.items():
                    for member,fid,field,old,new in values:
                        if field not in physical:continue
                        for cat,ident in links[rid]:
                            if cat in ('chassis','engines','guns','turrets','radios','ammunition') and exact_id(ident):modules[(cat,int(ident))].add(member)
                if modules:
                    for m in source_dicts(pack,'module_links',gate):
                        for member in modules.get((m['category'],m['module_id']),()):
                            self.add(db,member,{'category':'vehicle_context','identity':str(m['vehicle_id'])});requested.add(('vehicle_context',str(m['vehicle_id'])))
                # A new definition becomes an active file record immediately;
                # ask for its game identity only if absent in our database.
                old_names={(v['category'],v.get('nation'),v['name'].lower()) for v in known.values() if v['id']>=0}
                for member,record in changes['new_entities']:
                    cat=record['category'];target='vehicles' if cat=='vehicle_list' else cat
                    if target not in ITEMS|{'maps','crew_perks'} or not member.startswith('scripts.pkg/'):continue
                    if (cat,record.get('nation'),record['name'].lower()) in old_names or (target,record.get('nation'),record['name'].lower()) in old_names:continue
                    task={'category':'resolve','identity':record['name'],'target':target,'nation':record.get('nation')}
                    try:shape_task(task)
                    except ValueError:continue
                    self.add(db,member,task)
                # A removed primary national-list entry is no longer available
                # in the active catalogue. Do not delete a vehicle merely
                # because a mode-specific override disappeared.
                for member,record in changes['removed']:
                    if record['category']!='vehicle_list' or not member.startswith('scripts.pkg/') or 'native_catalogue' not in pack.indices:continue
                    for cat,ident in links[record['id']]:
                        if cat not in ('vehicles','vehicle_context'):continue
                        for h in pack.lookup('native_catalogue',[cat,ident],100):
                            rr=pack.source_rows('native_row_headers',h['id'],1)
                            if rr:active_data.put(db,pack,'native_row_headers',rr[0],True)
                self.log.normal('Catalogue','REFERENCE_APPLIED',f"Fields={changes['counts'].get('changed_fields',0)}; added fields={changes['counts'].get('added_fields',0)}; new records={changes['counts'].get('added_records',0)}; removed records={changes['counts'].get('removed_records',0)}; direct native updates={len(applied)}")
                gate.check(force=True)
                if self.catalogue.sha!=sha or version_digest(game)!=state['version_sha256']:raise ValueError('Reference source changed while reconciling')
                db.executemany('INSERT INTO meta VALUES(?,?)',dict(schema=str(SCHEMA),catalogue=sha,game=str(game),version_hash=state['version_sha256'],patch=state['summary']['game_patch']).items())
            # Discard the obsolete request envelope after the new plan commits.
            req=self.catalogue.root.parent/'cache'/'connector'/'reference-request.json'
            if not unsafe(req) and req.is_file():req.unlink()
            out=self.refresh_status(db)
            self.log.normal('Catalogue','RECONCILIATION_PREPARED',f"Files={out['files']}; records={out['entities']}; targeted requests={out['requests']}")
            return out
    def apply_response(self,db,request,response,now):
        if not isinstance(response,dict) or set(response)!={'request','results'} or response['request']!=request:raise ValueError('Wrong reference response')
        results=response['results'];tasks=request['tasks']
        if not isinstance(results,list) or len(results)!=len(tasks):raise ValueError('Incomplete reference response')
        for item,result in zip(tasks,results):
            if not isinstance(result,dict) or set(result)!={'key','status','data','error'} or result['key']!=item['key'] or result['status'] not in TERMINAL:raise ValueError('Invalid reference result')
            task=item['task'];status=result['status'];data=result['data'];error=result['error']
            if error is not None and (not isinstance(error,str) or len(error)>160):raise ValueError('Invalid reference error')
            if status in ('observed','partial') and not isinstance(data,dict):raise ValueError('Invalid reference observation')
            if status in ('unavailable','rejected') and data is not None and not isinstance(data,dict):raise ValueError('Invalid unavailable result')
            # Validate identity before storing or generating further requests.
            if isinstance(data,dict) and status in ('observed','partial'):
                if task['category']=='vehicle_context':
                    if data.get('vehicle_id')!=int(task['identity']) or not isinstance(data.get('catalogue'),dict) or not isinstance(data.get('context'),dict) or not isinstance(data.get('configurations'),list):raise ValueError('Wrong vehicle response')
                    deps=db.execute('SELECT member FROM dependencies WHERE task=?',(item['key'],)).fetchall()
                    if (data['catalogue'].get('identity') or {}).get('intCD',{}).get('value')!=int(task['identity']) or data['context'].get('vehicle_id')!=int(task['identity']):raise ValueError('Wrong native vehicle identity')
                    # The pre-filled database already holds configurations and fitting.
                elif task['category']=='resolve':
                    ids=data.get('identities')
                    if not isinstance(ids,list) or not ids or len(ids)!=len(set(ids)) or (task['target']!='maps' and len(ids)!=1):raise ValueError('Unresolved native identity')
                    for ident in ids:
                        child=task_for(task['target'],ident)
                        if not child:raise ValueError('Invalid resolved identity')
                        for (member,) in db.execute('SELECT member FROM dependencies WHERE task=?',(item['key'],)).fetchall():self.add(db,member,child)
                elif task['category']=='configurations':
                    if data.get('modules')!=task['modules']:raise ValueError('Wrong configuration response')
                elif task['category']=='fitting':
                    if data.get('vehicle_id')!=int(task['identity']) or data.get('item_id')!=task['item_id'] or data.get('category')!=task['item_category']:raise ValueError('Wrong fitting response')
                elif task['category'] in ITEMS:
                    if (data.get('identity') or {}).get('intCD',{}).get('value')!=int(task['identity']):raise ValueError('Wrong item response')
                elif task['category']=='maps':
                    if data.get('map_id')!=int(task['identity']):raise ValueError('Wrong map response')
                elif task['category']=='crew_perks':
                    if data.get('name')!=task['identity']:raise ValueError('Wrong perk response')
            if isinstance(data,dict) and status in ('observed','partial'):
                category=task['category'];identity=task['identity'];pack=self.catalogue.pack
                if category=='vehicle_context':
                    active_data.patch_document(db,pack,'vehicles',identity,data['catalogue'],'native_reconciled',self.baseline_document)
                    active_data.patch_document(db,pack,'vehicle_context',identity,data['context'],'native_reconciled',self.baseline_document)
                    if data.get('research_edges') is not None:
                        active_data.patch_document(db,pack,'research',identity,{'edges':data['research_edges']},'native_reconciled',self.baseline_document)
                elif category in ITEMS|{'maps','crew_perks'}:
                    active_data.patch_document(db,pack,category,identity,data,'native_reconciled',self.baseline_document)
            db.execute('UPDATE tasks SET status=?,result=?,error=? WHERE key=? AND status=?',(status,dump(data),error,item['key'],'pending'))
        db.execute('DELETE FROM exchange')
    def exchange(self,folder,game,metadata,snapshot,now,cancel):
        from .connector import read_bytes,obj,atomic_bytes
        if cancel.is_set() or not self.path.exists():return
        game=game_candidate(game)
        if game is None or metadata['version']!='0.1.6':return
        with self.lock,closing(self.connect()) as db:
            meta=self.active(db,game)
            if not meta:return
            if unsafe(folder):raise ValueError('Unsafe reference request folder')
            req_path=folder/'reference-request.json';resp_path=folder/'reference-response.json'
            if unsafe(req_path) or unsafe(resp_path):raise ValueError('Unsafe reference exchange file')
            binding=dict(installation=metadata['installation'],region=metadata['region'],game_version=metadata['patch'],version_hash=meta['version_hash'],session=snapshot['session'],account=snapshot['account'],catalogue=meta['catalogue'])
            row=db.execute('SELECT request FROM exchange WHERE id=1').fetchone()
            request=json.loads(row[0]) if row else None;reply_accepted=False
            with db:
                if request and all(request.get(k)==v for k,v in binding.items()) and now<=request['expires']:
                    if resp_path.exists():
                        reply=obj(read_bytes(resp_path,64*1024*1024))
                        if isinstance(reply,dict) and reply.get('request')==request:
                            self.apply_response(db,request,reply,now);request=None;reply_accepted=True
                            self.log.debug('Catalogue','REFERENCE_RESPONSE_ACCEPTED','Targeted game information saved')
                    if request:
                        # A restart or interrupted file write must not strand a
                        # persisted request. Restore its exact envelope.
                        encoded=dump(request).encode('ascii')
                        if not req_path.exists() or read_bytes(req_path,512*1024)!=encoded:atomic_bytes(req_path,encoded)
                        return
                elif request:
                    for item in request['tasks']:
                        # Session transitions/queue pauses are not failed native
                        # calls. Retain the task and back off without discarding it.
                        db.execute("UPDATE tasks SET due=?,error='Request expired or session changed' WHERE key=? AND status='pending'",(now+min(120,10*max(1,db.execute('SELECT attempts FROM tasks WHERE key=?',(item['key'],)).fetchone()[0])),item['key']))
                    db.execute('DELETE FROM exchange');request=None
                selected=db.execute("SELECT key,request FROM tasks WHERE status='pending' AND due<=? ORDER BY CASE WHEN json_extract(request,'$.category')='vehicle_context' THEN 0 WHEN json_extract(request,'$.category')='resolve' THEN 1 WHEN json_extract(request,'$.category')='configurations' THEN 3 WHEN json_extract(request,'$.category')='fitting' THEN 4 ELSE 2 END,key LIMIT 16",(now,)).fetchall()
                if selected:
                    request=dict(schema=1,id=uuid4().hex,revision=snapshot['revision'],expires=now+180,tasks=[dict(key=k,task=json.loads(v)) for k,v in selected],**binding)
                    db.execute('INSERT OR REPLACE INTO exchange VALUES(1,?)',(dump(request),))
                    db.executemany('UPDATE tasks SET attempts=attempts+1 WHERE key=?',[(k,) for k,_ in selected])
            out=self.refresh_status(db)
            if reply_accepted:self.log.normal('Catalogue','RECONCILIATION_PROGRESS',f"Answered={out['observed']+out['rejected']}; waiting={out['waiting']}; review={out['review']}; affected files pending={out['pending_members']}")
            if request:
                atomic_bytes(req_path,dump(request).encode('ascii'))
            elif req_path.exists():
                req_path.unlink()
    def baseline_document(self,category,identity):
        r=self.historical_native(category,str(identity),1,0)
        return r['records'][0]['data'] if r['records'] else None
    def source(self,name,first_key,limit=100):
        pack=self.catalogue.pack
        if pack is None:return None
        if not self.path.exists():return pack.source_rows(name,first_key,limit)
        with self.lock,closing(self.connect()) as db:
            if not self.active(db):return pack.source_rows(name,first_key,limit)
            return active_data.source(db,pack,name,first_key,limit)
    def lookup(self,name,values,limit=100):
        pack=self.catalogue.pack
        if pack is None:return None
        if not self.path.exists():return pack.lookup(name,values,limit)
        with self.lock,closing(self.connect()) as db:
            if not self.active(db):return pack.lookup(name,values,limit)
            return active_data.lookup(db,pack,name,values,limit)
    def historical_value(self,pack,ident):
        # Existing 0.9.6.1 pooled and nested values, verified before decoding.
        if 'nested_values' in pack.sections:
            nested=pack.source_rows('nested_values',ident,1)
            if nested:
                parts=pack.source_rows('nested_parts',ident,1000)
                chunks=[]
                for i,p in enumerate(parts):
                    if p['ordinal']!=i:raise ValueError('Incomplete historical value')
                    row=pack.source_rows('nested_chunks',p['chunk_id'],1)
                    if not row:raise ValueError('Missing historical chunk')
                    chunks.append(row[0]['chunk'])
                raw=''.join(chunks).encode('utf-8')
                if len(raw)!=nested[0]['raw_bytes'] or digest(raw)!=nested[0]['raw_sha256']:raise ValueError('Historical value checksum mismatch')
                return json.loads(raw)
        rows=pack.source_rows('value_pool',ident,1)
        if not rows:raise ValueError('Missing historical value')
        return json.loads(rows[0]['value'])
    def historical_native(self,category,identity,limit,offset):
        pack=self.catalogue.pack
        if pack is None or not {'native_catalogue'}<=set(pack.indices):return {'quality':'historical_or_unknown','records':[]}
        rows=pack.lookup('native_catalogue',[category,identity],min(1000,limit+offset))[offset:offset+limit]
        out=[]
        for row in rows:
            rid=row['id']
            parts=pack.source_rows('native_document_parts',rid,1000) if 'native_document_parts' in pack.sections else []
            if parts:
                data={}
                for i,p in enumerate(parts):
                    if p['ordinal']!=i:raise ValueError('Incomplete historical document')
                    k=json.loads(p['key_json']);data[k]=self.historical_value(pack,p['value_id'])
            elif 'native_document_fallback' in pack.sections:
                f=pack.source_rows('native_document_fallback',rid,1)
                data=self.historical_value(pack,f[0]['value_id']) if f else None
            else:data=None
            out.append(dict(quality='historical_unverified',identity=identity,category=category,data=data))
        return {'quality':'historical_unverified' if out else 'historical_or_unknown','records':out}
    def read(self,category,identity,limit=100,offset=0):
        if type(limit) is not int or not 1<=limit<=1000 or type(offset) is not int or offset<0 or not isinstance(category,str) or not isinstance(identity,str):raise ValueError('Invalid current reference query')
        if not self.path.exists():return self.historical_native(category,identity,limit,offset) if category!='file' else {'quality':'not_reconciled','records':[]}
        with self.lock,closing(self.connect()) as db:
            meta=self.active(db)
            if not meta:return {'quality':'not_reconciled','records':[]}
            try:
                if not self.active(db,Path(meta['game'])):return {'quality':'stale','records':[]}
            except (OSError,ValueError):return {'quality':'stale','records':[]}
            if category=='field_changes':
                return {'quality':'file_observed','records':[dict(id=i,record_id=rid,field=f,path=p,old=json.loads(o),new=json.loads(n) if n is not None else None,status=s) for i,rid,f,p,o,n,s in db.execute('SELECT id,record_id,field,path,old_value,new_value,status FROM field_changes WHERE member=? ORDER BY id LIMIT ? OFFSET ?',(identity,limit,offset))]}
            if category=='file':
                m=db.execute('SELECT sha,change_type,category,nation,note FROM members WHERE member=?',(identity,)).fetchone()
                if m is None:return {'quality':'historical_or_unknown','records':[]}
                fields=[dict(path=p,category=c,nation=n,name=name,owner=o,local_id=i,role=r,fields=json.loads(v)) for p,c,n,name,o,i,r,v in db.execute('SELECT path,category,nation,name,owner,local_id,role,fields FROM entities WHERE member=? ORDER BY path,category LIMIT ? OFFSET ?',(identity,limit,offset))]
                return dict(quality='file_observed',sha256=m[0],change=m[1],category=m[2],nation=m[3],note=m[4],records=fields)
            doc=db.execute('SELECT data,quality FROM effective_documents WHERE category=? AND identity=?',(category,identity)).fetchone()
            if doc:
                data=json.loads(doc[0])
                if category=='research':data=data.get('edges')
                return {'quality':doc[1],'records':[dict(quality=doc[1],data=data,category=category,identity=identity)]}
            requested='vehicle_context' if category=='research' else category
            result=[dict(request=json.loads(r),quality=s,data=json.loads(v) if v is not None else None,error=e) for r,s,v,e in db.execute("SELECT request,status,result,error FROM tasks WHERE json_extract(request,'$.category')=? AND json_extract(request,'$.identity')=? ORDER BY key LIMIT ? OFFSET ?",(requested,identity,limit,offset))]
            if not result and category=='vehicles':
                result=[dict(request=json.loads(r),quality=s,data=json.loads(v).get('catalogue') if v is not None and json.loads(v) is not None else None,error=e) for r,s,v,e in db.execute("SELECT request,status,result,error FROM tasks WHERE json_extract(request,'$.category')='vehicle_context' AND json_extract(request,'$.identity')=? ORDER BY key LIMIT ? OFFSET ?",(identity,limit,offset))]
            if result:
                if category=='research':
                    for row in result:
                        if row['data'] is not None:row['data']=row['data'].get('research_edges')
                if category=='vehicles':
                    for row in result:
                        if row['data'] is not None and 'catalogue' in row['data']:row['data']=row['data']['catalogue']
                return {'quality':'current_observations','records':result}
            pack=self.catalogue.pack
            if 'native_catalogue' in pack.indices and not active_data.lookup(db,pack,'native_catalogue',[category,identity],1):return {'quality':'not_present','records':[]}
            original=self.historical_native(category,identity,limit,offset)
            updates=list(db.execute('SELECT accessor,value FROM fact_updates WHERE category=? AND identity=?',(category,identity)))
            if updates:
                for row in original['records']:
                    data=row.get('data')
                    if isinstance(data,dict):
                        for accessor,encoded in updates:
                            field=accessor.split('.')[-1];descriptor=data.get('descriptor')
                            if isinstance(descriptor,dict) and field in descriptor:descriptor[field]={'value':json.loads(encoded),'status':'file_reconciled'}
                        row['quality']='file_reconciled_with_baseline'
                original['quality']='file_reconciled_with_baseline'
            return original
