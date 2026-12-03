"""Approved, single-stream GitHub updates. No player DB or game-file replacement."""
from __future__ import annotations
import csv, hashlib, json, os, re, shutil, subprocess, sys, time
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import Request, build_opener, HTTPRedirectHandler
from uuid import uuid4
from .foundation import VERSION, MODULE_CORE_VERSION, Settings, atomic_text
from .backups import inside, unsafe, atomic_copy, inspect_archive, cancelled, INTERVAL
from .modules import ModuleStore, Package, version, valid_id, parse_json, MAX_MODULES, MAX_BYTES, OFFICIAL
from .qmpack import Catalogue, Pack, MAX_PACK
from .database import SCHEMA

REPO='itsr0b0tninja/WoTQuartermaster'
MANIFEST='https://raw.githubusercontent.com/'+REPO+'/main/components.json'
RELEASE='https://github.com/'+REPO+'/releases/download/'
EXE='WoTQuartermaster.exe'
INDEX='modules/installed-alpha.json'
TRUST='modules/official-online.json'
POINTER='database/catalogue.json'
HEX=re.compile(r'[a-f0-9]{64}\Z')
TOKEN=re.compile(r'[a-f0-9]{32}\Z')
CORE=re.compile(r'A-v0\.[0-9]{1,4}\.[0-9]{1,4}(?:\.[0-9]{1,4})?\Z')
PATCH=re.compile(r'[0-9]{1,4}(?:\.[0-9]{1,4}){2,3}\Z')
TAG=re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,79}\Z')
REV=re.compile(r'[0-9]{4}-[0-9]{2}-[0-9]{2}\.[0-9]{1,6}\Z')
MAX_EXE=200*1024**2
MAX_JSON=512*1024

def core_tuple(v):
    if not isinstance(v,str) or not CORE.fullmatch(v):raise ValueError('Not an Alpha core version')
    x=tuple(map(int,v[3:].split('.')))
    return x+(0,)*(4-len(x))

def compatible_core(v):
    # Desktop release and module API compatibility are independent.
    core_tuple(v)
    if v==VERSION:return MODULE_CORE_VERSION
    return '.'.join(str(x) for x in core_tuple(v)[:3])
def patch_tuple(v):
    if not isinstance(v,str) or not PATCH.fullmatch(v):raise ValueError('Invalid game patch')
    x=tuple(map(int,v.split('.')));return x+(0,)*(4-len(x))
def revision_tuple(v):
    if not isinstance(v,str) or not REV.fullmatch(v):raise ValueError('Invalid rules revision')
    a,b=v.split('.');return (a,int(b))

def parse_manifest(raw):
    if len(raw)>MAX_JSON:raise ValueError('Manifest too large')
    obj=parse_json(raw)
    if not isinstance(obj,dict) or set(obj)!={'schema','components'} or type(obj['schema']) is not int or obj['schema']!=2 or not isinstance(obj['components'],dict) or len(obj['components'])>MAX_MODULES+2:raise ValueError('Unsupported Alpha component manifest')
    out={}
    for key,e in obj['components'].items():
        if key=='desktop':kind='desktop';limit=MAX_EXE;asset=EXE
        elif key=='database':kind='database';limit=MAX_PACK;asset=None
        elif key.startswith('module:') and valid_id(key[7:]):kind='module';limit=MAX_BYTES;asset=key[7:]+'.qmodule'
        else:raise ValueError('Unknown update component')
        fields={'version','asset','release','url','size','sha256','min_core','max_core','player_schema','notes'}
        if kind=='database':fields|={'reference_revision','distribution_approved'}
        if not isinstance(e,dict) or set(e)!=fields:raise ValueError('Invalid update entry')
        if type(e['size']) is not int or not 0<e['size']<=limit or not isinstance(e['sha256'],str) or not HEX.fullmatch(e['sha256']):raise ValueError('Invalid update size or checksum')
        if not isinstance(e['release'],str) or not TAG.fullmatch(e['release']) or not isinstance(e['notes'],str) or len(e['notes'])>4000:raise ValueError('Invalid release metadata')
        if type(e['player_schema']) is not int or e['player_schema']!=SCHEMA:raise ValueError('Unsupported player schema transition')
        if core_tuple(e['min_core'])>core_tuple(e['max_core']):raise ValueError('Invalid compatibility range')
        if kind=='desktop':
            core_tuple(e['version'])
            if e['release']!=e['version']:raise ValueError('Core release tag must match version')
        elif kind=='module':version(e['version'])
        else:
            patch_tuple(e['version']);revision_tuple(e['reference_revision'])
            if e['distribution_approved'] is not True:raise ValueError('Database distribution not approved')
            asset='quartermaster-'+e['version']+'-'+e['reference_revision']+'.qmpack'
        if e['asset']!=asset or e['url']!=RELEASE+e['release']+'/'+asset:raise ValueError('Unapproved download location')
        out[key]=dict(e)
    return out

