"""Read existing private QMPACK format; never execute stored schema or source."""
from __future__ import annotations
import gzip, hashlib, io, itertools, json, os, re, shutil, sqlite3, tempfile, threading
from collections import OrderedDict
from contextlib import closing
from pathlib import Path
from .foundation import atomic_text

MAX_PACK=512*1024*1024  # Remote download admission only; local catalogue files stream without a total cap.
MAX_BLOCK=4*1024*1024
MAX_ROWS=8192
MAX_DECODED=32*1024*1024
FORMAT='WoTQuartermaster independent gzip blocks candidate 1'
HEX=re.compile(r'[a-f0-9]{64}\Z')


def digest(raw):return hashlib.sha256(raw).hexdigest()
def canonical(value):return json.dumps(value,ensure_ascii=False,separators=(',',':'),allow_nan=False).encode('utf-8')
def file_hash(path,cancel=None):
    h=hashlib.sha256(); size=0
    with open(path,'rb') as f:
        for chunk in iter(lambda:f.read(1024*1024),b''):
            if cancel and cancel.is_set():raise ValueError('Cancelled')
            size+=len(chunk)
            h.update(chunk)
    return h.hexdigest()


def open_pack(path):
    if Path(path).is_symlink():raise ValueError('Unsafe pack path')
    db=sqlite3.connect(Path(path).resolve().as_uri()+'?mode=ro&immutable=1',uri=True)
    db.execute('PRAGMA trusted_schema=OFF');db.execute('PRAGMA query_only=ON')
    return db


def decode(codec,n,size,raw_hash,row_hash,blob,width):
    if type(n) is not int or not 1<=n<=MAX_ROWS or not 1<=size<=MAX_BLOCK or len(blob)>MAX_BLOCK:raise ValueError('Invalid block limits')
    with gzip.GzipFile(fileobj=io.BytesIO(blob)) as f:raw=f.read(size+1)
    if len(raw)!=size or digest(raw)!=raw_hash:raise ValueError('Block checksum mismatch')
    data=json.loads(raw)
    if codec=='rows':rows=data
    elif codec=='columns':
        if len(data)!=width:raise ValueError('Column count mismatch')
        cols=[]; expanded=0
        for x in data:
            if not isinstance(x,list) or len(x)<2:raise ValueError('Invalid encoded column')
            tag=x[0]
            if tag=='c' and len(x)==2:
                expanded+=len(canonical(x[1]))*n;v=[x[1]]*n
            elif tag=='d' and len(x)==2 and len(x[1])==n and all(type(a) is int for a in x[1]):v=list(itertools.accumulate(x[1]))
            elif tag=='r' and len(x)==2:v=x[1]
            elif tag=='s' and len(x)==3 and len(x[2])==n and all(type(i) is int and 0<=i<len(x[1]) for i in x[2]):
                sizes=[len(canonical(item)) for item in x[1]];expanded+=sum(sizes[i] for i in x[2]);v=[x[1][i] for i in x[2]]
            else:raise ValueError('Unknown or invalid column encoding')
            if tag in ('d','r'):expanded+=len(canonical(v))
            if expanded>MAX_DECODED:raise ValueError('Decoded block exceeds size limit')
            if len(v)!=n:raise ValueError('Column row count mismatch')
            cols.append(v)
        rows=list(zip(*cols))
    else:raise ValueError('Unknown block codec')
    if len(rows)!=n or any(not isinstance(r,(list,tuple)) or len(r)!=width for r in rows):raise ValueError('Block row count or width mismatch')
    if digest(canonical(rows))!=row_hash:raise ValueError('Decoded row checksum mismatch')
    return rows


def key(values):
    parts=[]
    for v in values:
        if v is None:parts.append('0!')
        elif type(v) is int and -(1<<63)<=v<(1<<63):parts.append('1'+format(v+(1<<63),'016x')+'!')
        elif isinstance(v,str):parts.append('2'+v.encode('utf-8').hex()+'!')
        else:raise ValueError('Unsupported index key')
    return ''.join(parts)


