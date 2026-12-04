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
from .reference_fields import classify,records,NATIONS,FIELDS,parsed,number,kids,typed,integer,native_entity_candidate
from . import reference_apply as active_data
from .backups import unsafe
from .foundation import atomic_text,game_candidate
from .reference_maintenance import SECTION,INDEX,rows,read_state,version_digest,Gate

SCHEMA=5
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
        CREATE TABLE IF NOT EXISTS task_needs(task TEXT NOT NULL,member TEXT NOT NULL,field TEXT NOT NULL,PRIMARY KEY(task,member,field));
        CREATE TABLE IF NOT EXISTS task_observations(task TEXT NOT NULL,fact_id INTEGER NOT NULL,row_category TEXT NOT NULL,category TEXT NOT NULL,identity TEXT NOT NULL,accessor TEXT NOT NULL,field TEXT NOT NULL,fact TEXT NOT NULL,PRIMARY KEY(task,fact_id,row_category,accessor));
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
    def add(self,db,member,task,field='native record'):
        shape_task(task)
        if task['category'] in ('configurations','fitting'):raise ValueError('Automatic configuration/fitting expansion disabled')
        k=task_key(task)
        db.execute("INSERT OR IGNORE INTO tasks(key,request,status) VALUES(?,?,'pending')",(k,dump(task)))
        if member is not None:
            db.execute('INSERT OR IGNORE INTO dependencies VALUES(?,?)',(member,k))
            db.execute('INSERT OR IGNORE INTO task_needs VALUES(?,?,?)',(k,member,field))
        return k
    def summarize(self,db):
        if not self.active(db):return {'status':'Not reconciled'}
        n=db.execute('SELECT count(*) FROM members').fetchone()[0]
        entities=db.execute('SELECT count(*) FROM entities').fetchone()[0]
        tasks=dict(db.execute('SELECT status,count(*) FROM tasks GROUP BY status'))
        waiting=tasks.get('pending',0);review=tasks.get('partial',0)+tasks.get('unavailable',0)+tasks.get('rejected',0)
        unresolved=db.execute("SELECT count(*) FROM members m WHERE m.note!='' OR EXISTS(SELECT 1 FROM dependencies d JOIN tasks t ON t.key=d.task WHERE d.member=m.member AND t.status!='observed')").fetchone()[0]
        errors=[f"{json.loads(req)['category']}/{json.loads(req)['identity']}: {err or status}" for req,status,err in db.execute("SELECT request,status,error FROM tasks WHERE status IN ('partial','unavailable','rejected') ORDER BY key LIMIT 3")]
        return dict(errors=errors,status='Launch World of Tanks to finish updating' if waiting else 'Update incomplete — game information unavailable' if unresolved or review else 'Database up to date',files=n,entities=entities,changed_fields=db.execute('SELECT count(*) FROM field_changes').fetchone()[0],direct_updates=db.execute("SELECT count(*) FROM effective_rows WHERE section IN ('data_file_fields','native_fact_values','native_document_parts','native_document_fallback')").fetchone()[0],requests=sum(tasks.values()),waiting=waiting,review=review,pending_members=unresolved,observed=tasks.get('observed',0),rejected=tasks.get('rejected',0))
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
            if not meta and self.metadata(db).get('schema')=='4' and self.metadata(db).get('catalogue')==sha and self.metadata(db).get('game')==str(game) and self.metadata(db).get('version_hash')==state['version_sha256']:
                self.repair_plan(db,pack,gate)
                meta=self.active(db,game)
            if meta:
                if db.execute('PRAGMA freelist_count').fetchone()[0]*db.execute('PRAGMA page_size').fetchone()[0]>=8*1024*1024:
                    active_data.compact(db,self.log,self.path)
                if retry:
                    with db:db.execute("UPDATE tasks SET status='pending',due=0,error=NULL WHERE status IN ('partial','unavailable','rejected')")
                return self.refresh_status(db)
            # Only changed source members are read/normalised. Old links are
            # streamed from the existing pack; no new game-file audit.
            self.last={'status':'Applying changed game-file values','catalogue':sha}
            self.log.normal('Catalogue','REFERENCE_APPLY_START','Comparing saved changed definitions with existing reference records')
            members={}
            old_meta=self.metadata(db)
            reuse=old_meta.get('schema')=='3' and old_meta.get('catalogue')==sha and old_meta.get('game')==str(game) and old_meta.get('version_hash')==state['version_sha256']
            with db:
                if reuse:
                    db.execute("CREATE TEMP TABLE previous_replies AS SELECT key,request,status,result,error FROM tasks WHERE status IN ('observed','partial') AND result IS NOT NULL")
                active_data.clear(db)
                for table in ('exchange','task_needs','task_observations','dependencies','tasks','field_changes','fact_updates','entities','members','meta'):
                    db.execute('DELETE FROM '+table)
                for member,info,node in decoded_members(pack,gate):
                    gate.check();cat,nat=classify(member)
                    members[member]=(info,cat,nat)
                    db.execute('INSERT INTO members VALUES(?,?,?,?,?,?)',(member,info[0],info[1],cat,nat,''))
                    if node is not None:
                        for row in records(member,cat,nat,node):
                            gate.check()
                            db.execute('INSERT INTO entities VALUES(?,?,?,?,?,?,?,?,?)',(member,*row[:-1],'{}'))
                changes=active_data.compare_files(db,pack,gate,members,decoded_members,source_dicts,definition_at,records,classify,parsed,typed,integer,kids)
                changed=changes['changed'];known=changes['records']
                from collections import defaultdict
                links=defaultdict(set)
                affected=set(changed)|{x['id'] for _,x in changes['removed']}
                context_links=self.context_links(pack,gate,affected)
                for l in source_dicts(pack,'identity_links',gate) if affected else ():
                    if l['file_record'] in affected:links[l['file_record']].add((l['category'],l['identity']))
                # Reuse the exact invariant equivalences in the existing database.
                by_field={fid:(member,field,old,new) for values in changed.values() for member,fid,field,old,new in values}
                eq=defaultdict(set)
                for e in source_dicts(pack,'file_native_equivalence',gate) if by_field else ():
                    if e['field_id'] in by_field:eq[e['fact_id']].add(e['field_id'])
                symbols={x['id']:x['value'] for x in source_dicts(pack,'symbols',gate)} if members else {}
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
                        active_data.update_fact(db,pack,fact,new,self.historical_value)
                        patches.setdefault((cat,ident),{}).setdefault('descriptor',{})[accessor.split('.')[-1]]={'value':new,'status':'observed'}
                        applied.update(eq[fact['id']])
                for (cat,ident),delta in patches.items():
                    active_data.patch_document(db,pack,cat,ident,delta,'file_reconciled',self.baseline_document,self.historical_value)
                # A local price has a known currency interpretation. Update the
                # actual price, then request a sell quote only if it is needed.
                cosmetic={'userString','description','shortDescription','longDescription','icon','shortDescriptionSpecial','longDescriptionSpecial','name','id'}
                presentation=cosmetic|{'price','base_price','level','notInShop'}
                prices=set();requested=set()
                for rid,values in changed.items():
                    gate.check()
                    for member,fid,field,old,new in values:
                        rec=known.get(rid,{})
                        normalized=field[6:] if field.startswith('local/') else field
                        if rec.get('owner') and normalized in FIELDS.get(rec.get('category'),{}) and normalized not in presentation:
                            routes=context_links.get(rid,())
                            if routes:
                                for vid,cat,ident,ctx in routes:
                                    self.add(db,member,{'category':'vehicle_context','identity':vid},'context:'+dump([cat,ident,ctx,normalized]))
                                continue
                        for cat,ident in links[rid]:
                            if cat not in ITEMS|{'maps','crew_perks','vehicle_context'}:continue
                            if field in ('price','base_price') and cat in ITEMS:
                                oldprice=active_data.price_value(old,integer);newprice=active_data.price_value(new,integer)
                                baseline=self.baseline_document(cat,ident) if oldprice is not None and newprice is not None else None
                                if isinstance(baseline,dict):
                                    buy=baseline.get('base_buy')
                                    if isinstance(buy,dict) and {k:v for k,v in buy.items() if v}=={k:v for k,v in oldprice.items() if v}:
                                        money={k:None for k in buy};money.update(newprice)
                                        active_data.patch_document(db,pack,cat,ident,{'base_buy':money},'file_reconciled',self.baseline_document,self.historical_value)
                                        prices.add(fid);applied.add(fid);patches.setdefault((cat,ident),{})['base_buy']=money
                                        # The game's sell price can have a distinct
                                        # rule. Keep that request to this item.
                                        if baseline.get('base_sell') is None:continue
                            if field in cosmetic or field.startswith('local/'):continue
                            if fid in applied and field not in ('price','base_price'):continue
                            if cat=='vehicle_context' and field in presentation:continue
                            if cat=='vehicles' and field not in presentation:cat='vehicle_context'
                            task={'category':cat,'identity':ident}
                            try:shape_task(task)
                            except ValueError:continue
                            self.add(db,member,task,field);requested.add((cat,ident))
                # Update the existing price fact (not just the document).
                buy_patches={k:v['base_buy'] for k,v in patches.items() if 'base_buy' in v}
                if buy_patches:
                    for fact in source_dicts(pack,'native_fact_values',gate):
                        if symbols.get(fact['accessor'])!='item.buyPrices.itemPrice.defPrice':continue
                        k=(symbols.get(fact['category']),symbols.get(fact['identity']))
                        if k in buy_patches:active_data.update_fact(db,pack,fact,buy_patches[k],self.historical_value)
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
                            self.add(db,member,{'category':'vehicle_context','identity':str(m['vehicle_id'])},'affected stock parameters');requested.add(('vehicle_context',str(m['vehicle_id'])))
                # A new definition becomes an active file record immediately;
                # ask for its game identity only if absent in our database.
                old_names={(v['category'],v.get('nation'),v['name'].lower()) for v in known.values() if v['id']>=0}
                for member,record in changes['new_entities']:
                    cat=record['category'];target='vehicles' if cat=='vehicle_list' else cat
                    if target not in ITEMS|{'maps','crew_perks'} or not member.startswith('scripts.pkg/'):continue
                    if not native_entity_candidate(member,cat,record['name'],record['path'],record.get('local_id'),record.get('context')):continue
                    if (cat,record.get('nation'),record['name'].lower()) in old_names or (target,record.get('nation'),record['name'].lower()) in old_names:continue
                    task={'category':'resolve','identity':record['name'],'target':target,'nation':record.get('nation')}
                    try:shape_task(task)
                    except ValueError:continue
                    self.add(db,member,task,'new entity')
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
                # Reuse validated replies from this exact game build, not
                # another audit of observations we already have.
                if reuse:self.reuse_replies(db,gate,True)
                self.map_observations(db,pack,gate,symbols)
                if reuse:
                    self.reuse_replies(db,gate,False)
                    db.execute('DROP TABLE previous_replies')
                gate.check(force=True)
            active_data.compact(db,self.log,self.path)
            # Discard the obsolete request envelope after the new plan commits.
            req=self.catalogue.root.parent/'cache'/'connector'/'reference-request.json'
            if not unsafe(req) and req.is_file():req.unlink()
            out=self.refresh_status(db)
            self.log.normal('Catalogue','RECONCILIATION_PREPARED',f"Files={out['files']}; records={out['entities']}; targeted requests={out['requests']}")
            return out
    def map_observations(self,db,pack,gate,symbols=None):
        """Reuse the Collector's existing native-row -> fact -> accessor map.
        No category/name guessing, new data capture, or configuration expansion.
        """
        if not {'native_row_headers','native_field_observations','native_fact_values','symbols'}<=set(pack.sections):return
        from collections import defaultdict
        routes=defaultdict(set)
        for k,raw in db.execute("SELECT key,request FROM tasks WHERE status='pending'"):
            t=json.loads(raw);cat=t['category'];identity=t['identity']
            if cat=='resolve':continue
            routes[(cat,identity)].add(k)
            if cat=='vehicle_context':routes[('vehicles',identity)].add(k)
        if not routes:return
        if symbols is None:symbols={x['id']:x['value'] for x in source_dicts(pack,'symbols',gate)}
        headers={}
        for h in source_dicts(pack,'native_row_headers',gate):
            ks=routes.get((h['category'],str(h['identity'])))
            if ks:headers[h['id']]=(h['category'],ks)
        if not headers:return
        observations=defaultdict(list)
        for ob in source_dicts(pack,'native_field_observations',gate):
            h=headers.get(ob['native_row'])
            if h is None:continue
            accessor=symbols.get(ob['accessor']);category=symbols.get(ob['category'])
            if accessor is None or category is None:raise ValueError('Native observation symbol missing')
            for k in h[1]:observations[ob['fact_id']].append((k,h[0],category,accessor))
        if not observations:return
        count=0
        observed_id=next((i for i,v in symbols.items() if v=='observed'),None)
        for f in source_dicts(pack,'native_fact_values',gate):
            obs=observations.get(f['id'])
            if not obs:continue
            identity=symbols[f['identity']];field=symbols[f['field']]
            # An observed replacement must also carry its actual status.
            mapped=dict(f,observed_status_id=observed_id,context_label=symbols.get(f['context']))
            db.executemany('INSERT OR IGNORE INTO task_observations VALUES(?,?,?,?,?,?,?,?)',
                [(k,f['id'],rowcat,cat,identity,accessor,field,dump(mapped)) for k,rowcat,cat,accessor in obs])
            count+=len(obs)
        self.log.debug('Catalogue','REFERENCE_MAPPING_READY',f'{count} existing native field links for affected requests')

    def reuse_replies(self,db,gate,resolvers):
        sql="SELECT p.key,p.request,p.status,p.result,p.error FROM previous_replies p JOIN tasks t ON t.key=p.key WHERE t.status='pending' AND (json_extract(p.request,'$.category')='resolve')=?"
        # Use only same-build replies previously accepted and stored.
        count=0
        for k,raw,status,result,error in db.execute(sql,(int(resolvers),)):
            gate.check()
            task=json.loads(raw)
            if task_key(task)!=k:continue
            req={'tasks':[{'key':k,'task':task}]}
            db.execute('SAVEPOINT reuse_reply')
            try:
                self.apply_response(db,req,{'request':req,'results':[dict(key=k,status=status,data=json.loads(result),error=error)]},time.time())
            except (ValueError,TypeError,KeyError,sqlite3.Error) as exc:
                db.execute('ROLLBACK TO reuse_reply')
                self.log.error('Catalogue','REFERENCE_REUSE_FAILED',f"{task['category']}/{task['identity']}: saved observation could not be reused",exception=exc)
            else:count+=1
            finally:db.execute('RELEASE reuse_reply')
        if count:self.log.normal('Catalogue','REFERENCE_REUSED',f'Reused {count} saved same-build game observations')

    def observation_rows(self,db,k):
        return db.execute('SELECT fact_id,row_category,category,identity,accessor,field,fact FROM task_observations WHERE task=?',(k,)).fetchall()

    def documents(self,task,data):
        if task['category']=='vehicle_context':return {'vehicles':data['catalogue'],'vehicle_context':data['context']}
        return {task['category']:data}

    def apply_facts(self,db,task,data,mappings):
        pack=self.catalogue.pack
        docs=self.documents(task,data);base={cat:self.baseline_document(cat,task['identity']) for cat in docs}
        candidates={};conflicts=set()
        for fid,rowcat,cat,ident,accessor,field,raw in mappings:
            v=active_data.native_accessor(docs.get(rowcat),accessor,cat,ident)
            if v is active_data.MISSING:continue
            old=active_data.native_accessor(base.get(rowcat),accessor,cat,ident)
            if old is not active_data.MISSING and active_data.same(old,v) and db.execute("SELECT 1 FROM effective_rows WHERE section='native_fact_values' AND row_key=?",(dump(fid),)).fetchone() is None:continue
            if fid in candidates and not active_data.same(candidates[fid][1],v):conflicts.add(fid)
            else:candidates[fid]=(json.loads(raw),v,accessor)
        count=0;errors=[]
        for fid,(fact,v,accessor) in candidates.items():
            if fid in conflicts:
                errors.append('Conflicting observed values for '+accessor);continue
            observed_status=fact.pop('observed_status_id',None)
            fact.pop('context_label',None)
            if active_data.update_fact(db,pack,fact,v,self.historical_value,observed_status):count+=1
        return count,errors

    @staticmethod
    def reader_field_seen(doc,cat,field):
        # Exact installed-reader properties, not aliases for old incompatible facts.
        descriptor=doc.get('descriptor') or {}
        prop={('ammunition','damage/armor'):'armorDamage',('ammunition','damage/devices'):'deviceDamage',
              ('chassis','armor'):'materials',('turrets','armor'):'materials'}.get((cat,field))
        if prop:return active_data.observed(descriptor.get(prop)) is not active_data.MISSING
        if cat=='guns' and field=='turretYawLimits':
            v=descriptor.get(field)
            # _readGunLocals represents full traverse with an observed None.
            return isinstance(v,dict) and v.get('status')=='observed' and 'value' in v and v['value'] is None
        return False

    def context_links(self,pack,gate,record_ids):
        # Reuse Collector links to the precise native row and context.
        if not record_ids:return {}
        headers={r['id']:str(r['identity']) for r in source_dicts(pack,'native_row_headers',gate) if r['category']=='vehicle_context'}
        from collections import defaultdict
        out=defaultdict(set)
        for link in source_dicts(pack,'identity_links',gate):
            rid=link['file_record'];ctx=link.get('context')
            if rid in record_ids and link['native_row'] in headers and ctx and link['category'] in ('guns','turrets','chassis','engines','radios','ammunition'):
                out[rid].add((headers[link['native_row']],link['category'],str(link['identity']),ctx))
        return out

    def repair_plan(self,db,pack,gate):
        """Upgrade the existing compact database in place. Preserve applied values,
        successful requests, file evidence and account data; repair only the plan."""
        removed=0;retried=0
        with db:
            pending_context=set()
            ids={r[0] for r in db.execute("SELECT DISTINCT record_id FROM field_changes WHERE record_id>=0")}
            records_by_id={r['id']:r for r in source_dicts(pack,'file_records',gate) if r['id'] in ids and r.get('owner')} if ids else {}
            routes=self.context_links(pack,gate,set(records_by_id))
            context_fields={}
            for member,rid,field in db.execute('SELECT DISTINCT member,record_id,field FROM field_changes'):
                rec=records_by_id.get(rid);norm=field[6:] if field.startswith('local/') else field
                if not rec or norm not in FIELDS.get(rec['category'],{}) or norm in ('level','price','base_price'):continue
                for vid,cat,ident,ctx in routes.get(rid,()):
                    context_fields.setdefault((member,cat,ident,norm),set()).add((vid,cat,ident,ctx))
            for k,raw,status in db.execute('SELECT key,request,status FROM tasks').fetchall():
                gate.check()
                task=json.loads(raw)
                needs=db.execute('SELECT member,field FROM task_needs WHERE task=?',(k,)).fetchall()
                if task['category']=='resolve':
                    for member,field in needs:
                        candidates=db.execute('SELECT path,category,name,local_id,role FROM entities WHERE member=? AND lower(name)=?',(member,task['identity'].lower())).fetchall()
                        if any(native_entity_candidate(member,c,n,p,l,r) for p,c,n,l,r in candidates):continue
                        db.execute('DELETE FROM task_needs WHERE task=? AND member=?',(k,member))
                        db.execute('DELETE FROM dependencies WHERE task=? AND member=?',(k,member))
                    if not db.execute('SELECT 1 FROM dependencies WHERE task=?',(k,)).fetchone() and status!='observed':
                        db.execute('DELETE FROM task_observations WHERE task=?',(k,))
                        db.execute('DELETE FROM tasks WHERE key=?',(k,));removed+=1
                        continue
                if task['category'] in ('guns','turrets','chassis','engines','radios','ammunition') and status in ('partial','unavailable','rejected'):
                    for member,field in needs:
                        norm=field[6:] if field.startswith('local/') else field
                        contextual=context_fields.get((member,task['category'],task['identity'],norm),())
                        for vid,cat,ident,ctx in contextual:
                            nk=self.add(db,member,{'category':'vehicle_context','identity':vid},'context:'+dump([cat,ident,ctx,norm]))
                            pending_context.add(nk)
                        if contextual:db.execute('DELETE FROM task_needs WHERE task=? AND member=? AND field=?',(k,member,field))
                # local/* is raw provenance retained by the Collector; never
                # request it as a literal shared native descriptor attribute.
                db.execute("DELETE FROM task_needs WHERE task=? AND field LIKE 'local/%'",(k,))
                if task['category']!='resolve' and status in ('partial','unavailable','rejected') and needs:
                    db.execute('DELETE FROM dependencies WHERE task=? AND NOT EXISTS(SELECT 1 FROM task_needs n WHERE n.task=dependencies.task AND n.member=dependencies.member)',(k,))
                    if not db.execute('SELECT 1 FROM dependencies WHERE task=?',(k,)).fetchone():
                        db.execute('DELETE FROM task_observations WHERE task=?',(k,))
                        db.execute('DELETE FROM tasks WHERE key=?',(k,));removed+=1
                        continue
                if status in ('partial','unavailable','rejected'):
                    db.execute("UPDATE tasks SET status='pending',due=0,error=NULL WHERE key=?",(k,));retried+=1
            for k in pending_context:
                db.execute("UPDATE tasks SET status='pending',due=0,error=NULL WHERE key=?",(k,))
                db.execute('DELETE FROM task_observations WHERE task=?',(k,))
            if pending_context:self.map_observations(db,pack,gate)
            db.execute('DELETE FROM exchange')
            db.execute("UPDATE meta SET value=? WHERE key='schema'",(str(SCHEMA),))
            gate.check(force=True)
        self.log.normal('Catalogue','REFERENCE_PLAN_REPAIRED',f'Invalid identity requests removed={removed}; outstanding requests retried={retried}; applied data retained')

    def required_missing(self,task,data,fields,mappings):
        cat=task['category'];docs=self.documents(task,data)
        if cat=='resolve':return []
        missing=[]
        fields=set(fields)
        def seen(doc,accessor,category=cat,identity=task['identity']):
            return active_data.native_accessor(doc,accessor,category,identity) is not active_data.MISSING
        if cat=='vehicle_context':
            ctx=docs['vehicle_context']
            # The old Connector's partial flag includes unrelated fitting and
            # configuration lists. Only the information needed here matters.
            if not isinstance(ctx.get('stock_parameters'),dict) or not ctx['stock_parameters']:missing.append('stock.parameter_provider: no calculated parameters')
            if not isinstance(ctx.get('stock_modules'),dict) or not ctx['stock_modules']:missing.append('stock.descriptor.modules: no stock module identities')
            if fields & {'unlocks','new entity'}:
                edges=data.get('research_edges')
                if not isinstance(edges,list):missing.append('research edges unavailable')
                elif any(isinstance(e,dict) and e.get('status') not in (None,'observed_tuple') for e in edges):
                    missing.append('research edges contain unresolved targets/costs')
            for field in sorted(fields):
                if not field.startswith('context:'):continue
                mc,mid,context,mf=json.loads(field[8:])
                candidates=[accessor for _,rc,c,i,accessor,f,raw in mappings if rc=='vehicle_context' and c==mc and i==mid and f==mf and json.loads(raw).get('context_label')==context]
                valid=False
                for accessor in candidates:
                    if seen(ctx,accessor,mc,mid):valid=True;break
                    prop={('ammunition','damage/armor'):'armorDamage',('ammunition','damage/devices'):'deviceDamage',('chassis','armor'):'materials',('turrets','armor'):'materials'}.get((mc,mf))
                    if prop and seen(ctx,accessor.rsplit('.',1)[0]+'.'+prop,mc,mid):valid=True;break
                if not valid:missing.append(context+'/'+mf+': required contextual observation unavailable' if candidates else context+'/'+mf+': no proven native accessor')
            return missing
        doc=docs[cat]
        for field in sorted(fields):
            if field in ('price','base_price'):
                if not isinstance(doc.get('base_buy'),dict):missing.append('item.buyPrices.itemPrice.defPrice unavailable')
                baseline=self.baseline_document(cat,task['identity'])
                if isinstance(baseline,dict) and baseline.get('base_sell') is not None and not isinstance(doc.get('base_sell'),dict):missing.append('item.sellPrices.itemPrice.defPrice unavailable')
                continue
            if field in ('new entity','native record'):
                if cat in ('maps','crew_perks'):
                    if not doc.get('definition'):missing.append('native definition unavailable')
                elif cat!='vehicles' and not doc.get('descriptor'):missing.append('item.descriptor unavailable')
                continue
            relevant=[(rc,c,ident,accessor) for _,rc,c,ident,accessor,f,_ in mappings if f==field]
            if relevant:
                if not any(seen(docs.get(rc),accessor,c,ident) for rc,c,ident,accessor in relevant) and not self.reader_field_seen(doc,cat,field):missing.append(field+': '+', '.join(sorted({v[3] for v in relevant}))+' unavailable')
            else:
                access={'level':'item.level','damage/armor':'item.descriptor.damage','unlocks':'item.descriptor.unlocksDescrs'}.get(field,'item.descriptor.'+field)
                if cat=='maps':access='ArenaType.g_cache[key].'+field
                elif cat=='crew_perks':access='tankmen.getSkillsConfig().getSkill(name).'+field
                if not seen(doc,access) and not seen(doc,'item.'+field) and not self.reader_field_seen(doc,cat,field):missing.append(field+': no observed value at '+access)
        return missing

    def response_errors(self,data):
        out=[]
        if not isinstance(data,dict):return out
        if data.get('research_error'):out.append('research: '+str(data['research_error']))
        for section,doc in [('record',data),('catalogue',data.get('catalogue')),('context',data.get('context'))]:
            if not isinstance(doc,dict):continue
            errors=doc.get('field_errors')
            if not isinstance(errors,dict):continue
            for path,detail in sorted(errors.items()):
                if isinstance(detail,dict):
                    out.append(section+'/'+str(path)+': '+str(detail.get('exception') or detail.get('status') or 'unavailable')+(' — '+str(detail['message']) if detail.get('message') else ''))
                else:out.append(section+'/'+str(path)+': '+str(detail))
        return out

    def queue_suitability(self,requests,cancel=None,expected=None):
        """Bounded exact requests; fence a detached worker against newer input."""
        if not self.path.exists():return
        from .suitability_cache import overlay_stamp,live_overlay,check_cancel
        stamp=overlay_stamp(self.path)
        if expected is not None:
            if expected[0]!=self.catalogue.sha or live_overlay(self.path,expected[0],cancel)[0]!=expected[1] or overlay_stamp(self.path)!=stamp:return
        while not self.lock.acquire(timeout=.05):check_cancel(cancel)
        try:
            check_cancel(cancel)
            if expected is not None and (expected[0]!=self.catalogue.sha or overlay_stamp(self.path)!=stamp):return
            with closing(self.connect()) as db:
                meta=self.active(db)
                if not meta or not self.active(db,Path(meta['game'])):return
                if db.execute("SELECT 1 FROM tasks WHERE status='pending' AND json_extract(request,'$.category')!='configurations' LIMIT 1").fetchone():return
                count=db.execute("SELECT count(*) FROM tasks WHERE status='pending' AND json_extract(request,'$.category')='configurations'").fetchone()[0]
                added=0
                for task in requests:
                    if count+added>=32 or (cancel is not None and cancel.is_set()):break
                    if task.get('category')!='configurations':continue
                    shape_task(task);key=task_key(task)
                    added+=db.execute("INSERT OR IGNORE INTO tasks(key,request,status) VALUES(?,?,'pending')",(key,dump(task))).rowcount
                if added:db.commit();self.refresh_status(db)
        finally:self.lock.release()
    def apply_response(self,db,request,response,now):
        if not isinstance(response,dict) or set(response)!={'request','results'} or response['request']!=request:raise ValueError('Wrong reference response')
        results=response['results'];tasks=request['tasks']
        if not isinstance(results,list) or len(results)!=len(tasks):raise ValueError('Incomplete reference response')
        # Verify every envelope and native identity before accepting any data.
        for item,result in zip(tasks,results):
            if not isinstance(result,dict) or set(result)!={'key','status','data','error'} or result['key']!=item['key'] or result['status'] not in TERMINAL:raise ValueError('Invalid reference result')
            task=item['task'];status=result['status'];data=result['data'];error=result['error'];cat=task['category'];ident=task['identity']
            if error is not None and (not isinstance(error,str) or len(error)>160):raise ValueError('Invalid reference error for '+cat+'/'+ident)
            if status in ('observed','partial'):
                if not isinstance(data,dict):raise ValueError('Invalid reference observation for '+cat+'/'+ident)
                if cat=='vehicle_context':
                    if data.get('vehicle_id')!=int(ident) or not isinstance(data.get('catalogue'),dict) or not isinstance(data.get('context'),dict):raise ValueError('Wrong vehicle response for '+ident)
                    if (data['catalogue'].get('identity') or {}).get('intCD',{}).get('value')!=int(ident) or data['context'].get('vehicle_id')!=int(ident):raise ValueError('Wrong native vehicle identity for '+ident)
                elif cat=='configurations':
                    if data.get('modules')!=task['modules'] or data.get('status')!='calculated' or data.get('legality') not in ('native_component_checks_passed_load_unverified','native_component_checks_passed') or not isinstance(data.get('parameters'),dict) or not data['parameters']:raise ValueError('Wrong configuration response')
                elif cat=='resolve':
                    ids=data.get('identities')
                    if not isinstance(ids,list) or not ids or len(ids)!=len(set(ids)) or (task['target']!='maps' and len(ids)!=1) or any(task_for(task['target'],v) is None for v in ids):raise ValueError('Unresolved native identity: '+ident)
                elif cat in ITEMS:
                    if (data.get('identity') or {}).get('intCD',{}).get('value')!=int(ident):raise ValueError('Wrong item response for '+cat+'/'+ident)
                elif cat=='maps':
                    if data.get('map_id')!=int(ident):raise ValueError('Wrong map response for '+ident)
                elif cat=='crew_perks':
                    if data.get('name')!=ident:raise ValueError('Wrong perk response for '+ident)
                else:raise ValueError('Unexpected maintenance request category '+cat)
            elif data is not None and not isinstance(data,dict):raise ValueError('Invalid unavailable result for '+cat+'/'+ident)
        for item,result in zip(tasks,results):
            k=item['key'];task=item['task'];status=result['status'];data=result['data'];error=result['error']
            cat=task['category'];ident=task['identity'];pack=self.catalogue.pack
            if cat=='configurations':
                db.execute('UPDATE tasks SET status=?,result=?,error=? WHERE key=? AND status=?',(status,dump(data) if status=='observed' else None,error,k,'pending'))
                continue
            reasons=db.execute('SELECT member,field FROM task_needs WHERE task=? ORDER BY member,field',(k,)).fetchall()
            fields=sorted({f for _,f in reasons}) or ['native record']
            missing=[];updates=0
            if status in ('observed','partial'):
                if cat=='resolve':
                    for v in data['identities']:
                        target='vehicle_context' if task['target']=='vehicles' else task['target']
                        child=task_for(target,v)
                        if child is None:raise ValueError('Invalid resolved identity')
                        for member,_ in reasons:self.add(db,member,child,'new entity')
                    status='observed'
                else:
                    mappings=self.observation_rows(db,k)
                    missing=self.required_missing(task,data,fields,mappings)
                    quality='native_partial' if missing else 'native_reconciled'
                    # A per-item savepoint protects the other valid replies
                    # when one native document has an ambiguous/missing map.
                    db.execute('SAVEPOINT apply_native')
                    try:
                        if cat=='vehicle_context':
                            active_data.patch_document(db,pack,'vehicles',ident,data['catalogue'],quality,self.baseline_document,self.historical_value)
                            active_data.patch_document(db,pack,'vehicle_context',ident,data['context'],quality,self.baseline_document,self.historical_value)
                            if isinstance(data.get('research_edges'),list):
                                active_data.patch_document(db,pack,'research',ident,{'edges':data['research_edges']},quality,self.baseline_document,self.historical_value)
                        else:
                            active_data.patch_document(db,pack,cat,ident,data,quality,self.baseline_document,self.historical_value)
                        updates,conflicts=self.apply_facts(db,task,data,mappings);missing.extend(conflicts)
                    except (ValueError,KeyError,TypeError,sqlite3.Error) as exc:
                        db.execute('ROLLBACK TO apply_native')
                        missing.append('Database mapping/application failed: '+str(exc))
                        self.log.error('Catalogue','REFERENCE_MAPPING_FAILED',cat+'/'+ident,exception=exc)
                    finally:db.execute('RELEASE apply_native')
                    status='partial' if missing else 'observed'
            else:missing.append(error or 'Connector returned '+status+' without the required information')
            summary='; '.join(missing) if missing else None
            # Only the resolved identity list is useful as a separate result.
            # Native values have already been applied to the shared database.
            stored=dump(data) if cat=='resolve' and status=='observed' else None
            db.execute('UPDATE tasks SET status=?,result=?,error=? WHERE key=? AND status=?',(status,stored,summary,k,'pending'))
            title=f'{cat}/{ident}; required: {", ".join(fields)}; sources: {", ".join(sorted({m for m,_ in reasons}))}'
            if missing:
                details=self.response_errors(data)
                self.log.error('Catalogue','REFERENCE_REQUEST_INCOMPLETE',title+'; '+summary+('; native probe errors: '+'; '.join(details) if details else ''))
            else:
                self.log.debug('Catalogue','REFERENCE_REQUEST_APPLIED',title+f'; changed native facts: {updates}; required information received')
        db.execute('DELETE FROM exchange')

    def exchange(self,folder,game,metadata,snapshot,now,cancel):
        from .connector import read_bytes,obj,atomic_bytes
        if cancel.is_set() or not self.path.exists():return
        game=game_candidate(game)
        if game is None or metadata['version'] not in ('0.1.8','0.1.9','0.1.10','0.1.11','0.1.12'):return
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
                            self.apply_response(db,request,reply,now)
                            if any(x['task']['category']=='resolve' for x in request['tasks']):
                                # A resolved identity may already exist in the
                                # pre-filled catalogue. Reuse its exact map.
                                self.map_observations(db,self.catalogue.pack,Gate(cancel,lambda:True,lambda:True))
                            request=None;reply_accepted=True
                            self.log.debug('Catalogue','REFERENCE_RESPONSE_ACCEPTED','Targeted game information saved')
                    if request:
                        # A restart or interrupted file write must not strand a
                        # persisted request. Restore its exact envelope.
                        encoded=dump(request).encode('ascii')
                        if not req_path.exists() or read_bytes(req_path,512*1024)!=encoded:atomic_bytes(req_path,encoded)
                        return
                elif request:
                    for item in request['tasks']:
                        self.log.debug('Catalogue','REFERENCE_REQUEST_DEFERRED',f"{item['task']['category']}/{item['task']['identity']}: request expired or garage session changed")
                        # Session transitions/queue pauses are not failed native
                        # calls. Retain the task and back off without discarding it.
                        db.execute("UPDATE tasks SET due=?,error='Request expired or session changed' WHERE key=? AND status='pending'",(now+min(120,10*max(1,db.execute('SELECT attempts FROM tasks WHERE key=?',(item['key'],)).fetchone()[0])),item['key']))
                    db.execute('DELETE FROM exchange');request=None
                selected=db.execute("SELECT key,request FROM tasks WHERE status='pending' AND due<=? AND (json_extract(request,'$.category')!='configurations' OR ?='0.1.12') ORDER BY CASE WHEN json_extract(request,'$.category')='vehicle_context' THEN 0 WHEN json_extract(request,'$.category')='resolve' THEN 1 WHEN json_extract(request,'$.category')='configurations' THEN 3 WHEN json_extract(request,'$.category')='fitting' THEN 4 ELSE 2 END,key LIMIT 16",(now,metadata['version'])).fetchall()
                if selected:
                    request=dict(schema=1,id=uuid4().hex,revision=snapshot['revision'],expires=now+180,tasks=[dict(key=k,task=json.loads(v)) for k,v in selected],**binding)
                    db.execute('INSERT OR REPLACE INTO exchange VALUES(1,?)',(dump(request),))
                    db.executemany('UPDATE tasks SET attempts=attempts+1 WHERE key=?',[(k,) for k,_ in selected])
            out=self.refresh_status(db)
            if reply_accepted:
                self.log.normal('Catalogue','RECONCILIATION_PROGRESS',f"Completed={out['observed']}; waiting={out['waiting']}; incomplete={out['review']}; files unresolved={out['pending_members']}")
                if not out['waiting']:
                    active_data.compact(db,self.log,self.path)
                    self.log.normal('Catalogue','REFERENCE_UPDATE_FINISHED',out['status'])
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
                pack=self.catalogue.pack
                return {'quality':'file_observed','records':[dict(id=i,record_id=rid,field=f,path=p,old=active_data.value(db,pack,json.loads(o),self.historical_value),new=active_data.value(db,pack,json.loads(n),self.historical_value) if n is not None else None,status=s) for i,rid,f,p,o,n,s in db.execute('SELECT id,record_id,field,path,old_value,new_value,status FROM field_changes WHERE member=? ORDER BY id LIMIT ? OFFSET ?',(identity,limit,offset))]}
            if category=='file':
                m=db.execute('SELECT sha,change_type,category,nation,note FROM members WHERE member=?',(identity,)).fetchone()
                if m is None:return {'quality':'historical_or_unknown','records':[]}
                # The saved compressed XML is already in the existing
                # QMPACK. Decode it on demand rather than storing it again.
                parts=self.catalogue.pack.lookup(INDEX,[identity],1000)
                fields=[]
                if parts and m[1]!='removed':
                    node=json.loads(''.join(p['definition_json_part'] for p in parts))
                    fields=[dict(path=p,category=c,nation=n,name=name,owner=o,local_id=i,role=role,fields=v) for p,c,n,name,o,i,role,v in records(identity,m[2],m[3],node)]
                    fields=sorted(fields,key=lambda v:(v['path'],v['category']))[offset:offset+limit]
                return dict(quality='file_observed',sha256=m[0],change=m[1],category=m[2],nation=m[3],note=m[4],records=fields)
            doc=active_data.read_document(db,self.catalogue.pack,category,identity,self.baseline_document,self.historical_value)
            if doc:
                data=doc[0]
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