class Redirects(HTTPRedirectHandler):
    def redirect_request(self,req,fp,code,msg,headers,newurl):
        u=urlsplit(newurl)
        if u.scheme!='https' or u.username or u.password or u.port not in (None,443) or u.hostname not in ('github.com','release-assets.githubusercontent.com','objects.githubusercontent.com','github-releases.githubusercontent.com','raw.githubusercontent.com'):
            raise ValueError('Unapproved GitHub redirect')
        return super().redirect_request(req,fp,code,msg,headers,newurl)

def open_url(url):return build_opener(Redirects()).open(Request(url,headers={'User-Agent':'WoTQuartermaster-Alpha','Accept-Encoding':'identity'}),timeout=15)
def fetch_manifest(cancel):
    cancelled(cancel)
    with open_url(MANIFEST) as r:raw=r.read(MAX_JSON+1)
    cancelled(cancel);return parse_manifest(raw)

def fingerprint(path,cancel=None,limit=MAX_PACK):
    if unsafe(path) or not path.is_file():raise ValueError('Expected a regular update file')
    h=hashlib.sha256();n=0
    with path.open('rb') as f:
        for data in iter(lambda:f.read(1024*1024),b''):
            cancelled(cancel);n+=len(data)
            if n>limit:raise ValueError('Update file exceeds size limit')
            h.update(data)
    return {'size':n,'sha256':h.hexdigest()}

def verify(path,entry,cancel=None):
    if fingerprint(path,cancel)!={k:entry[k] for k in ('size','sha256')}:raise ValueError('Update checksum or size mismatch')

def download(entry,dest,cancel):
    with open_url(entry['url']) as r,dest.open('xb') as out:
        n=0;h=hashlib.sha256()
        while True:
            cancelled(cancel);chunk=r.read(1024*1024)
            if not chunk:break
            n+=len(chunk)
            if n>entry['size']:raise ValueError('Download exceeds declared size')
            h.update(chunk);out.write(chunk)
        out.flush();os.fsync(out.fileno())
    if n!=entry['size'] or h.hexdigest()!=entry['sha256']:raise ValueError('Download checksum or size mismatch')

def game_closed():
    if os.name!='nt':return False
    p=subprocess.run(['tasklist','/FO','CSV','/NH'],capture_output=True,text=True,errors='replace',timeout=8,creationflags=subprocess.CREATE_NO_WINDOW)
    if p.returncode or not p.stdout.strip():raise OSError('Could not verify game process state')
    rows=list(csv.reader(p.stdout.splitlines()))
    if not rows or any(len(row)<2 for row in rows):raise OSError('Unexpected game process listing')
    return not any(row[0].casefold() in ('worldoftanks.exe','worldoftanks64.exe','worldoftanks32.exe') for row in rows)

def fresh_backup(root,cancel=None):
    # Only locally named automatic/manual/full archives qualify, not imported archives.
    for group in ('automatic','manual','full'):
        for p in sorted(inside(root,'backups/'+group).glob('*.zip'),reverse=True):
            cancelled(cancel)
            if '_import_' in p.name:continue
            try:
                m=inspect_archive(p,cancel)
                if m['kind']==group and m['player_schema']==SCHEMA and 0<=time.time()-m['created']<INTERVAL:return True
            except Exception:cancelled(cancel)
    return False