class Pack:
    def __init__(self,path):
        self.path=Path(path);self.lock=threading.RLock();self.cache=OrderedDict();self.cache_bytes=0
        with closing(open_pack(path)) as db:
            tables={r[0] for r in db.execute("SELECT name FROM sqlite_schema WHERE type='table' AND sql NOT LIKE 'CREATE VIRTUAL TABLE%'")}
            if not {'manifest','retrieval_manifest','qm_reference_manifest','sections','retrieval_sections','blocks','retrieval_blocks','qm_reference_rules'}<=tables:raise ValueError('Required physical pack tables missing')
            self.manifest={k:json.loads(v) for k,v in db.execute('SELECT key,value FROM manifest')}
            self.index={k:json.loads(v) for k,v in db.execute('SELECT key,value FROM retrieval_manifest')}
            self.reference={k:json.loads(v) for k,v in db.execute('SELECT key,value FROM qm_reference_manifest')}
            if self.manifest.get('format')!=FORMAT or self.index.get('format_version')!=1 or self.reference.get('format_version')!=1:raise ValueError('Unsupported QMPACK format')
            if self.index.get('source_sha256')!=self.manifest.get('source_sha256'):raise ValueError('Index/source mismatch')
            self.sections={n:(i,json.loads(c),json.loads(s),r,h) for i,n,c,s,r,h in db.execute('SELECT id,name,columns_json,sort_json,row_count,sha256 FROM sections')}
            self.indices={n:(w,json.loads(c),r,h) for n,w,c,r,h in db.execute('SELECT name,key_width,columns_json,row_count,sha256 FROM retrieval_sections')}
            if not self.sections or not self.indices or len(self.sections)>256 or len(self.indices)>256:raise ValueError('Invalid catalogue section count')
    def info(self):
        info=dict(revision=self.reference['reference_revision'],sections=len(self.sections),rows=sum(s[3] for s in self.sections.values()),indices=len(self.indices),index_rows=sum(s[2] for s in self.indices.values()),rules=self.reference['rule_count'],compatibility='Not checked against live game',quality='Offline candidate')
        local=self.manifest.get('local_definition_maintenance')
        if isinstance(local,dict):
            info['local_definitions']=local
            if local.get('pending_members'):info['quality']='Offline candidate — changed definitions pending reconciliation'
        return info
    def validate(self,cancel=None):
        total=0
        with closing(open_pack(self.path)) as db:
            if db.execute('PRAGMA integrity_check').fetchall()!=[('ok',)]:raise ValueError('SQLite integrity failure')
            for indexed,sections in ((False,self.sections),(True,self.indices)):
                table='retrieval_blocks' if indexed else 'blocks'; field='name' if indexed else 'section'
                for name,meta in sections.items():
                    w,cols,expected=(meta[0],meta[1],meta[2]) if indexed else (0,meta[1],meta[3]); count=0; previous=None; ordinal=0; section_hash=hashlib.sha256()
                    if not cols or len(cols)>128 or len(set(cols))!=len(cols) or indexed and not 1<=w<=len(cols):raise ValueError('Invalid section metadata')
                    for o,first,last,n,codec,size,rh,dh,blob in db.execute(f'SELECT ordinal,first_key,last_key,row_count,codec,raw_bytes,raw_sha256,row_sha256,payload FROM {table} WHERE {field}=? ORDER BY ordinal',(name if indexed else meta[0],)):
                        if cancel and cancel.is_set():raise ValueError('Cancelled')
                        if o!=ordinal:raise ValueError('Non-contiguous block order')
                        rows=decode(codec,n,size,rh,dh,blob,len(cols)); ordinal+=1;count+=n;total+=1;section_hash.update(canonical(rows))
                        if indexed:
                            keys=[key(r[:w]) for r in rows]
                            if keys[0]!=first or keys[-1]!=last or previous is not None and first<previous or any(a>b for a,b in zip(keys,keys[1:])):raise ValueError('Index boundaries/order mismatch')
                            previous=last
                        else:
                            pos=cols.index(meta[2][0])
                            if rows[0][pos]!=first or rows[-1][pos]!=last:raise ValueError('Source block boundaries mismatch')
                    if count!=expected or section_hash.hexdigest()!=meta[-1]:raise ValueError('Section count or checksum mismatch')
            count=0
            for name,category,status,scope,source,size,h,blob in db.execute('SELECT * FROM qm_reference_rules'):
                if not 0<size<=1048576:raise ValueError('Reference size invalid')
                with gzip.GzipFile(fileobj=io.BytesIO(blob)) as f:raw=f.read(size+1)
                if len(raw)!=size or digest(raw)!=h:raise ValueError('Reference checksum mismatch')
                json.loads(raw);json.loads(source);count+=1
            if count!=self.reference['rule_count']:raise ValueError('Reference record count mismatch')
            if total!=sum(db.execute('SELECT count(*) FROM '+t).fetchone()[0] for t in ('blocks','retrieval_blocks')):raise ValueError('Unreferenced blocks')
        return self.info()
    def lookup(self,name,values,limit=100):
        if name not in self.indices or type(limit) is not int or not 1<=limit<=1000:raise ValueError('Invalid lookup')
        w,cols,_,_=self.indices[name]
        if not 1<=len(values)<=w:raise ValueError('Invalid key width')
        prefix=key(values); result=[]
        with self.lock,closing(open_pack(self.path)) as db:
            # Inclusive prefix interval handles matching keys crossing block boundaries.
            for ordinal,n,codec,size,rh,dh,blob in db.execute('SELECT ordinal,row_count,codec,raw_bytes,raw_sha256,row_sha256,payload FROM retrieval_blocks WHERE name=? AND last_key>=? AND first_key<=? ORDER BY ordinal',(name,prefix,prefix+'\uffff')):
                ck=(name,ordinal)
                if ck in self.cache:
                    rows,weight=self.cache.pop(ck);self.cache[ck]=(rows,weight)
                else:
                    rows=decode(codec,n,size,rh,dh,blob,len(cols));weight=len(canonical(rows))+n*len(cols)*48
                    if weight<=8*1024*1024:
                        while self.cache and self.cache_bytes+weight>8*1024*1024:
                            _,(_,old)=self.cache.popitem(last=False);self.cache_bytes-=old
                        self.cache[ck]=(rows,weight);self.cache_bytes+=weight
                for row in rows:
                    if tuple(row[:len(values)])==tuple(values):
                        result.append(dict(zip(cols,row)))
                        if len(result)>=limit:return result
        return result
    def source_rows(self,name,first_key,limit=100):
        if name not in self.sections or type(limit) is not int or not 1<=limit<=1000:raise ValueError('Invalid source query')
        ident,cols,sort,_,_=self.sections[name];pos=cols.index(sort[0]);result=[]
        with closing(open_pack(self.path)) as db:
            for n,codec,size,rh,dh,blob in db.execute('SELECT row_count,codec,raw_bytes,raw_sha256,row_sha256,payload FROM blocks WHERE section=? AND first_key<=? AND last_key>=? ORDER BY ordinal',(ident,first_key,first_key)):
                for row in decode(codec,n,size,rh,dh,blob,len(cols)):
                    if row[pos]==first_key:
                        result.append(dict(zip(cols,row)))
                        if len(result)>=limit:return result
        return result
    def rule(self,name):
        with closing(open_pack(self.path)) as db:
            r=db.execute('SELECT category,status,scope,source_json,raw_bytes,sha256,payload FROM qm_reference_rules WHERE rule_key=?',(name,)).fetchone()
            if r is None:return None
            if not 0<r[4]<=1048576:raise ValueError('Reference size invalid')
            with gzip.GzipFile(fileobj=io.BytesIO(r[6])) as f:raw=f.read(r[4]+1)
            if not 0<r[4]<=1048576 or len(raw)!=r[4] or digest(raw)!=r[5]:raise ValueError('Reference checksum mismatch')
            return dict(category=r[0],status=r[1],scope=r[2],source=json.loads(r[3]),value=json.loads(raw))


