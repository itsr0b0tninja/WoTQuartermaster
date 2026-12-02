"""Read-only, local incremental definition observations; never rewrite historical native facts."""
from __future__ import annotations
import gzip, hashlib, json, os, sqlite3, tempfile, time, zipfile
from collections import defaultdict
from contextlib import closing
from pathlib import Path, PurePosixPath
from .foundation import atomic_text, game_candidate
from .connector import game_patch
from .updater import game_closed
from .qmpack import open_pack, canonical, digest, decode, key
from .definition_xml import decode as xml_decode

SCHEMA=1
SECTION='qm_local_definitions'
INDEX='qm_local_definition'
COLS=['member','part','sha256','status','format','affected','definition_json_part']
PREFIXES=('scripts/item_defs/','scripts/arena_defs/','arena_defs/','scripts/vehicle_defs/','scripts/vehicles/')
MAX_MEMBER=32*1024*1024
MAX_RUN=512*1024*1024
MAX_OVERLAY=64*1024*1024
MAX_MEMBERS=30000
MAX_STATE=16*1024*1024

def safe_name(name):
    if not isinstance(name,str) or not name or len(name)>1000 or '\\' in name or ':' in name or '\x00' in name:
        raise ValueError('Invalid source member')
    p=PurePosixPath(name)
    if p.is_absolute() or '..' in p.parts or str(p)!=name:raise ValueError('Invalid source member')
    return name

def supported(name):
    if not name.lower().endswith('.xml'):return False
    return any(name.lower().startswith(p) or '/'+p in name.lower() for p in PREFIXES)

def affected(member):
    name=member.lower()
    if 'arena_defs/' in name:return 'maps'
    if '/vehicles/' in name or '/vehicle_defs/' in name:return 'vehicles,research,configuration,economy'
    if '/tankmen/' in name:return 'crew,configuration,economy'
    return 'equipment,configuration,economy,rules'

class Deferred(Exception):pass

class Gate:
    def __init__(self,cancel,current,closed):
        self.cancel=cancel;self.current=current;self.closed=closed;self.next=0
    def is_set(self):
        if self.cancel.is_set() or not self.current():return True
        if time.monotonic()>=self.next:
            self.next=time.monotonic()+5
            if not self.closed():raise Deferred('Game running; reference maintenance deferred')
        return False
    def check(self,force=False):
        if force:self.next=0
        if self.is_set():raise Deferred('Maintenance cancelled or game folder changed')

def rows(pack,name,gate):
    if name not in pack.sections:return
    ident,cols,_,_,_=pack.sections[name]
    with closing(open_pack(pack.path)) as db:
        for n,codec,size,rh,dh,blob in db.execute('SELECT row_count,codec,raw_bytes,raw_sha256,row_sha256,payload FROM blocks WHERE section=? ORDER BY ordinal',(ident,)):
            gate.check()
            yield from decode(codec,n,size,rh,dh,blob,len(cols))

def historical(pack,gate):
    if 'file_sources' not in pack.sections:raise ValueError('Catalogue has no supported historical file manifest')
    cols=pack.sections['file_sources'][1]
    if not {'member','sha256','status'}<=set(cols):raise ValueError('Unsupported file manifest')
    result={}
    for r in rows(pack,'file_sources',gate):
        d=dict(zip(cols,r));name=d['member'];h=d['sha256']
        if not isinstance(name,str) or not supported(name):continue
        if d['status'] not in ('packed_xml','plain_xml'):continue
        safe_name(name)
        if not isinstance(h,str) or len(h)!=64 or any(c not in '0123456789abcdef' for c in h):raise ValueError('Invalid historical source digest')
        if name in result and result[name]!=h:raise ValueError('Conflicting historical source digest')
        result[name]=h
    if not result:raise ValueError('No supported historical definitions')
    return result

def overlay(pack,gate):
    out=defaultdict(list);size=0
    if SECTION in pack.sections:
        if pack.sections[SECTION][1]!=COLS or INDEX not in pack.indices or pack.indices[INDEX][1]!=COLS:raise ValueError('Unsupported maintenance overlay')
        for r in rows(pack,SECTION,gate):
            if not isinstance(r[0],str) or r[1]!=len(out[r[0]]) or r[3] not in ('changed','added','removed'):raise ValueError('Invalid overlay row')
            size+=len(canonical(r))
            if size>MAX_OVERLAY:raise ValueError('Local definition overlay exceeds limit')
            out[r[0]].append(list(r))
    return dict(out)

def version_digest(root):
    p=root/'version.xml'
    if stamp(p)[0]>256*1024:raise ValueError('Version file size limit')
    with p.open('rb') as f:raw=f.read(256*1024+1)
    if len(raw)>256*1024:raise ValueError('Version file size limit')
    return digest(raw)