def ensure_backup(backups,cancel):
    if not fresh_backup(backups.root,cancel):
        backups.create('automatic',cancel)
        if not fresh_backup(backups.root,cancel):raise ValueError('No fresh verified backup; update deferred')

def allowed_target(n):
    return n in (EXE,INDEX,TRUST,POINTER) or bool(re.fullmatch(r'modules/packages/[0-9a-f]{64}\.qmodule|database/[0-9a-f]{64}\.qmpack',n))

def save_json(p,obj):atomic_text(p,json.dumps(obj,sort_keys=True,indent=2)+'\n')
def read_json(p):
    if unsafe(p) or not p.is_file() or p.stat().st_size>MAX_JSON:raise ValueError('Invalid update transaction file')
    return parse_json(p.read_bytes())

def updates_dir(root):
    p=inside(root,'updates');p.mkdir(exist_ok=True);return p

def transaction(root,token):
    if not isinstance(token,str) or not TOKEN.fullmatch(token):raise ValueError('Invalid transaction token')
    return inside(updates_dir(root),'staging/'+token)

def active_token(root):
    p=inside(updates_dir(root),'active.json')
    if not p.exists():return None
    token=read_json(p)['token'];transaction(root,token);return token

def phase(tx):
    return read_json(inside(tx,'state.json'))['phase']

def set_phase(tx,value):save_json(inside(tx,'state.json'),{'phase':value})

def plan_read(tx):
    p=read_json(inside(tx,'plan.json'))
    if not isinstance(p,dict) or set(p)!={'old_core','new_core','targets','old','new','expected_modules','catalogue'}:raise ValueError('Invalid update plan')
    core_tuple(p['old_core']);core_tuple(p['new_core'])
    names=p['targets']
    if not isinstance(names,list) or len(names)>MAX_MODULES*2+5 or len(set(names))!=len(names) or not all(isinstance(n,str) and allowed_target(n) for n in names):raise ValueError('Unsafe update plan')
    for side in ('old','new'):
        if not isinstance(p[side],dict) or set(p[side])!=set(names):raise ValueError('Incomplete update plan')
        for n,e in p[side].items():
            if e is not None and (not isinstance(e,dict) or set(e)!={'size','sha256'} or type(e['size']) is not int or not 0<=e['size']<=MAX_PACK or not isinstance(e['sha256'],str) or not HEX.fullmatch(e['sha256'])):raise ValueError('Invalid update snapshot')
    if not isinstance(p['expected_modules'],list) or not all(valid_id(n) for n in p['expected_modules']):raise ValueError('Invalid module health list')
    if p['catalogue'] is not None and (not isinstance(p['catalogue'],str) or not HEX.fullmatch(p['catalogue'])):raise ValueError('Invalid catalogue health check')
    return p

def snapshot(tx,side,n,source,cancel=None):
    dest=inside(tx,side+'/'+n);dest.parent.mkdir(parents=True,exist_ok=True)
    atomic_copy(source,dest,cancel);return fingerprint(dest,cancel)

def verify_side(tx,plan,side,cancel=None):
    for n,e in plan[side].items():
        if e is not None:verify(inside(tx,side+'/'+n),e,cancel)

def matches_side(root,plan,side,cancel=None):
    for n,e in plan[side].items():
        p=inside(root,n)
        if e is None:
            if p.exists():return False
        elif not p.is_file() or fingerprint(p,cancel)!=e:return False
    return True

def replace_side(root,tx,plan,side):
    verify_side(tx,plan,side)
    for n in plan['targets']:
        dest=inside(root,n);e=plan[side][n]
        if e is None:dest.unlink(missing_ok=True)
        else:atomic_copy(inside(tx,side+'/'+n),dest)
    if not matches_side(root,plan,side):raise ValueError('Update replacement verification failed')

