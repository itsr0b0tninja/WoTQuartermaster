"""Apply local changes to the shared reference database, not a change report.
The pre-filled pack is the base; active replacements are committed in the
existing reference-current.sqlite3 transaction. No game data is embedded.
"""
import json, re, hashlib, zlib
from collections import defaultdict


def j(v):
    return json.dumps(v, ensure_ascii=True, sort_keys=True, separators=(',', ':'), allow_nan=False)


def initialize(db):
    db.executescript('''
        CREATE TABLE IF NOT EXISTS effective_rows(section TEXT NOT NULL, row_key TEXT NOT NULL, first_key TEXT NOT NULL, row_json TEXT, PRIMARY KEY(section,row_key));
        CREATE INDEX IF NOT EXISTS effective_source ON effective_rows(section,first_key);
        CREATE TABLE IF NOT EXISTS effective_indices(name TEXT NOT NULL,row_key TEXT NOT NULL,row_json TEXT NOT NULL,PRIMARY KEY(name,row_key));
        CREATE TABLE IF NOT EXISTS compact_values(id INTEGER PRIMARY KEY,sha TEXT NOT NULL UNIQUE,payload BLOB NOT NULL);
        CREATE TABLE IF NOT EXISTS effective_sequence(section TEXT PRIMARY KEY,next_id INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS effective_documents(category TEXT NOT NULL,identity TEXT NOT NULL,data TEXT NOT NULL,quality TEXT NOT NULL,PRIMARY KEY(category,identity));
    ''')


def clear(db):
    for table in ('effective_rows','effective_indices','effective_documents','effective_sequence','compact_values'):
        db.execute('DELETE FROM '+table)


def row_key(section,r):
    if section=='native_document_parts':return j([r['row_id'],r['ordinal']])
    if section=='native_document_fallback':return j(r['row_id'])
    return j(r.get('id',r.get('__original_rowid__')))


def put(db,pack,section,row,deleted=False):
    first=pack.sections[section][2][0] if section in pack.sections else {'value_pool':'id','file_sources':'id','file_records':'id','data_file_fields':'record_id','native_row_headers':'id','native_document_parts':'row_id'}.get(section,'id')
    db.execute('INSERT OR REPLACE INTO effective_rows VALUES(?,?,?,?)',(section,row_key(section,row),j(row[first]),None if deleted else j(row)))


def new_id(db,section):
    # Negative IDs are local-only; original positive IDs stay stable.
    db.execute('INSERT OR IGNORE INTO effective_sequence VALUES(?,-1)',(section,))
    k=db.execute('SELECT next_id FROM effective_sequence WHERE section=?',(section,)).fetchone()[0]
    db.execute('UPDATE effective_sequence SET next_id=? WHERE section=?',(k-1,section))
    return k


def pooled(db,pack,value):
    raw=j(value).encode('utf-8');h=hashlib.sha256(raw).hexdigest()
    row=db.execute('SELECT id FROM compact_values WHERE sha=?',(h,)).fetchone()
    if row is not None:return row[0]
    k=new_id(db,'value_pool')
    db.execute('INSERT INTO compact_values VALUES(?,?,?)',(k,h,zlib.compress(raw,6)))
    return k


def pool_text(db,k):
    row=db.execute('SELECT sha,payload FROM compact_values WHERE id=?',(k,)).fetchone()
    if row is None:raise ValueError('Missing local pooled value '+str(k))
    raw=zlib.decompress(row[1])
    if hashlib.sha256(raw).hexdigest()!=row[0]:raise ValueError('Local value checksum mismatch')
    return raw.decode('utf-8')


def same(a,b):
    # The Master Collector preserves booleans separately from numbers.
    if type(a) is bool or type(b) is bool:return type(a) is type(b) and a==b
    if isinstance(a,dict) and isinstance(b,dict):return a.keys()==b.keys() and all(same(a[k],b[k]) for k in a)
    if isinstance(a,list) and isinstance(b,list):return len(a)==len(b) and all(same(x,y) for x,y in zip(a,b))
    return a==b