class Catalogue:
    """Digest-named immutable generations plus atomic active pointer; preserve old pack."""
    def __init__(self,root):
        self.root=Path(root)/'database';self.pointer=self.root/'catalogue.json';self.pack=None;self.error=None;self.lock=threading.RLock();self.sha=None
    def load(self,cancel=None):
        with self.lock:
            if not self.pointer.exists() and not self.pointer.is_symlink():return None
            try:
                if self.pointer.is_symlink() or self.pointer.stat().st_size>4096:raise ValueError('Unsafe catalogue pointer')
                pointer=json.loads(self.pointer.read_text());h=pointer['sha256']
                if type(pointer.get('schema')) is not int or pointer.get('schema')!=1:raise ValueError('Unsupported catalogue pointer')
                if not isinstance(h,str) or not HEX.fullmatch(h):raise ValueError('Invalid catalogue digest')
                p=self.root/(h+'.qmpack')
                if p.is_symlink() or file_hash(p,cancel)!=h:raise ValueError('Catalogue checksum mismatch')
                pack=Pack(p);self.pack=pack;self.sha=h;self.error=None
                return pack.info()
            except (OSError,ValueError,TypeError,KeyError,sqlite3.Error) as e:self.error=str(e);raise
    def install(self,source,cancel=None,before_activate=None):
        source=Path(source)
        if source.is_symlink() or not source.is_file():raise ValueError('Select a regular QMPACK file')
        if shutil.disk_usage(self.root).free<source.stat().st_size+64*1024*1024:raise OSError('Insufficient disk space for catalogue installation')
        fd,tmp=tempfile.mkstemp(prefix='.qmpack-',dir=self.root);p=Path(tmp)
        try:
            h=hashlib.sha256();size=0
            with os.fdopen(fd,'wb') as out,source.open('rb') as inp:
                for chunk in iter(lambda:inp.read(1024*1024),b''):
                    if cancel and cancel.is_set():raise ValueError('Cancelled')
                    size+=len(chunk)
                    h.update(chunk);out.write(chunk)
                out.flush();os.fsync(out.fileno())
            pack=Pack(p);info=pack.validate(cancel);sha=h.hexdigest();dest=self.root/(sha+'.qmpack')
            if self.pack:
                with closing(open_pack(self.pack.path)) as old, closing(open_pack(p)) as new:
                    prior={r[0]:r[1:] for r in old.execute('SELECT rule_key,category,status,scope,source_json,sha256 FROM qm_reference_rules')}; candidate={r[0]:r[1:] for r in new.execute('SELECT rule_key,category,status,scope,source_json,sha256 FROM qm_reference_rules')}
                    if any(candidate.get(k)!=v for k,v in prior.items()):raise ValueError('Protected reference change requires review')
            with self.lock:
                if cancel and cancel.is_set():raise ValueError('Cancelled')
                if before_activate is not None:before_activate()
                if dest.is_symlink():raise ValueError('Unsafe destination')
                if not dest.exists():os.replace(p,dest)
                elif file_hash(dest,cancel)!=sha:raise ValueError('Existing generation damaged; preserved')
                new=Pack(dest);atomic_text(self.pointer,json.dumps({'schema':1,'sha256':sha})+'\n');self.pack=new;self.sha=sha;self.error=None
            return info
        finally:p.unlink(missing_ok=True)
    def status(self):
        p=self.pack
        return p.info() if p else None