def stamp(p):
    s=p.stat()
    if p.is_symlink() or not p.is_file():raise ValueError('Unsafe game source')
    return [s.st_size,s.st_mtime_ns,s.st_ctime_ns]

def inventory(root,gate):
    res=root/'res';packages=res/'packages'
    if res.is_symlink() or packages.is_symlink() or not packages.is_dir():raise ValueError('Game resource packages unavailable')
    result={}
    for p in sorted(packages.glob('*.pkg')):
        gate.check();name=safe_name(p.name)
        result[name]=stamp(p)
        if len(result)>2000:raise ValueError('Package count limit')
    if not result:raise ValueError('No game resource packages')
    # Loose definitions use the same limited directories as the original Collector.
    for prefix in PREFIXES:
        base=res/prefix
        if not base.exists():continue
        if base.is_symlink() or not base.resolve().is_relative_to(res.resolve()):raise ValueError('Unsafe loose definition directory')
        for current,dirs,files in os.walk(base,followlinks=False):
            gate.check();dirs[:]=[d for d in dirs if not (Path(current)/d).is_symlink()]
            for fn in files:
                p=Path(current)/fn
                if p.suffix.lower()!='.xml':continue
                if not p.resolve().is_relative_to(res.resolve()):raise ValueError('Unsafe loose definition path')
                name=safe_name(p.relative_to(root).as_posix());result[name]=stamp(p)
                if len(result)>MAX_MEMBERS:raise ValueError('Source count limit')
    return result

def read_state(path,sha,root):
    try:
        if path.is_symlink() or path.stat().st_size>MAX_STATE:return {}
        d=json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(d,dict) or d.get('schema')!=SCHEMA or d.get('catalogue')!=sha or d.get('game')!=str(root):return {}
        if not isinstance(d.get('inventory'),dict) or not isinstance(d.get('members'),dict) or len(d['members'])>MAX_MEMBERS:return {}
        if any(not isinstance(k,str) or not isinstance(v,str) or len(v)!=64 or any(c not in '0123456789abcdef' for c in v) for k,v in d['members'].items()):return {}
        if not isinstance(d.get('history'),list) or len(d['history'])>30 or not isinstance(d.get('summary'),dict):return {}
        if set(d['summary'])!={'game_patch','observed','hashed','decoded','changed','pending','affected'}:return {}
        if not isinstance(d['summary']['game_patch'],str) or not isinstance(d['summary']['affected'],list):return {}
        if any(type(d['summary'][k]) is not int or d['summary'][k]<0 for k in ('observed','hashed','decoded','changed','pending')):return {}
        return d
    except (OSError,ValueError,TypeError):return {}

def block_rows(records):
    buf=[];size=2
    for row in records:
        n=len(canonical(row))+1
        if n>512*1024:raise ValueError('Definition row too large')
        if buf and (size+n>512*1024 or len(buf)>=8192):
            yield buf;buf=[];size=2
        buf.append(row);size+=n
    if buf:yield buf

def write_overlay(path,records,meta,gate):
    # Operate only on a disposable local copy. All affected source/index rows
    # commit together; historical source sections, source hash and rules stay intact.
    with closing(sqlite3.connect(path)) as c,c:
        c.execute('PRAGMA trusted_schema=OFF')
        if c.execute("SELECT count(*) FROM sqlite_schema WHERE type='trigger'").fetchone()[0]:raise ValueError('Unexpected triggers in pack')
        existing=c.execute('SELECT id FROM sections WHERE name=?',(SECTION,)).fetchone()
        if existing:
            ident=existing[0];c.execute('DELETE FROM blocks WHERE section=?',(ident,))
        else:
            ident=c.execute('SELECT coalesce(max(id),0)+1 FROM sections').fetchone()[0]
            c.execute('INSERT INTO sections(id,name,columns_json,sort_json,row_count,sha256) VALUES(?,?,?,?,?,?)',(ident,SECTION,json.dumps(COLS),json.dumps(['member','part']),0,digest(b'')))
        c.execute('DELETE FROM retrieval_blocks WHERE name=?',(INDEX,))
        c.execute('DELETE FROM retrieval_sections WHERE name=?',(INDEX,))
        c.execute('INSERT INTO retrieval_sections(name,key_width,columns_json,row_count,sha256) VALUES(?,?,?,?,?)',(INDEX,2,json.dumps(COLS),0,digest(b'')))
        h=hashlib.sha256();count=0;total=0
        for ordinal,rs in enumerate(block_rows(records)):
            gate.check();raw=canonical(rs);total+=len(raw)
            if total>MAX_OVERLAY:raise ValueError('Local definition overlay exceeds limit')
            rh=digest(raw);blob=gzip.compress(raw,mtime=0);h.update(raw);count+=len(rs)
            vals=(ordinal,len(rs),'rows',len(raw),rh,rh,blob)
            c.execute('INSERT INTO blocks(section,ordinal,first_key,last_key,row_count,codec,raw_bytes,raw_sha256,row_sha256,payload) VALUES(?,?,?,?,?,?,?,?,?,?)',(ident,ordinal,rs[0][0],rs[-1][0],*vals[1:]))
            c.execute('INSERT INTO retrieval_blocks(name,ordinal,first_key,last_key,row_count,codec,raw_bytes,raw_sha256,row_sha256,payload) VALUES(?,?,?,?,?,?,?,?,?,?)',(INDEX,ordinal,key(rs[0][:2]),key(rs[-1][:2]),*vals[1:]))
        c.execute('UPDATE sections SET row_count=?,sha256=? WHERE id=?',(count,h.hexdigest(),ident))
        c.execute('UPDATE retrieval_sections SET row_count=?,sha256=? WHERE name=?',(count,h.hexdigest(),INDEX))
        c.execute('INSERT OR REPLACE INTO manifest(key,value) VALUES(?,?)',('local_definition_maintenance',json.dumps(meta,sort_keys=True)))
        gate.check()