def value(db,pack,k,baseline):
    if k is None:return None
    if type(k) is int and k<0:return json.loads(pool_text(db,k))
    return baseline(pack,k)


def source(db,pack,section,first,limit=100):
    if type(limit) is not int or not 1<=limit<=1000:raise ValueError('Invalid source query limit')
    if section=='value_pool' and type(first) is int and first<0:
        return [{'id':first,'value':pool_text(db,first)}]
    old=pack.source_rows(section,first,limit) if section in pack.sections else []
    replacements=dict(db.execute('SELECT row_key,row_json FROM effective_rows WHERE section=? AND first_key=?',(section,j(first))))
    out=[]
    for row in old:
        k=row_key(section,row)
        if k in replacements:
            value=replacements.pop(k)
            if value is not None:out.append(json.loads(value))
        else:out.append(row)
    out.extend(json.loads(v) for v in replacements.values() if v is not None)
    if section in pack.sections:
        sort=pack.sections[section][2]
        out.sort(key=lambda r:tuple((r.get(k) is not None,r.get(k)) for k in sort))
    elif section=='native_document_parts':out.sort(key=lambda r:r['ordinal'])
    return out[:limit]


def index_add(db,name,row):
    db.execute('INSERT OR REPLACE INTO effective_indices VALUES(?,?,?)',(name,j(row),j(row)))


# Existing retrieval tables point to source IDs, not copies of values.
INDEX_SOURCE={'file_member':('file_sources','id'),'file_identity':('file_records','id'),'file_source_records':('file_records','id'),'file_field_id':('data_file_fields','id'),'file_source_fields':('data_file_fields','id'),'definition_member':('data_definitions','id'),'native_catalogue':('native_row_headers','id'),'native_semantic':('native_fact_values','id')}


def lookup(db,pack,name,values,limit=100):
    if type(limit) is not int or not 1<=limit<=1000:raise ValueError('Invalid lookup limit')
    old=pack.lookup(name,values,limit) if name in pack.indices else []
    if name not in INDEX_SOURCE:return old
    section,pk=INDEX_SOURCE[name]
    keys=pack.indices[name][1] if name in pack.indices else {'native_catalogue':['category','identity','id'],'file_member':['member','id'],'file_identity':['category','name','nation','local_id','id'],'file_source_records':['source_id','id'],'file_field_id':['id','record_id'],'file_source_fields':['source_id','record_id','id'],'definition_member':['member','id']}.get(name,[])
    out=[];seen=set()
    for row in old:
        k=row[pk];replacement=db.execute('SELECT row_json FROM effective_rows WHERE section=? AND row_key=?',(section,j(k))).fetchone()
        if replacement:
            if replacement[0] is None:continue
            changed=json.loads(replacement[0])
            # Native semantic index keys are the original decoded symbols;
            # the fact source row uses integer symbol IDs. Never replace keys.
            if name=='native_semantic':
                if 'value_id' in row:row=dict(row,value_id=changed['value_id'])
                if 'status' in row and 'status' in changed:
                    if type(row['status']) is int:row['status']=changed['status']
                    elif 'symbols' in pack.sections:
                        sym=pack.source_rows('symbols',changed['status'],1)
                        if sym:row['status']=sym[0]['value']
            else:row={c:changed.get(c,row.get(c)) for c in keys}
        if [row.get(c) for c in keys[:len(values)]]==list(values):out.append(row);seen.add(k)
    for (encoded,) in db.execute('SELECT row_json FROM effective_indices WHERE name=?',(name,)):
        row=json.loads(encoded)
        tomb=db.execute('SELECT row_json FROM effective_rows WHERE section=? AND row_key=?',(section,j(row[pk]))).fetchone()
        if tomb and tomb[0] is None:continue
        if row[pk] not in seen and [row.get(c) for c in keys[:len(values)]]==list(values):out.append(row);seen.add(row[pk])
    return out[:limit]