def module_graph(packages,entries,store,settings,approved):
    enabled={n:p for n,p in packages.items() if entries[n]['enabled'] and (p.digest in OFFICIAL or approved.get(n)==p.digest or settings.flag('third_party_modules'))}
    if settings.flag('safe_modules') and enabled:raise ValueError('Exit safe module mode before updating enabled modules')
    visited=set();visiting=set()
    def visit(n):
        if n in visiting:raise ValueError('Cyclic module dependency')
        if n in visited:return
        visiting.add(n)
        for d,v in enabled[n].dependencies.items():
            if d not in enabled or version(enabled[d].version)<version(v):raise ValueError('Missing or incompatible module dependency: '+d)
            visit(d)
        visiting.remove(n);visited.add(n)
    for n in enabled:visit(n)
    return sorted(enabled)

def local_versions(root,manifest,cat):
    store=ModuleStore(root);rows=[]
    for key,e in manifest.items():
        if key=='desktop':
            installed=VERSION;current=core_tuple(installed);offered=core_tuple(e['version'])
            repair=current==offered and (not (Path(root)/EXE).is_file() or fingerprint(Path(root)/EXE)!= {k:e[k] for k in ('size','sha256')})
            available=offered>current or repair
        elif key=='database':
            pack=cat.pack;patch=pack.manifest.get('game_patch') if pack else None
            revision=pack.reference.get('reference_revision') if pack else None
            installed=(str(patch or 'Unknown patch')+' / '+str(revision)) if pack else 'Not installed'
            if patch:
                old=patch_tuple(patch);new=patch_tuple(e['version'])
                available=new>old or (new==old and cat.sha!=e['sha256'])
                if revision and REV.fullmatch(str(revision)) and revision_tuple(e['reference_revision'])<revision_tuple(revision):available=False
            else:available=cat.sha!=e['sha256']
            repair=False
        else:
            mid=key[7:];rec=store.entries.get(mid);installed='Not installed';repair=False
            if rec:
                try:
                    p=store.read(mid,rec);installed=p.version;available=version(e['version'])>version(p.version) or (e['version']==p.version and p.digest!=e['sha256'])
                    repair=e['version']==p.version and p.digest!=e['sha256']
                except Exception:installed='Invalid / incompatible';available=True;repair=True
            else:available=True
        rows.append(dict(key=key,installed=installed,offered=e['version'],available=available,repair=repair,notes=e['notes']))
    return rows

