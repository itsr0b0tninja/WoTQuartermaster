"""Read-only, local incremental definition observations; never rewrite historical native facts."""
from __future__ import annotations
import gzip, hashlib, json, os, shutil, sqlite3, tempfile, time, zipfile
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
DISK_RESERVE=64*1024*1024
STAGE_SCHEMA=1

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
    return result

def read_state(path,sha,root):
    try:
        if path.is_symlink():return {}
        d=json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(d,dict) or d.get('schema')!=SCHEMA or d.get('catalogue')!=sha or d.get('game')!=str(root):return {}
        if not isinstance(d.get('inventory'),dict) or not isinstance(d.get('members'),dict):return {}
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

def check_protection_triggers(c):
    # Exact reviewed SQL from the private catalogue's public-safe schema.
    expected=set()
    for table in ('qm_reference_rules','qm_reference_manifest'):
        for operation in ('INSERT','UPDATE','DELETE'):
            name=f'protect_{table}_{operation.lower()}'
            sql=f"CREATE TRIGGER {name} BEFORE {operation} ON {table} BEGIN SELECT RAISE(ABORT,'reference rules require reviewed versioned replacement'); END"
            expected.add((name,table,sql))
    actual=set(c.execute("SELECT name,tbl_name,sql FROM sqlite_schema WHERE type='trigger'"))
    if actual and actual!=expected:raise ValueError('Unexpected or incomplete protection triggers in pack')

def write_overlay(path,records,meta,gate):
    # Operate only on a disposable local copy. All affected source/index rows
    # commit together; historical source sections, source hash and rules stay intact.
    with closing(sqlite3.connect(path)) as c,c:
        c.execute('PRAGMA trusted_schema=OFF')
        check_protection_triggers(c)
        existing=c.execute('SELECT id FROM sections WHERE name=?',(SECTION,)).fetchone()
        if existing:
            ident=existing[0];c.execute('DELETE FROM blocks WHERE section=?',(ident,))
        else:
            ident=c.execute('SELECT coalesce(max(id),0)+1 FROM sections').fetchone()[0]
            c.execute('INSERT INTO sections(id,name,columns_json,sort_json,row_count,sha256) VALUES(?,?,?,?,?,?)',(ident,SECTION,json.dumps(COLS),json.dumps(['member','part']),0,digest(b'')))
        c.execute('DELETE FROM retrieval_blocks WHERE name=?',(INDEX,))
        c.execute('DELETE FROM retrieval_sections WHERE name=?',(INDEX,))
        c.execute('INSERT INTO retrieval_sections(name,key_width,columns_json,row_count,sha256) VALUES(?,?,?,?,?)',(INDEX,2,json.dumps(COLS),0,digest(b'')))
        h=hashlib.sha256();count=0
        for ordinal,rs in enumerate(block_rows(records)):
            gate.check();raw=canonical(rs);disk_room(path.parent,len(raw)*4)
            rh=digest(raw);blob=gzip.compress(raw,mtime=0);h.update(raw);count+=len(rs)
            vals=(ordinal,len(rs),'rows',len(raw),rh,rh,blob)
            c.execute('INSERT INTO blocks(section,ordinal,first_key,last_key,row_count,codec,raw_bytes,raw_sha256,row_sha256,payload) VALUES(?,?,?,?,?,?,?,?,?,?)',(ident,ordinal,rs[0][0],rs[-1][0],*vals[1:]))
            c.execute('INSERT INTO retrieval_blocks(name,ordinal,first_key,last_key,row_count,codec,raw_bytes,raw_sha256,row_sha256,payload) VALUES(?,?,?,?,?,?,?,?,?,?)',(INDEX,ordinal,key(rs[0][:2]),key(rs[-1][:2]),*vals[1:]))
        c.execute('UPDATE sections SET row_count=?,sha256=? WHERE id=?',(count,h.hexdigest(),ident))
        c.execute('UPDATE retrieval_sections SET row_count=?,sha256=? WHERE name=?',(count,h.hexdigest(),INDEX))
        c.execute('INSERT OR REPLACE INTO manifest(key,value) VALUES(?,?)',('local_definition_maintenance',json.dumps(meta,sort_keys=True)))
        gate.check()

def disk_room(path,needed=0):
    if shutil.disk_usage(path).free < DISK_RESERVE+needed:
        raise OSError('Insufficient disk space for reference maintenance')

def source_path(root,source):
    return root/source if source.startswith('res/') else root/'res'/'packages'/source