def add_indices(db,section,row):
    for name,(table,pk) in INDEX_SOURCE.items():
        if table!=section or name=='native_semantic':continue
        cols={'native_catalogue':['category','identity','id'],'file_member':['member','id'],'file_identity':['category','name','nation','local_id','id'],'file_source_records':['source_id','id'],'file_field_id':['id','record_id'],'file_source_fields':['source_id','record_id','id'],'definition_member':['member','id']}[name]
        index_add(db,name,{c:row.get(c) for c in cols})


def replace_field(db,pack,row,value):
    new=dict(row,value_json=pooled(db,pack,value))
    put(db,pack,'data_file_fields',new)
    return new


def local_price(node,integer,kids):
    # Master Collector semantic_v03.price: a price value plus optional
    # currency child; do not guess unsupported or mixed currencies.
    if node is None:return None
    v=integer(node.get('value'))
    currencies=[x.get('name') for x in kids(node) if x.get('name') in ('gold','crystal','eventCoin','bpcoin','equipCoin')]
    if v is None or len(currencies)>1:return None
    return {currencies[0] if currencies else 'credits':v}


def price_value(value,integer):
    if isinstance(value,dict) and 'children' not in value and value and all(k in ('credits','gold','crystal','eventCoin','bpcoin','equipCoin') for k in value):
        return value if all(integer(v) is not None for v in value.values()) else None
    if isinstance(value,dict):
        return local_price(value,integer,lambda n:n.get('children',[]))
    amount=integer(value)
    return {'credits':amount} if amount is not None else None


def merge(old,new):
    # A failed/optional probe is not evidence of a change. Keep the
    # previously stored value until an actual replacement is observed.
    if new is None:return old
    if isinstance(new,dict):
        if 'status' in new and 'value' in new:
            return new if new.get('status')=='observed' and new['value'] is not None else old
        if not isinstance(old,dict):old={}
        out=dict(old)
        for k,v in new.items():
            if k in ('field_errors','fitting_vehicles','configuration_error','fitting_error'):continue
            if k in ('base_buy','base_sell') and isinstance(v,dict):
                # The observed currency breakdown is a complete value.
                out[k]=v
            elif k=='turretYawLimits' and isinstance(v,dict) and v.get('status')=='observed' and 'value' in v and v['value'] is None:out[k]=v
            elif v is not None:out[k]=merge(out.get(k),v)
        return out
    if isinstance(new,list) and isinstance(old,list) and len(new)==len(old):
        def identity(x):
            if not isinstance(x,dict):return None
            for k in ('compactDescr','intCD','shell_id'):
                if k in x:
                    v=x[k];return v.get('value') if isinstance(v,dict) else v
            if isinstance(x.get('turret'),dict):return identity(x['turret'])
            return None
        return [merge(o if identity(o)==identity(n) else None,n) for o,n in zip(old,new)]
    return new


def read_document(db,pack,cat,ident,baseline,baseline_value):
    row=db.execute('SELECT data,quality FROM effective_documents WHERE category=? AND identity=?',(cat,ident)).fetchone()
    if row is None:return None
    marker=json.loads(row[0]);old=baseline(cat,ident)
    if 'delta' in marker:
        return merge(old,value(db,pack,marker['delta'],baseline_value)),row[1]
    if 'fallback' in marker:
        r=source(db,pack,'native_document_fallback',marker['fallback'],1)
        if not r:raise ValueError('Missing updated document')
        return value(db,pack,r[0]['value_id'],baseline_value),row[1]
    rid=marker['parts'];out=dict(old or {})
    # Read only changed parts from the sparse database, not a second copy
    # of the original native record.
    for (encoded,) in db.execute("SELECT row_json FROM effective_rows WHERE section='native_document_parts' AND first_key=? AND row_json IS NOT NULL",(j(rid),)):
        p=json.loads(encoded)
        out[json.loads(p['key_json'])]=value(db,pack,p['value_id'],baseline_value)
    return out,row[1]