def prepare(root,backups,manifest,keys,cancel,holds=()):
    root=Path(root).resolve()
    if active_token(root) or backups.pending.exists():raise ValueError('Another recovery transaction is pending')
    if not keys or len(keys)!=len(set(keys)) or any(k not in manifest or k in holds for k in keys):raise ValueError('Invalid or held selection')
    if not game_closed():raise ValueError('Close World of Tanks before installing')
    ensure_backup(backups,cancel)
    token=uuid4().hex;tx=transaction(root,token);tx.mkdir(parents=True)
    (tx/'payload').mkdir();(tx/'old').mkdir();(tx/'new').mkdir()
    try:
        selected={k:manifest[k] for k in keys}
        target=selected.get('desktop',{}).get('version',VERSION)
        if core_tuple(target)<core_tuple(VERSION):raise ValueError('Use verified rollback instead of downgrading')
        target_api=compatible_core(target)
        for key,e in selected.items():
            v=VERSION if key=='desktop' else target
            if not core_tuple(e['min_core'])<=core_tuple(v)<=core_tuple(e['max_core']):raise ValueError('Incompatible core requirement: '+key)
        files={};store=ModuleStore(root);store._check();entries={k:v.copy() for k,v in store.entries.items()};approved=dict(store.online);packages={}
        settings=Settings(root)
        for key,e in selected.items():
            cancelled(cancel)
            path=tx/'payload'/e['asset'];download(e,path,cancel);verify(path,e,cancel)
            if key=='desktop':
                with path.open('rb') as inp:
                    if inp.read(2)!=b'MZ':raise ValueError('Invalid Windows executable')
                files[EXE]=path
            elif key=='database':
                cat=Catalogue(root);cat.load(cancel)
                pack=Pack(path)
                if pack.manifest.get('game_patch')!=e['version'] or pack.reference.get('reference_revision')!=e['reference_revision']:raise ValueError('Database patch or rules revision mismatch')
                if cat.pack:
                    old_patch=cat.pack.manifest.get('game_patch');old_rev=cat.pack.reference.get('reference_revision')
                    if old_patch and patch_tuple(old_patch)>patch_tuple(e['version']):raise ValueError('Database downgrade rejected')
                    if isinstance(old_rev,str) and REV.fullmatch(old_rev) and revision_tuple(old_rev)>revision_tuple(e['reference_revision']):raise ValueError('Reference rules downgrade rejected')
                # Existing import validates every block and protects all old rule payloads.
                work=tx/'catalogue';(work/'database').mkdir(parents=True)
                staged=Catalogue(work);staged.pack=cat.pack;staged.install(path,cancel)
                files[POINTER]=staged.pointer;files['database/'+staged.sha+'.qmpack']=staged.pack.path
            else:
                mid=key[7:];p=Package.parse(path.read_bytes(),target_api)
                if p.id!=mid or p.version!=e['version'] or p.digest!=e['sha256']:raise ValueError('Module metadata mismatch')
                if mid in entries:
                    try:old=store.read(mid,entries[mid])
                    except Exception:old=None
                    if old and version(p.version)<version(old.version):raise ValueError('Module downgrade rejected')
                packages[mid]=p;approved[mid]=p.digest
                entries[mid]=dict(sha256=p.digest,size=len(p.raw),enabled=entries.get(mid,{}).get('enabled',True))
                files['modules/packages/'+p.digest+'.qmodule']=path
        for mid,e in entries.items():
            if mid not in packages:packages[mid]=store.read(mid,e,target_api)
        expected=module_graph(packages,entries,store,settings,approved)
        if any(k.startswith('module:') for k in keys):
            for name,obj in ((INDEX,{'schema':1,'modules':entries}),(TRUST,approved)):
                p=tx/'payload'/Path(name).name;save_json(p,obj);files[name]=p
        old_cat=Catalogue(root);old_cat.load(cancel)
        p=dict(old_core=VERSION,new_core=target,targets=sorted(files),old={},new={},expected_modules=expected,catalogue=selected.get('database',{}).get('sha256',old_cat.sha))
        for n in p['targets']:
            live=inside(root,n)
            p['old'][n]=snapshot(tx,'old',n,live,cancel) if live.exists() else None
            p['new'][n]=snapshot(tx,'new',n,files[n],cancel)
        # Last check immediately before requesting shutdown; helper repeats it.
        ensure_backup(backups,cancel);cancelled(cancel)
        if not game_closed():raise ValueError('Game started; update deferred')
        save_json(tx/'plan.json',p);set_phase(tx,'prepared')
        prepare_runner(root,token,cancel);return token
    except Exception:
        # No active marker exists. Retain staging for diagnostics if cleanup fails.
        shutil.rmtree(tx,ignore_errors=True);raise

def hold_set(root):
    p=inside(updates_dir(root),'holds.json')
    if not p.exists():return set()
    a=read_json(p)
    if not isinstance(a,list) or not all(isinstance(k,str) and k.startswith('module:') and valid_id(k[7:]) for k in a):raise ValueError('Invalid module holds')
    return set(a)
def toggle_hold(root,key):
    if not key.startswith('module:') or not valid_id(key[7:]):raise ValueError('Only modules can be held')
    a=hold_set(root);a.symmetric_difference_update({key});save_json(inside(updates_dir(root),'holds.json'),sorted(a))

def helper_env():
    env=os.environ.copy();env['PYINSTALLER_RESET_ENVIRONMENT']='1';return env