def member_entries(root,source,gate):
    """Yield exact historical names, declared sizes, and one open stream at a time."""
    p=source_path(root,source)
    if source.startswith('res/'):
        with p.open('rb') as f:yield source,stamp(p)[0],f
    else:
        with zipfile.ZipFile(p) as z:
            names=set()
            for info in z.infolist():
                gate.check()
                if info.is_dir():continue
                n=info.filename
                if n.startswith('res/'):n=n[4:]
                if not supported(n):continue
                name=safe_name(source+'/'+safe_name(n))
                if name in names or (info.external_attr>>16)&0o170000==0o120000:raise ValueError('Unsafe or duplicate definition member')
                names.add(name)
                with z.open(info) as f:yield name,info.file_size,f

def fingerprint(stream,size,gate):
    h=hashlib.sha256();count=0
    for chunk in iter(lambda:stream.read(1024*1024),b''):
        gate.check();count+=len(chunk)
        if count>size:raise ValueError('Source length mismatch')
        h.update(chunk)
    if count!=size:raise ValueError('Source length mismatch')
    return h.hexdigest()

def stage_open(path,identity):
    """Private scratch DB. Resume only for the exact source and catalogue snapshot."""
    if path.is_symlink():raise ValueError('Unsafe reference staging path')
    if path.exists():
        with closing(sqlite3.connect(path)) as c:
            try:
                c.execute('PRAGMA trusted_schema=OFF')
                saved=c.execute('SELECT identity FROM job').fetchone()
                valid=saved==(identity,) and c.execute('PRAGMA quick_check').fetchone()==('ok',)
            except sqlite3.Error:valid=False
        if not valid:path.unlink()
    c=sqlite3.connect(path)
    try:
        c.execute('PRAGMA trusted_schema=OFF')
        c.execute('PRAGMA cache_size=-4096')
        c.execute('PRAGMA temp_store=FILE')
        c.execute('PRAGMA synchronous=FULL')
        with c:
            c.executescript('''
                CREATE TABLE IF NOT EXISTS job(identity TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS sources(name TEXT PRIMARY KEY);
                CREATE TABLE IF NOT EXISTS members(name TEXT PRIMARY KEY,source TEXT NOT NULL,sha TEXT NOT NULL,size INTEGER NOT NULL,hashed INTEGER NOT NULL);
                CREATE INDEX IF NOT EXISTS member_source ON members(source);
                CREATE TABLE IF NOT EXISTS done(name TEXT PRIMARY KEY);
                CREATE TABLE IF NOT EXISTS evidence(name TEXT NOT NULL,part INTEGER NOT NULL,row TEXT NOT NULL,PRIMARY KEY(name,part));
                CREATE TABLE IF NOT EXISTS initialized(flag INTEGER PRIMARY KEY);
            ''')
            if not c.execute('SELECT 1 FROM job').fetchone():c.execute('INSERT INTO job VALUES(?)',(identity,))
        return c
    except BaseException:c.close();raise

def staged_rows(c):
    for (row,) in c.execute('SELECT row FROM evidence ORDER BY name,part'):
        yield json.loads(row)

def add_row(c,row):
    c.execute('INSERT INTO evidence VALUES(?,?,?)',(row[0],row[1],json.dumps(row,ensure_ascii=True,separators=(',',':'),allow_nan=False)))

def initialize_overlay(c,pack,gate):
    old={}
    if SECTION in pack.sections:
        if pack.sections[SECTION][1]!=COLS or INDEX not in pack.indices or pack.indices[INDEX][1]!=COLS:raise ValueError('Unsupported maintenance overlay')
        initialized=c.execute('SELECT 1 FROM initialized').fetchone()
        previous=None;part=0
        with c:
            for r in rows(pack,SECTION,gate):
                if r[0]!=previous:previous=r[0];part=0
                if not isinstance(r[0],str) or r[1]!=part or r[3] not in ('changed','added','removed'):raise ValueError('Invalid overlay row')
                if part==0:old[r[0]]=(r[2],r[3],r[5])
                part+=1
                if not initialized:add_row(c,r)
            if not initialized:c.execute('INSERT INTO initialized VALUES(1)')
    else:
        with c:c.execute('INSERT OR IGNORE INTO initialized VALUES(1)')
    return old