def patch_document(db,pack,cat,ident,data,quality,baseline,baseline_value):
    prior=read_document(db,pack,cat,ident,baseline,baseline_value)
    original=baseline(cat,ident)
    old=prior[0] if prior is not None else original
    current=merge(old,data)
    if not isinstance(current,dict):raise ValueError('Invalid native document')
    # No row is written merely because the game returned a second copy.
    changed={k:v for k,v in current.items() if not isinstance(old,dict) or k not in old or not same(old[k],v)}
    if not changed and prior is not None:return current
    if 'native_row_headers' not in pack.sections:
        delta={k:v for k,v in current.items() if not isinstance(original,dict) or k not in original or not same(original[k],v)}
        marker={'delta':pooled(db,pack,delta)}
    else:
        headers=lookup(db,pack,'native_catalogue',[cat,ident],100)
        if len(headers)>1:raise ValueError('Ambiguous native document: '+cat+'/'+ident)
        if not headers:
            rid=new_id(db,'native_row_headers')
            header=dict(id=rid,category=cat,identity=ident,filename='local-reference',line_number=0,has_document=1,status='current')
            put(db,pack,'native_row_headers',header);add_indices(db,'native_row_headers',header)
        else:rid=headers[0]['id']
        prior_parts=source(db,pack,'native_document_parts',rid,1000)
        fallback=source(db,pack,'native_document_fallback',rid,1)
        if fallback and not prior_parts:
            if changed:put(db,pack,'native_document_fallback',dict(fallback[0],value_id=pooled(db,pack,current)))
            marker={'fallback':rid}
        else:
            by_key={json.loads(r['key_json']):r for r in prior_parts}
            ordinal=max((r['ordinal'] for r in prior_parts),default=-1)+1
            # New records contain all supplied fields. Existing records
            # retain their original part IDs and only replace changed parts.
            for k,v in changed.items():
                part=by_key.get(k)
                if part is None:
                    part=dict(row_id=rid,ordinal=ordinal,key_json=j(k));ordinal+=1
                put(db,pack,'native_document_parts',dict(part,value_id=pooled(db,pack,v)))
            marker={'parts':rid}
    db.execute('INSERT OR REPLACE INTO effective_documents VALUES(?,?,?,?)',(cat,ident,j(marker),quality))
    return current


def update_fact(db,pack,fact,new,baseline_value=None,observed_status=None):
    old=source(db,pack,'native_fact_values',fact['id'],1)
    if old:fact=old[0]
    status=fact['status'] if observed_status is None else observed_status
    equal=baseline_value is not None and same(value(db,pack,fact['value_id'],baseline_value),new)
    if equal and status==fact['status']:return False
    put(db,pack,'native_fact_values',dict(fact,status=status,value_id=fact['value_id'] if equal else pooled(db,pack,new)))
    return True


MISSING=object()


def observed(v):
    if isinstance(v,dict) and 'status' in v and 'value' in v:
        if v['status']!='observed':return MISSING
        v=v['value']
    if v is None or v=='' or isinstance(v,dict) and ('raw' in v or v.get('nonfinite')):return MISSING
    return v