def launch(root,path,*args):
    return subprocess.Popen([str(path),'--root',str(root),*args],cwd=str(root),env=helper_env(),creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))

def can_install(root):
    return os.name=='nt' and getattr(sys,'frozen',False) and Path(sys.executable).resolve()==inside(root,EXE).resolve()

def prepare_runner(root,token,cancel=None):
    """Hash and copy the runner off the GUI thread. Helper re-verifies staged files."""
    tx=transaction(root,token);runner=inside(tx,'runner.exe');target=inside(root,EXE)
    atomic_copy(target,runner,cancel);verify(runner,fingerprint(target,cancel),cancel)
    save_json(inside(tx,'runner.json'),fingerprint(runner,cancel))
    cancelled(cancel)

def start_helper(root,token):
    if not can_install(root):raise ValueError('Run the portable Windows executable named WoTQuartermaster.exe')
    if active_token(root):raise ValueError('An update transaction is already active')
    tx=transaction(root,token);runner=inside(tx,'runner.exe')
    if phase(tx)!='prepared' or not runner.is_file() or not (tx/'runner.json').is_file():raise ValueError('Update is not prepared')
    save_json(inside(updates_dir(root),'active.json'),{'token':token})
    try:launch(root,runner,'--update-helper',token)
    except Exception:
        inside(updates_dir(root),'active.json').unlink(missing_ok=True);raise

def clear_active(root):
    try:inside(updates_dir(root),'active.json').unlink(missing_ok=True)
    except OSError:pass

def result_record(root,token,status,message):
    p=inside(updates_dir(root),'history.json')
    try:a=read_json(p) if p.exists() else []
    except Exception:a=[]
    if not isinstance(a,list):a=[]
    a.append(dict(time=time.time(),token=token,status=status,message=str(message)[:600]))
    save_json(p,a[-100:])

def terminate_child(proc):
    if proc and proc.poll() is None:
        subprocess.run(['taskkill','/PID',str(proc.pid),'/T','/F'],capture_output=True,timeout=15,creationflags=subprocess.CREATE_NO_WINDOW)
        proc.wait(timeout=20)

def helper(root,token,recover=False):
    from PySide6.QtCore import QLockFile
    root=Path(root).resolve();tx=transaction(root,token)
    guard=QLockFile(str(inside(updates_dir(root),'.update.lock')))
    if not guard.tryLock(0):return 2
    instance=QLockFile(str(root/'.instance.lock'));locked=False;proc=None;closed=False;mutated=False
    try:
        if active_token(root)!=token or Path(sys.executable).resolve()!=inside(tx,'runner.exe').resolve():raise ValueError('Update helper identity mismatch')
        verify(inside(tx,'runner.exe'),read_json(inside(tx,'runner.json')))
        p=plan_read(tx);state=phase(tx)
        if state in ('committed','rolled-back','abandoned'):
            clear_active(root);return 0
        if not instance.tryLock(45000):raise ValueError('Application did not release installation lock')
        locked=True;closed=True
        if recover and state in ('applying','health'):
            mutated=True
            raise ValueError('Interrupted update: restoring previous software')
        if state!='prepared':raise ValueError('Unknown update phase')
        verify(inside(root,EXE),read_json(inside(tx,'runner.json')))
        if (root/'.running').exists():raise ValueError('Prior application did not close cleanly')
        if (root/'backups'/'.restore').exists() or not game_closed() or not fresh_backup(root):raise ValueError('Update safety preconditions no longer met')
        if not matches_side(root,p,'old'):raise ValueError('Installation changed after approval')
        verify_side(tx,p,'old');verify_side(tx,p,'new')
        set_phase(tx,'applying');mutated=True;replace_side(root,tx,p,'new')
        set_phase(tx,'health');instance.unlock();locked=False
        proc=launch(root,inside(root,EXE),'--update-health',token)
        deadline=time.monotonic()+150
        while time.monotonic()<deadline:
            ack=inside(tx,'healthy.json')
            if ack.exists() and proc.poll() is None:
                if read_json(ack)=={'token':token,'version':p['new_core']}:
                    set_phase(tx,'committed');clear_active(root)
                    try:
                        save_json(inside(updates_dir(root),'previous.json'),{'token':token})
                        result_record(root,token,'success',p['new_core'])
                    except OSError:pass
                    return 0
            if proc.poll() is not None:break
            time.sleep(.25)
        raise ValueError('Updated application did not confirm health')
    except Exception as e:
        try:
            if mutated:
                terminate_child(proc)
                if not locked:
                    if not instance.tryLock(30000):raise ValueError('Cannot lock installation for rollback')
                    locked=True
                replace_side(root,tx,p,'old');set_phase(tx,'rolled-back')
            else:set_phase(tx,'abandoned')
            clear_active(root)
            try:result_record(root,token,'failed',e)
            except OSError:pass
            if locked:instance.unlock();locked=False
            if closed and inside(root,EXE).is_file():launch(root,inside(root,EXE))
        except Exception as rollback:
            try:result_record(root,token,'recovery-blocked',rollback)
            except Exception:pass
            return 3
        return 1
    finally:
        if locked:instance.unlock()
        guard.unlock()