class ReferenceMaintenance:
    def __init__(self,catalogue,log):
        self.catalogue=catalogue;self.log=log;self.path=catalogue.root/'reference-maintenance.json';self.last={'status':'Not checked'}
    def check(self,game,cancel,current=lambda:True,closed=game_closed):
        def result(status,**kw):
            self.last=dict(status=status,**{k:v for k,v in kw.items() if k!='history'})
            return dict(kind='reference-maintenance',status=status,**kw)
        pack=self.catalogue.pack;old_sha=self.catalogue.sha
        if pack is None:return result('No catalogue installed')
        if not game or game_candidate(game) is None:return result('Game folder unavailable')
        root=game_candidate(game);gate=Gate(cancel,current,closed)
        try:
            gate.check(force=True)
            patch=game_patch(root);version_hash=version_digest(root);inv=inventory(root,gate);prior=read_state(self.path,old_sha,root)
            if prior and prior.get('version_sha256')==version_hash and prior['inventory']==inv:
                summary=dict(prior['summary']);summary.update(hashed=0,decoded=0,changed=0)
                return result('No source changes',**summary,history=prior['history'])
            base=historical(pack,gate);old=overlay(pack,gate);new={k:v[:] for k,v in old.items()}
            current_hash={};decoded_count=0;read_count=0;read_bytes=0
            overlay_bytes=sum(len(canonical(r)) for rs in new.values() for r in rs)
            def observe(name,raw):
                nonlocal decoded_count,read_count,read_bytes,overlay_bytes
                gate.check();read_count+=1;read_bytes+=len(raw)
                if len(raw)>MAX_MEMBER or read_bytes>MAX_RUN:raise ValueError('Definition read budget exceeded')
                h=digest(raw);current_hash[name]=h
                if h==base.get(name):
                    overlay_bytes-=sum(len(canonical(r)) for r in new.pop(name,[]));return
                if name in old and old[name][0][2]==h and old[name][0][3]!='removed':return
                fmt,node=xml_decode(raw)
                doc=json.dumps(node,ensure_ascii=True,separators=(',',':'),allow_nan=False)
                if len(doc)>MAX_OVERLAY:raise ValueError('Decoded definition exceeds budget')
                replacement=[[name,i,h,'changed' if name in base else 'added',fmt,affected(name),doc[pos:pos+128*1024]] for i,pos in enumerate(range(0,len(doc),128*1024))]
                overlay_bytes+=sum(len(canonical(r)) for r in replacement)-sum(len(canonical(r)) for r in new.get(name,[]))
                if overlay_bytes>MAX_OVERLAY:raise ValueError('Local definition overlay budget exceeded')
                new[name]=replacement
                decoded_count+=1
            # On a patch change, recheck affected package inventory even if a
            # pack timestamp happens to match. Same-build unchanged packages
            # retain their previously SHA-256-verified member inventory.
            reuse=prior and prior.get('version_sha256')==version_hash
            for source,st in inv.items():
                gate.check();prefix=source+'/'
                if reuse and prior['inventory'].get(source)==st:
                    if source.startswith('res/'):
                        keys=[source] if source in prior['members'] else []
                    else:keys=[n for n in prior['members'] if n.startswith(prefix)]
                    for n in keys:current_hash[n]=prior['members'][n]
                    continue
                if source.startswith('res/'):
                    p=root/source
                    if st[0]>MAX_MEMBER:raise ValueError('Loose definition too large')
                    observe(source,p.read_bytes())
                    if stamp(p)!=st:raise Deferred('Game files changed during check')
                else:
                    p=root/'res'/'packages'/source
                    with zipfile.ZipFile(p) as z:
                        if len(z.infolist())>500000:raise ValueError('Package member limit')
                        names=set()
                        for info in z.infolist():
                            if info.is_dir():continue
                            n=info.filename
                            if n.startswith('res/'):n=n[4:]
                            if not supported(n):continue
                            name=safe_name(prefix+safe_name(n))
                            if name in names:raise ValueError('Duplicate definition member')
                            names.add(name)
                            if len(names)>MAX_MEMBERS or info.file_size>MAX_MEMBER or (info.external_attr>>16)&0o170000==0o120000:raise ValueError('Unsafe definition member')
                            if read_bytes+info.file_size>MAX_RUN:raise ValueError('Definition read budget exceeded')
                            observe(name,z.read(info))
                    if stamp(p)!=st:raise Deferred('Package changed during check')
                if len(current_hash)>MAX_MEMBERS:raise ValueError('Definition count limit')
            if not current_hash:raise ValueError('No supported game definitions found')
            if len(current_hash)>MAX_MEMBERS:raise ValueError('Definition count limit')
            # Missing previously known definitions are explicit removal
            # observations, not permission to delete historical native records.
            for name in set(base)|set(old):
                if name not in current_hash:
                    if name not in base:new.pop(name,None)
                    else:new[name]=[[name,0,'','removed','',affected(name),'']]
            for n,h in current_hash.items():
                if n in base and h==base[n]:new.pop(n,None)
            groups=sorted({g for rs in new.values() for g in rs[0][5].split(',')})
            meta=dict(game_patch=patch,pending_members=len(new),pending_groups=groups,coverage='XML definition sources only; native and derived data not reconciled')
            changed=sum(old.get(n)!=new.get(n) for n in set(old)|set(new))
            summary=dict(game_patch=patch,observed=len(current_hash),hashed=read_count,decoded=decoded_count,changed=changed,pending=len(new),affected=groups)
            gate.check(force=True)
            if inventory(root,gate)!=inv or version_digest(root)!=version_hash:raise Deferred('Game files changed during check')
            if self.catalogue.sha!=old_sha:raise Deferred('Catalogue changed during check')
            if changed:
                fd,tmp=tempfile.mkstemp(prefix='.reference-candidate-',dir=self.catalogue.root);os.close(fd);p=Path(tmp)
                try:
                    with pack.path.open('rb') as inp,p.open('wb') as out:
                        for b in iter(lambda:inp.read(1024*1024),b''):gate.check();out.write(b)
                    records=(r for n in sorted(new) for r in new[n])
                    write_overlay(p,records,meta,gate)
                    gate.check(force=True)
                    if inventory(root,gate)!=inv or self.catalogue.sha!=old_sha or version_digest(root)!=version_hash:raise Deferred('Source or catalogue changed')
                    # Catalogue.install validates all checksums and protected
                    # rules, then atomically activates; cancellation gate stays live.
                    def before_activate():
                        gate.check(force=True)
                        if inventory(root,gate)!=inv or self.catalogue.sha!=old_sha or version_digest(root)!=version_hash:raise Deferred('Source or catalogue changed before activation')
                    self.catalogue.install(p,gate,before_activate=before_activate)
                    self.log.normal('Catalogue','REFERENCE_GENERATION_ACTIVATED',f'Changed definitions={changed}; pending reconciliation={len(new)}')
                finally:p.unlink(missing_ok=True)
            status='Local definitions refreshed; reconciliation pending' if new else 'Supported definitions match baseline; native data unverified'
            if not changed and prior:status='No definition changes; reconciliation pending' if new else 'No definition changes; native data unverified'
            history=(prior.get('history',[])+[dict(time=time.time(),status=status,**summary)])[-30:]
            state=dict(schema=SCHEMA,catalogue=self.catalogue.sha,game=str(root),version_sha256=version_hash,inventory=inv,members=current_hash,summary=summary,history=history)
            try:
                encoded=json.dumps(state,ensure_ascii=True,separators=(',',':'),allow_nan=False)
                if len(encoded)>MAX_STATE:raise ValueError('Maintenance state limit')
                atomic_text(self.path,encoded)
            except (OSError,ValueError):
                self.log.error('Catalogue','REFERENCE_STATE_FAILED','Reference generation retained; maintenance state could not be saved')
                return result('Reference evidence retained; history save failed',**summary,history=history)
            self.log.normal('Catalogue','REFERENCE_CHECK_COMPLETE',f'Hashed={read_count}; decoded={decoded_count}; changed={changed}; pending={len(new)}')
            return result(status,**summary,history=history)
        except Deferred:
            return result('Deferred — game running, changed or cancelled')
        except Exception as exc:
            self.log.error('Catalogue','REFERENCE_CHECK_FAILED','Reference maintenance could not complete; verified catalogue retained',exception=exc)
            return result('Check incomplete — prior verified catalogue retained')