def native_accessor(doc,accessor,category,identity):
    """The exact accessor forms emitted by Master Collector 0.8.1.
    Context module/shot identities are checked before any field is used.
    An unfamiliar or missing path is never guessed.
    """
    if not isinstance(doc,dict):return MISSING
    fixed={'item.buyPrices.itemPrice.defPrice':'base_buy','item.sellPrices.itemPrice.defPrice':'base_sell',
           'item.getKpi()':'kpi','item.getVehicleLevelRange()':'vehicle_level_range',
           'tankmen.ROLES_BY_SKILLS.get(name)':'roles','skill.params':'params','skill.kpi':'kpi','supplemental_perk(name)':'presentation'}
    if accessor in fixed:return observed(doc.get(fixed[accessor]))
    if accessor.startswith('item.descriptor.'):
        field=accessor[len('item.descriptor.'):];v=(doc.get('descriptor') or {}).get(field)
        if field=='turretYawLimits' and isinstance(v,dict) and v.get('status')=='observed' and 'value' in v and v['value'] is None:return None
        return observed(v)
    if accessor.startswith('item.'):
        k=accessor[len('item.'):]
        x=observed((doc.get('identity') or {}).get(k))
        return observed((doc.get('rules') or {}).get(k)) if x is MISSING else x
    for prefix in ('ArenaType.g_cache[key].','tankmen.getSkillsConfig().getSkill(name).'):
        if accessor.startswith(prefix):return observed((doc.get('definition') or {}).get(accessor[len(prefix):]))
    if accessor.startswith('stock.parameter_provider.'):
        return observed((doc.get('stock_parameters') or {}).get(accessor[len('stock.parameter_provider.'):]))
    prefix='stock.descriptor.type.'
    if not accessor.startswith(prefix):return MISSING
    path=accessor[len(prefix):]
    m=re.fullmatch(r'(chassis|engines|radios|fuelTanks)\[(\d+)\]\.(.+)',path)
    try:
        if m:
            obj=doc['modules'][m[1]][int(m[2])];field=m[3]
        else:
            m=re.fullmatch(r'turrets\[(\d+)\]\[(\d+)\](?:\.(guns|secondaryGuns)\[(\d+)\])?\.(.+)',path)
            if not m:return observed((doc.get('type') or {}).get(path))
            entry=doc['turret_groups'][int(m[1])][int(m[2])]
            obj=entry['turret'] if m[3] is None else entry['guns' if m[3]=='guns' else 'secondary_guns'][int(m[4])]
            field=m[5]
        shot=re.fullmatch(r'shots\[(\d+)\]\.shot\.(.+)',field)
        if shot:
            s=obj['shots'][int(shot[1])]
            if str(s.get('shell_id'))!=str(identity):return MISSING
            return observed(s['shot'].get(shot[2]))
        if str(observed(obj.get('compactDescr')))!=str(identity):return MISSING
        v=obj.get(field)
        if field=='turretYawLimits' and isinstance(v,dict) and v.get('status')=='observed' and 'value' in v and v['value'] is None:return None
        return observed(v)
    except (TypeError,KeyError,IndexError,AttributeError):return MISSING


def compact(db,log,path):
    size=db.execute('PRAGMA page_size').fetchone()[0]
    free=db.execute('PRAGMA freelist_count').fetchone()[0]*size
    before=db.execute('PRAGMA page_count').fetchone()[0]*size
    if free>=8*1024*1024 and free>=before//8:
        try:db.execute('VACUUM')
        except Exception as exc:log.error('Catalogue','REFERENCE_COMPACTION_FAILED','Changed values saved; unused space could not be reclaimed',exception=exc)
    after=db.execute('PRAGMA page_count').fetchone()[0]*size
    log.normal('Catalogue','REFERENCE_STORAGE',f'Active reference changes: {after:,} bytes; reclaimed {before-after:,} bytes; unique local values {db.execute("SELECT count(*) FROM compact_values").fetchone()[0]}; compressed value payload {db.execute("SELECT coalesce(sum(length(payload)),0) FROM compact_values").fetchone()[0]:,} bytes')

def load_pool(pack,rows,gate,ids):
    import hashlib
    out={r['id']:json.loads(r['value']) for r in rows(pack,'value_pool',gate) if r['id'] in ids and r['value']!=''}
    large={r['value_id']:r for r in rows(pack,'nested_values',gate) if r['value_id'] in ids}
    if large:
        parts=defaultdict(list)
        for p in rows(pack,'nested_parts',gate):
            if p['value_id'] in large:parts[p['value_id']].append((p['ordinal'],p['chunk_id']))
        wanted={i for ps in parts.values() for _,i in ps}
        chunks={r['id']:r['chunk'] for r in rows(pack,'nested_chunks',gate) if r['id'] in wanted}
        for i,meta in large.items():
            raw=''.join(chunks[k] for _,k in sorted(parts[i])).encode('utf-8')
            if len(raw)!=meta['raw_bytes'] or hashlib.sha256(raw).hexdigest()!=meta['raw_sha256']:raise ValueError('Pooled value checksum mismatch')
            out[i]=json.loads(raw)
    return out


