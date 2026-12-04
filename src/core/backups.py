"""Local verified backups and restart-bound, journalled restore. No game writes."""
from __future__ import annotations
import hashlib
import json
import os
import re
import shutil
import sqlite3
import stat
import tempfile
import threading
import time
import zipfile
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from uuid import uuid4
from .foundation import VERSION, FOLDERS, Settings, atomic_text
from .database import SCHEMA, PlayerDB
from .qmpack import Catalogue
from .modules import ModuleStore
from .diagnostics import clean

INTERVAL=86400
KEEP=3
FORMAT='wotquartermaster-backup'
MANIFEST='manifest.json'
CHUNK=1024*1024
MAX_TOTAL=16*1024**3
MAX_FILES=100000
MAX_MANIFEST=16*1024**2
PLAYER='database/player.sqlite3'
SIDECARS=tuple(PLAYER+s for s in ('-wal','-shm','-journal'))
NORMAL_DIRS={'player','data','pending'}
FULL_DIRS=(set(FOLDERS)-{'backups'})|NORMAL_DIRS
KINDS={'automatic','manual','full','recovery'}
HEX=re.compile(r'[0-9a-f]{64}\Z')
RESERVED=re.compile(r'(?i)(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\..*)?\Z')

def cancelled(cancel):
    if cancel is not None and cancel.is_set():raise ValueError('Backup operation cancelled')

def unsafe(p):
    try:s=p.lstat()
    except FileNotFoundError:return False
    return stat.S_ISLNK(s.st_mode) or bool(getattr(s,'st_file_attributes',0)&0x400)

def safe_name(name):
    if not isinstance(name,str) or not name or len(name)>1024 or '\\' in name or ':' in name or name.startswith('/'):
        raise ValueError('Unsafe archive path')
    parts=name.split('/')
    if any(not p or p in ('.','..') or p[-1] in ' .' or RESERVED.fullmatch(p) or any(ord(c)<32 or c in '<>"|?*' for c in p) for p in parts):
        raise ValueError('Unsafe archive path')
    if PurePosixPath(name).as_posix()!=name:raise ValueError('Unsafe archive path')
    return parts

def permitted(name,kind):
    parts=safe_name(name); first=parts[0]
    if name in ('settings.ini',PLAYER):return True
    if name in SIDECARS:return kind=='recovery'
    if parts[:2]==['cache','suitability']:return False  # Regenerable derived cache, not player history.
    if name in ('database/reference-current.sqlite3-journal','database/reference-current.sqlite3-wal','database/reference-current.sqlite3-shm'):return False
    if parts[:3]==['database','pending','battle-results'] and parts[-1].endswith(('.tmp','.bak')):return False
    if len(parts)>1 and (first in NORMAL_DIRS or parts[:2]==['database','pending']):return True
    if kind not in ('full','recovery'):return False
    if first in FULL_DIRS and len(parts)>1:
        if any(p.startswith(('.qmpack-','.restore-','.backup-')) for p in parts):return False
        if first=='updates' and len(parts)>1 and parts[1] in ('staging','temp','download','downloads'):return False
        return True
    # Other ordinary portable root files, not executable or lifecycle files.
    return len(parts)==1 and not first.startswith('.') and first.lower()!=MANIFEST and Path(first).suffix.lower() not in ('.exe','.dll','.py','.pyw','.bat','.cmd','.ps1','.msi','.com','.scr','.zip') 

def inside(root,name):
    parts=safe_name(name); p=Path(root)
    if unsafe(p):raise ValueError('Unsafe storage root')
    for x in parts:
        p=p/x
        if unsafe(p):raise ValueError('Symbolic link or reparse point rejected')
    return p