def startup_gate(root,health_token):
    """Return false when a helper owns startup or recovery must run first."""
    token=active_token(root)
    if token is None:
        if health_token:raise ValueError('No pending update health request')
        return True
    tx=transaction(root,token);state=phase(tx)
    if health_token:
        if token!=health_token or state!='health' or plan_read(tx)['new_core']!=VERSION:raise ValueError('Invalid update health request')
        return True
    if state in ('committed','rolled-back','abandoned'):
        clear_active(root);return True
    from PySide6.QtCore import QLockFile
    guard=QLockFile(str(inside(updates_dir(root),'.update.lock')))
    if not guard.tryLock(0):return False
    guard.unlock()
    if not can_install(root):raise ValueError('Use the retained update runner to recover this installation')
    launch(root,inside(tx,'runner.exe'),'--update-helper',token,'--recover-update')
    return False

def confirm_health(root,token,window):
    tx=transaction(root,token);p=plan_read(tx)
    if phase(tx)!='health' or active_token(root)!=token or VERSION!=p['new_core']:raise ValueError('Unexpected update health state')
    if window.data.player_summary['status'] not in ('Ready','Verified') or window.data.catalogue.error or window.data.catalogue.sha!=p['catalogue']:raise ValueError('Updated database services failed health check')
    if any(window.runtime.status.get(n)!='Loaded' for n in p['expected_modules']):raise ValueError('Updated module failed startup')
    save_json(inside(tx,'healthy.json'),{'token':token,'version':VERSION})