def compare_files(db,pack,gate,members,decoded,rows,definition_at,records,classify,parsed,typed,integer,kids):
    """Replace real file records, fields, definitions and parameters. Return
    precise changes and new named entities for the existing request planner.
    All writes are in the caller's transaction, with the original pack intact.
    """
    if not members:return dict(changed={},records={},new_entities=[],removed=[],counts={})
    sources={r['member']:r for r in rows(pack,'file_sources',gate) if r['member'] in members}
    ids={r['id']:m for m,r in sources.items()}
    all_records=list(rows(pack,'file_records',gate)); rec_by_id={r['id']:r for r in all_records}
    old_records=defaultdict(list)
    for r in all_records:
        if r['source_id'] in ids:old_records[ids[r['source_id']]].append(r)
    fields=defaultdict(list)
    for r in rows(pack,'data_file_fields',gate):
        if r['source_id'] in ids:fields[ids[r['source_id']]].append(r)
    definitions=defaultdict(list);def_members={}
    for r in rows(pack,'data_definitions',gate):
        if r['member'] in members:definitions[r['member']].append(r);def_members[r['id']]=r['member']
    parameters=defaultdict(list)
    for r in rows(pack,'data_parameters',gate):
        if r['definition_id'] in def_members:parameters[def_members[r['definition_id']]].append(r)
    wanted={r['value_json'] for fs in fields.values() for r in fs}|{r['value_json'] for fs in parameters.values() for r in fs}|{r['definition_json'] for fs in definitions.values() for r in fs}
    pool=load_pool(pack,rows,gate,wanted)
    changed=defaultdict(list);new_entities=[];removed=[];counts=defaultdict(int)
    for member,info,node in decoded(pack,gate):
        gate.check();cat,nat=classify(member);src=sources.get(member)
        if src is None:
            sid=new_id(db,'file_sources');src=dict(__original_rowid__=sid,id=sid,member=member,sha256=info[0],category=cat,nation=nat,status='local_definition')
        sid=src['id'];src=dict(src,sha256=info[0]);put(db,pack,'file_sources',src,node is None)
        if node is not None:add_indices(db,'file_sources',src)
        # A moved sibling does not become a new entity. Match exact source
        # record paths against the decoded tree before creating new records.
        present={};deleted=set();old_names=set()
        for r in old_records[member]:
            old_names.add((r['category'],r.get('nation'),r['name'].lower(),r.get('owner')))
            n=definition_at(node,r['path']) if node is not None else None
            if n is None:
                put(db,pack,'file_records',r,True);deleted.add(r['id']);removed.append((member,r));counts['removed_records']+=1
            else:present[r['path']]=r
        path_groups=defaultdict(list)
        for p,r in present.items():path_groups[re.sub(r'\[\d+\]','',p)].append(r)
        existing_fields=defaultdict(set)
        for r in fields[member]:
            gate.check();fid=r['id'];rid=r['record_id'];old=pool.get(r['value_json'])
            if r['value_json'] not in pool:raise ValueError('Missing stored field value')
            existing_fields[rid].add((r['field'],re.sub(r'\[\d+\]','',r['path'])))
            n=definition_at(node,r['path']) if node is not None else None
            missing=n is None or rid in deleted
            v=local_price(n,integer,kids) if r['field']=='base_price' else parsed(n,r['unit']) if not missing else None
            if not missing and same(old,v):continue
            if not missing and r['field']=='base_price' and v is None:missing=True
            if missing:put(db,pack,'data_file_fields',r,True)
            else:newrow=replace_field(db,pack,r,v)
            # The old and new values already exist in their pools. Do not
            # duplicate a potentially large XML subtree in the change log.
            db.execute('INSERT OR REPLACE INTO field_changes VALUES(?,?,?,?,?,?,?,?)',(fid,member,rid,r['field'],r['path'],j(r['value_json']),None if missing else j(newrow['value_json']),'removed' if missing else 'file_observed'))
            changed[rid].append((member,fid,r['field'],old,v));counts['changed_fields']+=1
        for r in definitions[member]:
            n=definition_at(node,r['path']) if node is not None else None
            if n is None:put(db,pack,'data_definitions',r,True);continue
            old=pool.get(r['definition_json'])
            v=n if isinstance(old,dict) and 'name' in old and ('type' in old or 'children' in old) else typed(n)
            if not same(old,v) or r['sha256']!=info[0]:
                put(db,pack,'data_definitions',dict(r,sha256=info[0],definition_json=r['definition_json'] if same(old,v) else pooled(db,pack,v)));counts['definitions']+=1
        for r in parameters[member]:
            n=definition_at(node,r['path']) if node is not None else None
            if n is None:put(db,pack,'data_parameters',r,True)
            else:
                v=parsed(n,r.get('unit'))
                if not same(pool.get(r['value_json']),v):put(db,pack,'data_parameters',dict(r,value_json=pooled(db,pack,v)));counts['parameters']+=1
        if node is None:continue
        # Add genuinely new source records and newly introduced fields. The
        # stored raw XML is authoritative even where no native mapping exists.
        for path,ec,en,name,owner,lid,role,fs in records(member,cat,nat,node):
            gate.check();r=present.get(path)
            if r is None:
                by_path=path_groups.get(re.sub(r'\[\d+\]','',path),[])
                if len(by_path)==1:r=by_path[0]
            if r is None:
                candidates=[x for x in old_records[member] if x['id'] not in deleted and x['category']==ec and x['name'].lower()==name.lower() and x.get('owner')==owner]
                r=candidates[0] if len(candidates)==1 else None
            if r is None:
                # Existing Master Collector contextual records may use a
                # different owner string; do not duplicate a matched path.
                rid=new_id(db,'file_records');r=dict(__original_rowid__=rid,id=rid,category=ec,nation=en,name=name,local_id=lid,owner=owner,context=role,source_id=sid,path=path,status='local_definition')
                put(db,pack,'file_records',r);add_indices(db,'file_records',r);rec_by_id[rid]=r;counts['added_records']+=1
                if role in ('vehicle_definition','national_list_entry','shared_definition','component_entry','component_id_entry','definition_entry') or (ec=='maps' and role=='document'):new_entities.append((member,r))
            rid=r['id']
            oldpaths=existing_fields[rid]
            price=fs.get('price')
            if price is not None:
                pr=local_price(definition_at(node,price['path']),integer,kids)
                if pr is not None:fs=dict(fs,base_price={'field':'base_price','value':pr,'unit':'currency','path':price['path']})
            # Raw field path plus its value is sufficient; do not duplicate
            # existing typed/unit fields with the same XML path.
            for k,f in fs.items():
                # Raw XML is already preserved in the compressed saved
                # definition. Only Collector-interpreted fields belong here.
                if k.startswith('/'):continue
                normalized=re.sub(r'\[\d+\]','',f['path'])
                field=f.get('field',k);path_key=(field,normalized)
                if path_key in oldpaths or f['value'] is None or f['value']=='':continue
                fid=new_id(db,'data_file_fields')
                row=dict(__original_rowid__=fid,id=fid,record_id=rid,field=field,value_json=pooled(db,pack,f['value']),unit=f['unit'],source_id=sid,path=f['path'],status='local_file_value')
                put(db,pack,'data_file_fields',row);add_indices(db,'data_file_fields',row);oldpaths.add(path_key);counts['added_fields']+=1
                if rid>=0:
                    db.execute('INSERT OR REPLACE INTO field_changes VALUES(?,?,?,?,?,?,?,?)',(fid,member,rid,field,f['path'],j(None),j(row['value_json']),'added'))
                    changed[rid].append((member,fid,field,None,f['value']))
                # Do not treat whole newly represented raw structures as a
                # change to an already-known native field.
    return dict(changed=changed,records=rec_by_id,new_entities=new_entities,removed=removed,counts=dict(counts))