def collect(root,kind):
    root=Path(root); out=[]
    for p in sorted(root.iterdir()):
        if p.name in FULL_DIRS:
            if unsafe(p) or not p.is_dir():raise ValueError('Unsafe portable folder')
            if kind not in ('full','recovery') and p.name not in NORMAL_DIRS|{'database'}:continue
            for base,dirs,names in os.walk(p,followlinks=False):
                base=Path(base)
                for d in list(dirs):
                    q=base/d; rel=q.relative_to(root).as_posix()
                    if not permitted(rel+'/placeholder',kind):dirs.remove(d);continue
                    if unsafe(q):raise ValueError('Unsafe portable subfolder')
                for n in names:
                    q=base/n; rel=q.relative_to(root).as_posix()
                    if permitted(rel,kind):
                        if unsafe(q) or not q.is_file():raise ValueError('Unsafe portable file')
                        out.append(rel)
        elif permitted(p.name,kind) and p.name!='settings.ini':
            if unsafe(p):raise ValueError('Unsafe portable root file')
            if p.is_file():out.append(p.name)
        elif p.name=='settings.ini':
            if unsafe(p) or not p.is_file():raise ValueError('Unsafe settings file')
            out.append(p.name)
    return sorted(set(out))

def check_names(names):
    seen=set(); dirs=set()
    for n in names:
        parts=safe_name(n); key=n.casefold()
        if key in seen or key in dirs:raise ValueError('Duplicate or conflicting archive path')
        parents={'/'.join(parts[:i]).casefold() for i in range(1,len(parts))}
        if parents&seen:raise ValueError('Conflicting archive path')
        seen.add(key);dirs.update(parents)

def copy_stream(inp,out,cancel=None,limit=MAX_TOTAL):
    h=hashlib.sha256();size=0
    while True:
        cancelled(cancel); data=inp.read(CHUNK)
        if not data:break
        size+=len(data)
        if size>limit:raise ValueError('Backup size limit exceeded')
        h.update(data)
        if out is not None:out.write(data)
    return {'size':size,'sha256':h.hexdigest()}

def retry_replace(src,dst):
    for attempt in range(6):
        try:os.replace(src,dst);return
        except PermissionError:
            if attempt==5:raise
            time.sleep(.05*2**attempt)

def startup_record(folder,event,message):
    """Separate from logs that may themselves be restored."""
    try:
        with inside(folder,'restore-startup.log').open('a',encoding='utf-8') as out:
            out.write(json.dumps(dict(time=datetime.now(timezone.utc).isoformat(),version=VERSION,event=event,message=clean(message)))+'\n')
            out.flush();os.fsync(out.fileno())
    except (OSError,ValueError):pass

def terminal_status(pending):
    p=inside(pending,'terminal.json')
    if not p.exists():return None
    try:
        if p.stat().st_size>4096:return None
        s=json.loads(p.read_text(encoding='utf-8')).get('status')
        return s if s in ('restored','rolled-back','abandoned','cancelled') else None
    except (OSError,ValueError,AttributeError):return None

def retire_pending(pending,status):
    """Never recursively delete the active transaction pathname."""
    folder=pending.parent
    if not pending.exists():return True
    try:atomic_text(inside(pending,'terminal.json'),json.dumps({'status':status}))
    except (OSError,ValueError) as e:startup_record(folder,'RESTORE_MARKER_FAILED',str(e))
    dest=inside(folder,'.restore_'+status.replace('-','_')+'_'+uuid4().hex)
    try:retry_replace(pending,dest)
    except (OSError,ValueError) as e:
        startup_record(folder,'RESTORE_RETIRE_DEFERRED',str(e));return False
    if status=='restored':
        try:shutil.rmtree(dest)
        except OSError as e:startup_record(folder,'RESTORE_CLEANUP_DEFERRED',str(e))
    return True

def atomic_copy(src,dst,cancel=None):
    dst.parent.mkdir(parents=True,exist_ok=True)
    fd,tmp=tempfile.mkstemp(prefix='.backup-',dir=dst.parent)
    try:
        with os.fdopen(fd,'wb') as out,src.open('rb') as inp:
            copy_stream(inp,out,cancel);out.flush();os.fsync(out.fileno())
        retry_replace(tmp,dst)
    finally:Path(tmp).unlink(missing_ok=True)

