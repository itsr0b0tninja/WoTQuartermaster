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
from .reference_fields import classify,records,NATIONS
from .backups import unsafe
from .foundation import atomic_text,game_candidate
from .reference_maintenance import SECTION,rows,read_state,version_digest,Gate

SCHEMA=1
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
    if cat=='vehicles':cat='vehicle_context'
    task={'category':cat,'identity':str(ident)}
    try:shape_task(task);return task
    except ValueError:return None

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
        CREATE TABLE IF NOT EXISTS exchange(id INTEGER PRIMARY KEY CHECK(id=1),request TEXT NOT NULL);
        """)
        return db
    def metadata(self,db):
        return dict(db.execute('SELECT key,value FROM meta'))
    def active(self,db,game=None):
        meta=self.metadata(db)
        if meta.get('schema')!=str(SCHEMA) or meta.get('catalogue')!=self.catalogue.sha:return None
        if game is not None and (meta.get('game')!=str(game) or meta.get('version_hash')!=version_digest(game)):return None
        return meta
    def add(self,db,member,task):
        shape_task(task);k=task_key(task)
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
        return dict(status='Waiting for game information' if waiting else 'Review needed' if unresolved or review else 'Reconciliation complete',files=n,entities=entities,requests=sum(tasks.values()),waiting=waiting,review=review,pending_members=unresolved,observed=tasks.get('observed',0),rejected=tasks.get('rejected',0))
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
                for table in ('exchange','dependencies','tasks','entities','members','meta'):
                    db.execute('DELETE FROM '+table)
                for member,info,node in decoded_members(pack,gate):
                    gate.check();cat,nat=classify(member)
                    members[member]=(info,cat,nat)
                    db.execute('INSERT INTO members VALUES(?,?,?,?,?,?)',(member,info[0],info[1],cat,nat,''))
                    if node is not None:
                        for row in records(member,cat,nat,node):
                            gate.check()
                            db.execute('INSERT INTO entities VALUES(?,?,?,?,?,?,?,?,?)',(member,*row[:-1],dump(row[-1])))
                for r in source_dicts(pack,'file_sources',gate):
                    if r['member'] in members:sources[r['id']]=r['member']
                historical_names={}
                for r in source_dicts(pack,'file_records',gate):
                    member=sources.get(r['source_id'])
                    if member:
                        rid=r['id'];record_members[rid]={member};affected_records.add(rid)
                        historical_names.setdefault(member,set()).add((r['category'],r.get('nation'),r['name'].lower()))
                # Reverse installable/research links reach the vehicles using a
                # changed shared component, instead of scanning every vehicle.
                from collections import defaultdict,deque
                reverse=defaultdict(set);research=[]
                for r in source_dicts(pack,'data_file_relationships',gate):
                    a,b=r.get('target_record'),r.get('parent_record')
                    if a is None or b is None:continue
                    if r['kind'] in ('installable','shared_base','first_component_candidate','gun_ammunition'):reverse[a].add(b)
                    elif r['kind']=='research':research.append((a,b))
                todo=deque(record_members)
                while todo:
                    gate.check();target=todo.popleft()
                    for parent in reverse[target]:
                        deps=record_members.setdefault(parent,set());before=len(deps);deps.update(record_members[target])
                        if len(deps)!=before:todo.append(parent)
                # Research links need one direct predecessor, not the entire
                # upstream technology tree (which did not change).
                related={}
                for target,parent in research:
                    if target in record_members:related.setdefault(parent,set()).update(record_members[target])
                for parent,deps in related.items():record_members.setdefault(parent,set()).update(deps)
                headers={};linked=[]
                for r in source_dicts(pack,'identity_links',gate):
                    deps=record_members.get(r['file_record'])
                    if deps:linked.append((r,deps));headers[r['native_row']]=None
                if headers:
                    for r in source_dicts(pack,'native_row_headers',gate):
                        if r['id'] in headers:headers[r['id']]=r
                for r,deps in linked:
                    gate.check()
                    candidates=[task_for(r['category'],r['identity'])]
                    h=headers.get(r['native_row'])
                    if h:candidates.append(task_for(h['category'],h['identity']))
                    for task in candidates:
                        if task:
                            for member in deps:self.add(db,member,task)
                # Current named entities that did not exist in the old source
                # require identity resolution in the live game, not guessed IDs.
                for member,(_,cat,nat) in members.items():
                    gate.check()
                    old=historical_names.get(member,set())
                    for ec,en,name,role in db.execute('SELECT category,nation,name,role FROM entities WHERE member=?',(member,)).fetchall():
                        target='vehicles' if ec=='vehicle_list' else ec
                        if target not in ITEMS|{'maps','crew_perks'} or role in ('document','component_id_entry','vehicle_local_or_override'):continue
                        if (ec,en,name.lower()) in old:continue
                        task={'category':'resolve','identity':name,'target':target,'nation':en}
                        try:shape_task(task)
                        except ValueError:continue
                        self.add(db,member,task)
                    if cat=='crew_perks':
                        for r in source_dicts(pack,'data_definitions',gate):
                            if r.get('member')==member and r.get('area')=='crew_perks':
                                task=task_for('crew_perks',r['name'])
                                if task:self.add(db,member,task)
                    if cat in ('rules','equipment','consumables','crew_perks'):
                        self.add(db,member,{'category':'rules','identity':'global'})
                        db.execute("UPDATE members SET note=? WHERE member=?",('Rule/effect semantics require field-specific verification',member))
                    if cat=='maps':
                        db.execute("UPDATE members SET note=? WHERE member=?",('Map geometry is not supplied by arena definitions',member))
                    if not db.execute('SELECT 1 FROM dependencies WHERE member=?',(member,)).fetchone():
                        db.execute("UPDATE members SET note=? WHERE member=?",('No verified native identity for this definition',member))
                # Historical module links capture dependencies which are not
                # represented in a single file relationship.
                by_module={}
                for member,key,raw in db.execute('SELECT d.member,t.key,t.request FROM dependencies d JOIN tasks t ON t.key=d.task'):
                    task=json.loads(raw)
                    if task['category'] in ('chassis','turrets','guns','engines','radios','ammunition'):
                        by_module.setdefault((task['category'],int(task['identity'])),set()).add(member)
                for r in source_dicts(pack,'module_links',gate):
                    for member in by_module.get((r['category'],r['module_id']),()):
                        self.add(db,member,{'category':'vehicle_context','identity':str(r['vehicle_id'])})
                # Configuration and fitting requests are expanded from the
                # current game's actual module pools and item identities as
                # replies arrive. This also covers newly introduced items.
                gate.check(force=True)
                if self.catalogue.sha!=sha or version_digest(game)!=state['version_sha256']:raise ValueError('Reference source changed while reconciling')
                db.executemany('INSERT INTO meta VALUES(?,?)',dict(schema=str(SCHEMA),catalogue=sha,game=str(game),version_hash=state['version_sha256'],patch=state['summary']['game_patch']).items())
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
                    for m in data['configurations']:
                        child={'category':'configurations','identity':task['identity'],'modules':m};shape_task(child)
                        for (member,) in deps:self.add(db,member,child)
                    fits=data.get('fitting_items',[])
                    if not isinstance(fits,list):raise ValueError('Invalid fitting identities')
                    for fit in fits:
                        if not isinstance(fit,list) or len(fit)!=2:raise ValueError('Invalid fitting identity')
                        child={'category':'fitting','identity':task['identity'],'item_category':fit[0],'item_id':fit[1]};shape_task(child)
                        for (member,) in deps:self.add(db,member,child)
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
                    if task['category'] in ('equipment','consumables'):
                        vids=data.get('fitting_vehicles',[])
                        if not isinstance(vids,list) or not all(positive(vid) for vid in vids):raise ValueError('Invalid fitting vehicle IDs')
                        deps=db.execute('SELECT member FROM dependencies WHERE task=?',(item['key'],)).fetchall()
                        for vid in vids:
                            child={'category':'fitting','identity':str(vid),'item_category':task['category'],'item_id':int(task['identity'])}
                            for (member,) in deps:self.add(db,member,child)
                elif task['category']=='maps':
                    if data.get('map_id')!=int(task['identity']):raise ValueError('Wrong map response')
                elif task['category']=='crew_perks':
                    if data.get('name')!=task['identity']:raise ValueError('Wrong perk response')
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
            if category=='file':
                m=db.execute('SELECT sha,change_type,category,nation,note FROM members WHERE member=?',(identity,)).fetchone()
                if m is None:return {'quality':'historical_or_unknown','records':[]}
                fields=[dict(path=p,category=c,nation=n,name=name,owner=o,local_id=i,role=r,fields=json.loads(v)) for p,c,n,name,o,i,r,v in db.execute('SELECT path,category,nation,name,owner,local_id,role,fields FROM entities WHERE member=? ORDER BY path,category LIMIT ? OFFSET ?',(identity,limit,offset))]
                return dict(quality='file_observed',sha256=m[0],change=m[1],category=m[2],nation=m[3],note=m[4],records=fields)
            requested='vehicle_context' if category in ('vehicles','research') else category
            result=[dict(request=json.loads(r),quality=s,data=json.loads(v) if v is not None else None,error=e) for r,s,v,e in db.execute("SELECT request,status,result,error FROM tasks WHERE json_extract(request,'$.category')=? AND json_extract(request,'$.identity')=? ORDER BY key LIMIT ? OFFSET ?",(requested,identity,limit,offset))]
            if result:
                if category=='research':
                    for row in result:
                        if row['data'] is not None:row['data']=row['data'].get('research_edges')
                if category=='vehicles':
                    for row in result:
                        if row['data'] is not None:row['data']=row['data'].get('catalogue')
                return {'quality':'current_observations','records':result}
            return self.historical_native(category,identity,limit,offset)