def cleanup_staging(root,cancel=None,log=None):
    """Keep the latest verified rollback and all uncertain or unfinished work.
    Called by the desktop under its installation lock, with no other update task.
    The helper's update lock prevents racing recovery or a committing helper.
    """
    from PySide6.QtCore import QLockFile
    root=Path(root).resolve();updates=updates_dir(root)
    guard=QLockFile(str(inside(updates,'.update.lock')))
    if not guard.tryLock(0):return None
    try:
        if active_token(root) is not None:return None
        previous=inside(updates,'previous.json')
        if not previous.is_file():return (0,0,0)
        token=read_json(previous)['token'];keep=transaction(root,token)
        plan=plan_read(keep)
        if phase(keep)!='committed' or plan['new_core']!=VERSION:return (0,0,0)
        verify_side(keep,plan,'old',cancel)
        staging=inside(updates,'staging')
        removed=0;reclaimed=0;deferred=0
        for entry in sorted(staging.iterdir()):
            cancelled(cancel)
            if entry.name==token or not TOKEN.fullmatch(entry.name):continue
            try:
                if unsafe(entry) or not entry.is_dir():continue
                # Only the current rollback needs to satisfy today's plan
                # schema. A completed older transaction cannot be restored
                # through the current previous pointer and is expendable.
                state=phase(entry)
                if state not in ('committed','rolled-back','abandoned'):
                    deferred+=1
                    if log:log.debug('Updater','STAGING_RETAINED',f'Folder {entry.name[:8]}: unfinished or unknown phase')
                    continue
                size=0
                for folder,dirs,names in os.walk(entry,followlinks=False):
                    for name in dirs+names:
                        cancelled(cancel)
                        p=Path(folder)/name
                        if unsafe(p) or not (p.is_dir() or p.is_file()):raise ValueError('Unsafe staging content')
                        if p.is_file():size+=p.stat().st_size
                def retry_readonly(fn,path,exc):
                    # Windows can leave read-only files in old snapshots.
                    # Never follow links or change permissions outside this tree.
                    p=Path(path)
                    if unsafe(p) or not p.resolve().is_relative_to(entry.resolve()):raise exc[1]
                    import stat
                    if not isinstance(exc[1],PermissionError):raise exc[1]
                    p.chmod(p.stat().st_mode | stat.S_IWRITE)
                    fn(path)
                shutil.rmtree(entry,onerror=retry_readonly)
                removed+=1;reclaimed+=size
            except (OSError,ValueError,KeyError,TypeError) as exc:
                cancelled(cancel);deferred+=1
                if log:log.normal('Updater','STAGING_RETAINED',f'Folder {entry.name[:8]}: {type(exc).__name__}; {getattr(exc,"strerror",None) or str(exc)[:160]}' )
        return removed,reclaimed,deferred
    finally:guard.unlock()

def prepare_rollback(root,backups,cancel):
    root=Path(root).resolve();prior=read_json(inside(updates_dir(root),'previous.json'))['token'];oldtx=transaction(root,prior);p=plan_read(oldtx)
    if core_tuple(p['old_core'])<core_tuple('A-v0.1.4'):raise ValueError('Previous version predates the update health protocol')
    if phase(oldtx)!='committed' or p['new_core']!=VERSION or not matches_side(root,p,'new',cancel):raise ValueError('Current software has changed; previous set cannot be safely rolled back')
    if not game_closed() or active_token(root) or backups.pending.exists():raise ValueError('Rollback requires game closed and no pending transaction')
    ensure_backup(backups,cancel);verify_side(oldtx,p,'old',cancel)
    token=uuid4().hex;tx=transaction(root,token);tx.mkdir(parents=True)
    for s in ('old','new'):(tx/s).mkdir()
    q=dict(old_core=VERSION,new_core=p['old_core'],targets=p['targets'],old={},new={},expected_modules=[],catalogue=None)
    for n in q['targets']:
        for side,origin in (('old','new'),('new','old')):
            e=p[origin][n];q[side][n]=snapshot(tx,side,n,inside(oldtx,origin+'/'+n),cancel) if e is not None else None
    # Re-evaluate prior module graph and catalogue pointer from the retained set.
    store=ModuleStore(root);entries=store.entries;approved=store.online
    if INDEX in q['targets']:entries=read_json(inside(tx,'new/'+INDEX))['modules'] if q['new'][INDEX] else {}
    if TRUST in q['targets']:approved=read_json(inside(tx,'new/'+TRUST)) if q['new'][TRUST] else {}
    packages={}
    for mid,e in entries.items():
        n='modules/packages/'+e['sha256']+'.qmodule'
        source=inside(tx,'new/'+n) if n in q['new'] and q['new'][n] else inside(root,n)
        verify(source,e,cancel);packages[mid]=Package.parse(source.read_bytes(),compatible_core(q['new_core']))
    q['expected_modules']=module_graph(packages,entries,store,Settings(root),approved)
    ptr=inside(tx,'new/'+POINTER) if POINTER in q['new'] and q['new'][POINTER] else inside(root,POINTER)
    if POINTER in q['new'] and q['new'][POINTER] is None:q['catalogue']=None
    elif ptr.exists():q['catalogue']=read_json(ptr)['sha256']
    save_json(tx/'plan.json',q);set_phase(tx,'prepared');prepare_runner(root,token,cancel);return token