def validate_snapshot(root,kind,cancel=None):
    cancelled(cancel)
    if not inside(root,PLAYER).is_file() or not inside(root,'settings.ini').is_file():raise ValueError('Required player database or settings missing')
    player=PlayerDB(root)
    if player.status(verify=True)['status']!='Verified':raise ValueError('Invalid player database in backup')
    if Settings(root).warnings:raise ValueError('Invalid application settings in backup')
    if kind=='full':
        cat=Catalogue(root)
        if cat.pointer.exists():cat.load(cancel)
        if (Path(root)/'modules'/'installed-alpha.json').exists():
            store=ModuleStore(root)
            if store.error:raise ValueError('Invalid module index')
            for mid,e in store.entries.items():
                cancelled(cancel);store.read(mid,e)

def inspect_archive(path,cancel=None,extract=None,compatible=False):
    path=Path(path)
    if unsafe(path) or not path.is_file():raise ValueError('Backup is not a regular file')
    with zipfile.ZipFile(path) as z:
        infos=z.infolist()
        if len(infos)>MAX_FILES+1 or sum(i.file_size for i in infos)>MAX_TOTAL+MAX_MANIFEST:raise ValueError('Archive exceeds safety limits')
        names=[i.filename for i in infos];check_names(names)
        if MANIFEST not in names or z.getinfo(MANIFEST).file_size>MAX_MANIFEST:raise ValueError('Missing or excessive backup manifest')
        m=json.loads(z.read(MANIFEST))
        if not isinstance(m,dict) or set(m)!={'format','schema','kind','created','core','player_schema','files'} or m['format']!=FORMAT or type(m['schema']) is not int or m['schema']!=1 or m['kind'] not in KINDS or not isinstance(m['files'],dict) or type(m['created']) not in (int,float) or not 0<m['created']<=time.time()+300 or type(m['player_schema']) is not int or not isinstance(m['core'],str):raise ValueError('Invalid backup manifest')
        if compatible and (m['kind']=='recovery' or m['core'] not in (VERSION,'A-v0.1.3','A-v0.1.3.1','A-v0.1.4','A-v0.1.4.1','A-v0.1.5','A-v0.2.0','A-v0.2.1','A-v0.2.1.1','A-v0.2.2','A-v0.2.2.1','A-v0.2.2.2','A-v0.2.3','A-v0.2.3.1','A-v0.2.3.2','A-v0.2.4','A-v0.2.4.1','A-v0.2.4.2','A-v0.2.4.3','A-v0.2.4.4','A-v0.3.0','A-v0.3.1','A-v0.3.2','A-v0.3.2.1','A-v0.3.3') or m['player_schema']!=SCHEMA):raise ValueError('Backup requires a compatible application; recovery archives are retained for manual salvage')
        if set(names)!={MANIFEST,*m['files']} or not all(permitted(n,m['kind']) for n in m['files']):raise ValueError('Unexpected backup content')
        for i in infos:
            cancelled(cancel)
            if i.is_dir() or i.flag_bits&1 or stat.S_IFMT(i.external_attr>>16) not in (0,stat.S_IFREG):raise ValueError('Unsafe archive member')
            if i.filename==MANIFEST:continue
            e=m['files'][i.filename]
            if not isinstance(e,dict) or set(e)!={'size','sha256'} or type(e['size']) is not int or e['size']!=i.file_size or not isinstance(e['sha256'],str) or not HEX.fullmatch(e['sha256']):raise ValueError('Invalid file manifest')
            with z.open(i) as inp:
                if extract is None:actual=copy_stream(inp,None,cancel,e['size'])
                else:
                    dest=inside(extract,i.filename);dest.parent.mkdir(parents=True,exist_ok=True)
                    with dest.open('xb') as out:actual=copy_stream(inp,out,cancel,e['size'])
            if actual!=e:raise ValueError('Backup checksum mismatch')
    if compatible and extract is not None:validate_snapshot(extract,m['kind'],cancel)
    return m