class ReferenceMaintenance:
    def __init__(self,catalogue,log):
        self.catalogue=catalogue;self.log=log;self.path=catalogue.root/'reference-maintenance.json';self.stage=catalogue.root/'.qmpack-reference-progress.sqlite3';self.last={'status':'Not checked'}
    def check(self,game,cancel,current=lambda:True,closed=game_closed):
        self.last={'status':'Checking game files for updates'}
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
            base=historical(pack,gate)
            identity=digest(canonical([STAGE_SCHEMA,old_sha,str(root),version_hash,inv]))
            disk_room(self.catalogue.root)
            with closing(stage_open(self.stage,identity)) as c:
                old=initialize_overlay(c,pack,gate)
                reuse=prior and prior.get('version_sha256')==version_hash
                previous_by_source={}
                if reuse:
                    for n,h in prior['members'].items():
                        source=n if n.startswith('res/') else n.split('/',1)[0]
                        previous_by_source.setdefault(source,[]).append((n,source,h,-1,0))
                # Phase 1: complete the fingerprint inventory before decoding.
                resumed=c.execute('SELECT count(*) FROM sources').fetchone()[0]
                self.log.normal('Catalogue','REFERENCE_HASH_START',f'Sources={len(inv)}; resumed sources={resumed}')
                for nsource,(source,st) in enumerate(inv.items(),1):
                    self.last={'status':f'Checking game files: package/source {nsource} of {len(inv)}'}
                    gate.check()
                    if c.execute('SELECT 1 FROM sources WHERE name=?',(source,)).fetchone():continue
                    with c:
                        if reuse and prior['inventory'].get(source)==st:
                            c.executemany('INSERT INTO members VALUES(?,?,?,?,?)',previous_by_source.get(source,[]))
                        else:
                            for name,size,f in member_entries(root,source,gate):
                                h=fingerprint(f,size,gate)
                                c.execute('INSERT INTO members VALUES(?,?,?,?,?)',(name,source,h,size,1))
                        if stamp(source_path(root,source))!=st:raise Deferred('Game files changed during check')
                        c.execute('INSERT INTO sources VALUES(?)',(source,))
                    disk_room(self.catalogue.root)
                current_hash=dict(c.execute('SELECT name,sha FROM members'))
                if not current_hash:raise ValueError('No supported game definitions found')
                read_count=c.execute('SELECT count(*) FROM members WHERE hashed=1').fetchone()[0]
                matched=sum(base.get(n)==h for n,h in current_hash.items())
                different={n:h for n,h in current_hash.items() if base.get(n)!=h}
                wanted={n:h for n,h in different.items() if n not in old or old[n][:2]!=(h,'changed' if n in base else 'added')}
                self.log.normal('Catalogue','REFERENCE_HASH_COMPLETE',f'Observed={len(current_hash)}; exact matches={matched}; changed={sum(n in base for n in different)}; added={sum(n not in base for n in different)}; missing={sum(n not in current_hash for n in base)}; hashed={read_count}')
                # Reconcile removals and reverted definitions only in scratch.
                with c:
                    for n in set(base)|set(old):
                        gate.check()
                        if n not in current_hash or base.get(n)==current_hash[n]:
                            c.execute('DELETE FROM evidence WHERE name=?',(n,))
                            if n in base and n not in current_hash:add_row(c,[n,0,'','removed','',affected(n),''])
                # Phase 2: decode one verified file at a time and commit its
                # chunks durably. A cancelled scan resumes after its last commit.
                done={n for (n,) in c.execute('SELECT name FROM done')}
                pending=set(wanted)-done
                by_source={}
                for n in pending:
                    source=n if n.startswith('res/') else n.split('/',1)[0]
                    by_source.setdefault(source,set()).add(n)
                self.last={'status':f'Extracting {len(wanted)} changed game definitions'}
                for source,names in by_source.items():
                    gate.check()
                    for name,size,f in member_entries(root,source,gate):
                        if name not in names:continue
                        if size>MAX_MEMBER:raise ValueError('Individual definition exceeds decoder safety limit')
                        disk_room(self.catalogue.root)
                        raw=f.read(MAX_MEMBER+1)
                        if len(raw)!=size or digest(raw)!=wanted[name]:raise Deferred('Definition changed after fingerprint comparison')
                        self.last={'status':f'Extracting changed game definitions: {len(done)+1} of {len(wanted)}'}
                        fmt,node=xml_decode(raw)
                        # Iterencode avoids building an additional full JSON string.
                        encoder=json.JSONEncoder(ensure_ascii=True,separators=(',',':'),allow_nan=False)
                        with c:
                            c.execute('DELETE FROM evidence WHERE name=?',(name,))
                            part=0;buf=''
                            for i,token in enumerate(encoder.iterencode(node)):
                                if i%1024==0:gate.check()
                                while token:
                                    room=128*1024-len(buf);buf+=token[:room];token=token[room:]
                                    if len(buf)==128*1024:
                                        gate.check()
                                        disk_room(self.catalogue.root,512*1024)
                                        add_row(c,[name,part,wanted[name],'changed' if name in base else 'added',fmt,affected(name),buf]);part+=1;buf=''
                            if buf:add_row(c,[name,part,wanted[name],'changed' if name in base else 'added',fmt,affected(name),buf])
                            c.execute('INSERT INTO done VALUES(?)',(name,))
                        del raw,node
                        names.remove(name)
                    if names or stamp(source_path(root,source))!=inv[source]:raise Deferred('Source changed during decoding')
                new={}
                for (row,) in c.execute('SELECT row FROM evidence WHERE part=0'):
                    r=json.loads(row);new[r[0]]=(r[2],r[3],r[5])
                expected=set(different)|{n for n in base if n not in current_hash}
                if set(new)!=expected or any(new[n][0]!=different[n] for n in different):raise ValueError('Staged definition index mismatch')
                groups=sorted({g for r in new.values() for g in r[2].split(',')})
                meta=dict(game_patch=patch,pending_members=len(new),pending_groups=groups,coverage='XML definition sources only; native and derived data not reconciled')
                changed=sum(old.get(n)!=new.get(n) for n in set(old)|set(new))
                decoded_count=c.execute('SELECT count(*) FROM done').fetchone()[0]
                summary=dict(game_patch=patch,observed=len(current_hash),hashed=read_count,decoded=decoded_count,changed=changed,pending=len(new),affected=groups)
                def fence():
                    gate.check(force=True)
                    if inventory(root,gate)!=inv or self.catalogue.sha!=old_sha or version_digest(root)!=version_hash:raise Deferred('Source or catalogue changed before activation')
                fence()
                if changed:
                    disk_room(self.catalogue.root,pack.path.stat().st_size*2)
                    fd,tmp=tempfile.mkstemp(prefix='.qmpack-reference-',dir=self.catalogue.root);os.close(fd);p=Path(tmp)
                    try:
                        with pack.path.open('rb') as inp,p.open('wb') as out:
                            for b in iter(lambda:inp.read(1024*1024),b''):gate.check();out.write(b)
                        write_overlay(p,staged_rows(c),meta,gate)
                        fence();disk_room(self.catalogue.root,p.stat().st_size)
                        self.last={'status':'Saving and validating changed game definitions'}
                        self.catalogue.install(p,gate,before_activate=fence)
                        self.log.normal('Catalogue','REFERENCE_GENERATION_ACTIVATED',f'Changed definitions={changed}; pending reconciliation={len(new)}')
                    finally:p.unlink(missing_ok=True)
                status='Local definitions refreshed; reconciliation pending' if new else 'Supported definitions match baseline; native data unverified'
                if not changed and prior:status='No definition changes; reconciliation pending' if new else 'No definition changes; native data unverified'
                history=(prior.get('history',[])+[dict(time=time.time(),status=status,**summary)])[-30:]
                state=dict(schema=SCHEMA,catalogue=self.catalogue.sha,game=str(root),version_sha256=version_hash,inventory=inv,members=current_hash,summary=summary,history=history)
                try:
                    encoded=json.dumps(state,ensure_ascii=True,separators=(',',':'),allow_nan=False)
                    atomic_text(self.path,encoded)
                except (OSError,ValueError):
                    self.log.error('Catalogue','REFERENCE_STATE_FAILED','Reference generation retained; maintenance state could not be saved')
                    return result('Reference evidence retained; history save failed',**summary,history=history)
            try:self.stage.unlink(missing_ok=True)
            except OSError:self.log.normal('Catalogue','REFERENCE_STAGE_CLEANUP_DEFERRED','Completed staging cleanup deferred')
            self.log.normal('Catalogue','REFERENCE_CHECK_COMPLETE',f'Hashed={read_count}; decoded={decoded_count}; changed={changed}; pending={len(new)}')
            return result(status,**summary,history=history)
        except Deferred:
            return result('Deferred — game running, changed or cancelled')
        except Exception as exc:
            self.log.error('Catalogue','REFERENCE_CHECK_FAILED','Reference maintenance could not complete; verified catalogue retained',exception=exc)
            return result('Check incomplete — prior verified catalogue retained')