def write_archive(path,source,names,kind,cancel=None,created=None):
    check_names(names)
    if len(names)>MAX_FILES or not all(permitted(n,kind) for n in names):raise ValueError('Unsafe backup contents')
    fd,tmp=tempfile.mkstemp(prefix='.backup-',suffix='.tmp',dir=path.parent);os.close(fd)
    tmp=Path(tmp)
    try:
        m=dict(format=FORMAT,schema=1,kind=kind,created=time.time() if created is None else created,core=VERSION,player_schema=SCHEMA,files={})
        total=0
        with zipfile.ZipFile(tmp,'w',compression=zipfile.ZIP_DEFLATED,compresslevel=3,allowZip64=True) as z:
            for name in names:
                cancelled(cancel);p=inside(source,name)
                with p.open('rb') as inp,z.open(name,'w',force_zip64=True) as out:
                    e=copy_stream(inp,out,cancel,MAX_TOTAL-total)
                total+=e['size'];m['files'][name]=e
            z.writestr(MANIFEST,json.dumps(m,sort_keys=True,separators=(',',':'),allow_nan=False))
        with tmp.open('rb+') as f:os.fsync(f.fileno())
        inspect_archive(tmp,cancel)
        cancelled(cancel);os.replace(tmp,path)
        return m
    finally:tmp.unlink(missing_ok=True)

def filename(kind,now=None):
    dt=datetime.fromtimestamp(time.time() if now is None else now,timezone.utc)
    return dt.strftime('%Y-%m-%d_%H%M%S_%f')+'_'+kind+'_'+uuid4().hex[:8]+'.zip'

class Backups:
    def __init__(self,root,player,log,catalogue=None):
        self.root=Path(root).resolve();self.player=player;self.log=log;self.catalogue=catalogue;self.lock=threading.RLock()
        self.folder=inside(self.root,'backups');self.folder.mkdir(exist_ok=True)
        for n in ('automatic','manual','full','recovery'):
            inside(self.folder,n).mkdir(exist_ok=True)
        self.pending=self.folder/'.restore'
    def local(self,path):
        p=Path(path)
        if p.parent.parent!=self.folder or p.parent.name not in ('automatic','manual','full','recovery') or p.suffix.lower()!='.zip':raise ValueError('Select a managed backup')
        return inside(self.folder,p.relative_to(self.folder).as_posix())
    def inventory(self,cancel=None):
        rows=[]
        for group in ('automatic','manual','full','recovery'):
            for p in sorted(inside(self.folder,group).glob('*.zip')):
                cancelled(cancel)
                try:
                    m=inspect_archive(p,cancel);rows.append(dict(path=str(p),group=group,kind=m['kind'],created=m['created'],core=m['core'],size=p.stat().st_size,status='Verified',count=len(m['files'])))
                except Exception:
                    cancelled(cancel);rows.append(dict(path=str(p),group=group,kind=group,created=0,core='Unknown',size=0,status='Invalid',count=0))
        return sorted(rows,key=lambda r:r['created'],reverse=True)
    @staticmethod
    def latest(rows):
        return max((r['created'] for r in rows if r['status']=='Verified' and r['kind'] in ('automatic','manual','full')),default=0)
    def due(self,rows,now=None):
        return (time.time() if now is None else now)-self.latest(rows)>=INTERVAL
    def create(self,kind,cancel=None,now=None):
        if kind not in ('automatic','manual','full'):raise ValueError('Invalid backup type')
        with self.lock:
            self.log.debug('Backup','BACKUP_START',kind)
            try:
                with tempfile.TemporaryDirectory(prefix='.backup-',dir=self.folder) as d:
                    stage=Path(d)
                    with self.player.lock:
                        if self.player.error:raise ValueError('Player database unavailable; original preserved')
                        dest=inside(stage,PLAYER);dest.parent.mkdir(parents=True,exist_ok=True)
                        with self.player.connect() as src,closing(sqlite3.connect(dest)) as dst:
                            src.backup(dst,pages=128,progress=lambda *_:cancelled(cancel))
                        # No live collection in this milestone. Future Connector must
                        # acquire this same snapshot fence for external pending writes.
                        lock=self.catalogue.lock if self.catalogue is not None else self.lock
                        with lock:
                            for n in collect(self.root,kind):
                                if n!=PLAYER:atomic_copy(inside(self.root,n),inside(stage,n),cancel)
                    validate_snapshot(stage,kind,cancel)
                    target=inside(self.folder,kind)/filename(kind,now)
                    write_archive(target,stage,collect(stage,kind),kind,cancel,now)
                if kind=='automatic':
                    rows=self.inventory(cancel)
                    verified=[r for r in rows if r['group']=='automatic' and r['kind']=='automatic' and r['status']=='Verified']
                    for old in verified[KEEP:]:
                        cancelled(cancel);self.local(old['path']).unlink()
                self.log.normal('Backup','BACKUP_COMPLETE',kind);return target
            except Exception as e:
                self.log.error('Backup','BACKUP_FAILED','Backup failed; prior verified files preserved',exception=e);raise
    def maintain(self,cancel=None):
        with self.lock:
            rows=self.inventory(cancel)
            if self.due(rows):self.create('automatic',cancel);rows=self.inventory(cancel)
            return rows
    def import_file(self,source,cancel=None):
        with self.lock:
            source=Path(source)
            if unsafe(source):raise ValueError('Unsafe import path')
            dest=inside(self.folder,'manual')/filename('import')
            tmp=dest.with_suffix('.tmp')
            try:
                atomic_copy(source,tmp,cancel);inspect_archive(tmp,cancel);os.replace(tmp,dest)
                self.log.normal('Backup','BACKUP_IMPORTED','Archive verified and imported')
            finally:tmp.unlink(missing_ok=True)
    def stage_restore(self,path,cancel=None):
        with self.lock:
            if self.pending.exists() or unsafe(self.pending):raise ValueError('A restore is already pending or cleanup is deferred')
            p=self.local(path)
            stage=Path(tempfile.mkdtemp(prefix='.backup-',dir=self.folder))
            try:
                ready=stage/'ready';ready.mkdir();archive=ready/'restore.zip';atomic_copy(p,archive,cancel)
                extracted=stage/'validate';extracted.mkdir()
                inspect_archive(archive,cancel,extracted,compatible=True);cancelled(cancel)
                retry_replace(ready,self.pending)
                self.log.normal('Backup','RESTORE_STAGED','Restore staged for next launch')
            finally:
                try:shutil.rmtree(stage)
                except OSError as e:self.log.error('Backup','RESTORE_STAGE_CLEANUP_DEFERRED','Temporary files retained',exception=e)
    def cancel_restore(self):
        with self.lock:
            if not self.pending.exists():return
            if inside(self.pending,'journal.json').exists():raise ValueError('Recovery journal exists; restart to recover safely')
            status=terminal_status(self.pending)
            if not retire_pending(self.pending,status or 'cancelled'):raise ValueError('Restore directory locked; close other programs and retry')
            self.log.normal('Backup','RESTORE_CANCELLED','Pending restore retired; originals preserved')
    def delete(self,path):
        with self.lock:
            p=self.local(path)
            if self.pending.exists():raise ValueError('Restore pending; deletion deferred')
            p.unlink();self.log.normal('Backup','BACKUP_DELETED','Selected backup removed')

def apply_pending(root,progress=None):
    """Before settings, DB, logs or modules open. Fail closed if rollback is uncertain."""
    root=Path(root).resolve();folder=inside(root,'backups');pending=inside(folder,'.restore')
    if not pending.exists():return None
    def report(event,message):
        startup_record(folder,event,message)
        if progress:progress(message)
    report('RESTORE_BEGIN','Checking pending restoration…')
    if not pending.is_dir():raise ValueError('Invalid restore directory; files preserved')
    journal=inside(pending,'journal.json');committed=inside(pending,'committed')
    old=inside(pending,'old');new=inside(pending,'new')
    def rollback(plan):
        if set(plan) not in ({'targets','originals'},{'targets','originals','checksums'}) or not isinstance(plan['targets'],list) or not isinstance(plan['originals'],list):raise ValueError('Invalid recovery plan')
        check_names(plan['targets']);check_names(plan['originals'])
        originals=set(plan['originals'])
        if not originals<=set(plan['targets']) or not all(permitted(n,'recovery') for n in plan['targets']):raise ValueError('Unsafe recovery plan')
        checks=plan.get('checksums')
        if checks is not None and (not isinstance(checks,dict) or set(checks)!=originals):raise ValueError('Invalid recovery checksums')
        for n in originals:
            p=inside(old,n)
            if not p.is_file():raise ValueError('Recovery original missing; files retained')
            if checks is not None:
                with p.open('rb') as inp:
                    if copy_stream(inp,None)!=checks[n]:raise ValueError('Recovery checksum mismatch')
        report('RESTORE_ROLLBACK','Recovering original files…')
        for n in plan['targets']:
            dest=inside(root,n)
            if n in originals:atomic_copy(inside(old,n),dest)
            else:dest.unlink(missing_ok=True)
        committed.unlink(missing_ok=True)
        atomic_text(inside(pending,'terminal.json'),json.dumps({'status':'rolled-back'}))
        journal.unlink()
    def finish(status):
        report('RESTORE_'+status.replace('-','_').upper(),{
            'restored':'Restoration completed and verified.',
            'rolled-back':'Restoration failed; original files recovered.',
            'abandoned':'Restoration could not start; live data was not changed.',
            'cancelled':'Restoration cancelled; live data was not changed.'
        }[status])
        if not retire_pending(pending,status):
            report('RESTORE_CLEANUP_DEFERRED','Cleanup deferred; recovery files preserved.')
        return status
    if journal.exists():
        try:rollback(json.loads(journal.read_text(encoding='utf-8')))
        except Exception as e:
            report('RESTORE_RECOVERY_BLOCKED',f'{type(e).__name__}: {e}')
            raise ValueError('Recovery could not finish safely. Do not delete recovery files. See backups/restore-startup.log.') from e
        return finish('rolled-back')
    status=terminal_status(pending)
    if status:return finish(status)
    if committed.exists():return finish('restored')
    try:
        archive=inside(pending,'restore.zip')
        if not archive.is_file():raise ValueError('Staged backup archive missing or inaccessible')
        # A journal has not yet been published: no live files were replaced.
        for p in (new,old):
            if p.exists():retry_replace(p,inside(pending,p.name+'-previous-'+uuid4().hex))
            p.mkdir()
        report('RESTORE_VALIDATE','Verifying and extracting staged backup…')
        m=inspect_archive(archive,extract=new,compatible=True)
        scope='full' if m['kind']=='full' else 'manual'
        if scope=='full':Settings(new).update(third_party_modules='no',safe_modules='yes')
        report('RESTORE_SNAPSHOT','Saving current installation for recovery…')
        targets=set(collect(root,scope))|set(m['files'])|set(SIDECARS)
        originals=[];checksums={}
        for n in sorted(targets):
            p=inside(root,n)
            if p.exists():
                if not p.is_file():raise ValueError('Restore destination is not a regular file')
                saved=inside(old,n);atomic_copy(p,saved);originals.append(n)
                with saved.open('rb') as inp:checksums[n]=copy_stream(inp,None)
        recovery=inside(folder,'recovery');recovery.mkdir(exist_ok=True)
        verified=write_archive(recovery/filename('recovery'),old,originals,'recovery')
        if verified['files']!=checksums:raise ValueError('Recovery archive checksum mismatch')
        plan={'targets':sorted(targets),'originals':originals,'checksums':checksums}
        atomic_text(journal,json.dumps(plan,sort_keys=True))
    except Exception as e:
        report('RESTORE_PREFLIGHT_FAILED',f'{type(e).__name__}: {e}')
        if journal.exists():raise ValueError('Recovery journal present; restart for safe recovery') from e
        return finish('abandoned')
    try:
        report('RESTORE_APPLY','Restoring files; do not close Quartermaster…')
        for n in plan['targets']:
            dest=inside(root,n)
            if n in m['files']:atomic_copy(inside(new,n),dest)
            else:dest.unlink(missing_ok=True)
        report('RESTORE_VERIFY','Verifying restored database and settings…')
        validate_snapshot(root,scope)
        atomic_text(committed,'1\n');journal.unlink()
    except Exception as e:
        report('RESTORE_APPLY_FAILED',f'{type(e).__name__}: {e}')
        try:rollback(plan)
        except Exception as err:
            report('RESTORE_RECOVERY_BLOCKED',f'{type(err).__name__}: {err}')
            raise ValueError('Recovery could not finish safely. Do not delete recovery files. See backups/restore-startup.log.') from err
        return finish('rolled-back')
    # Post-commit cleanup failures must never roll back or prevent startup.
    return finish('restored')
