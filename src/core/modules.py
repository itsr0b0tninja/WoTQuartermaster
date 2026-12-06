"""Alpha module API 1: verified local packages and restart-bound activation.

This is a Python extension mechanism, NOT a sandbox. Only approved bytes execute.
The installed index is a local trust record, not a signature or remote manifest.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re
import threading
import types

from .foundation import VERSION, MODULE_CORE_VERSION, atomic_text
from .diagnostics import clean

API = 1
FORMAT = 'wotquartermaster-alpha-module'
MAX_BYTES = 2 * 1024 * 1024
MAX_MODULES = 64
ID = re.compile(r'[a-z][a-z0-9_]{0,39}\Z')
DIGEST = re.compile(r'[0-9a-f]{64}\Z')
PLANNED_PAGES = {'Garage':'garage','Crew':'crew','Depot':'inventory','Research':'research',
    'Playstyles':'playstyles','Performance':'battle_performance','Finance':'finance',
    'Progression':'progression','Configuration':'configuration','Tactics':'tactical',
    'Map atlas':'maps','Battle':'battle_performance'}
CORE_PAGES = frozenset(('Overview','General Settings','Garage','Crew','Depot','Research',
    'Playstyles','Performance','Finance','Progression','Configuration','Tactics',
    'Map atlas','Battle','Data Manager','Modules','Settings','Updates'))


def version(value):
    if not isinstance(value, str) or not re.fullmatch(r'(0|[1-9][0-9]{0,3})\.(0|[1-9][0-9]{0,3})\.(0|[1-9][0-9]{0,3})', value):
        raise ValueError('Invalid version (expected major.minor.patch)')
    return tuple(map(int, value.split('.')))


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Duplicate JSON field')
        result[key] = value
    return result


def read_limited(path, limit=MAX_BYTES):
    path = Path(path)
    if path.is_symlink() or not path.is_file():
        raise ValueError('Expected regular file, not a link')
    with path.open('rb') as stream:
        raw = stream.read(limit + 1)
    if not raw or len(raw) > limit:
        raise ValueError('Invalid file size')
    return raw


def parse_json(raw):
    return json.loads(raw.decode('utf-8'), object_pairs_hook=unique_object)


def valid_id(value):
    return isinstance(value, str) and bool(ID.fullmatch(value))


@dataclass(frozen=True)
class Package:
    id: str
    name: str
    version: str
    min_core: str
    max_core: str
    dependencies: dict
    source: str
    raw: bytes
    digest: str

    @classmethod
    def parse(cls, raw, core=None):
        if not isinstance(raw, bytes) or not 0 < len(raw) <= MAX_BYTES:
            raise ValueError('Invalid module size')
        data = parse_json(raw)
        fields = {'format','api','id','name','version','min_core','max_core','dependencies','source','source_sha256'}
        if not isinstance(data, dict) or set(data) != fields or data['format'] != FORMAT or type(data['api']) is not int or data['api'] != API:
            raise ValueError('Unsupported Alpha package format or API')
        mid, name, source = data['id'], data['name'], data['source']
        if not valid_id(mid) or not isinstance(name,str) or not 1 <= len(name) <= 80 or not name.isprintable():
            raise ValueError('Invalid module identity')
        version(data['version']); lo=version(data['min_core']); hi=version(data['max_core'])
        if not lo <= version(core or MODULE_CORE_VERSION) <= hi and not (VERSION in ('A-v0.1.2','A-v0.1.3','A-v0.1.3.1','A-v0.1.4','A-v0.1.4.1','A-v0.1.5','A-v0.2.0','A-v0.2.1','A-v0.2.1.1','A-v0.2.2','A-v0.2.2.1','A-v0.2.2.2','A-v0.2.3','A-v0.2.3.1','A-v0.2.3.2','A-v0.2.4','A-v0.2.4.1','A-v0.2.4.2','A-v0.2.4.3','A-v0.2.4.4','A-v0.3.0','A-v0.3.1','A-v0.3.2','A-v0.3.2.1','A-v0.3.3','A-v0.4.0','A-v0.4.0.1','A-v0.4.1') and hashlib.sha256(raw).hexdigest()=='d76a468909ff9007b27aae32f1fc837323d4cecdecd0cf0c46efacccc4e538b7'):
            raise ValueError('Incompatible core version')
        deps=data['dependencies']
        if not isinstance(deps,dict) or len(deps)>MAX_MODULES or any(not valid_id(k) for k in deps):
            raise ValueError('Invalid dependencies')
        for v in deps.values(): version(v)
        if not isinstance(source,str) or not source.strip() or hashlib.sha256(source.encode('utf-8')).hexdigest()!=data['source_sha256']:
            raise ValueError('Module source checksum mismatch')
        # Syntax check only; never execute at discovery/installation.
        compile(source, '<qmodule:'+mid+'>', 'exec')
        return cls(mid,name,data['version'],data['min_core'],data['max_core'],deps,source,raw,hashlib.sha256(raw).hexdigest())


def make_package(mid, name, source, *, release='0.1.0', dependencies=None, min_core=MODULE_CORE_VERSION, max_core=MODULE_CORE_VERSION):
    """Developer helper; exact bytes are used for independent SHA-256 verification."""
    return json.dumps(dict(format=FORMAT,api=API,id=mid,name=name,version=release,
        min_core=min_core,max_core=max_core,dependencies=dependencies or {},source=source,
        source_sha256=hashlib.sha256(source.encode('utf-8')).hexdigest()),
        sort_keys=True,ensure_ascii=False,indent=2).encode('utf-8')


EXAMPLE_SOURCE = '''def register(ctx):
    def example_value():
        return 42
    def page():
        from PySide6.QtWidgets import QLabel
        return QLabel("Example module API 1 · Shared service returns 42. No game data.")
    def changed(value):
        ctx.debug("EXAMPLE_EVENT", "Application settings changed")
    def started():
        ctx.debug("EXAMPLE_START", "Example lifecycle started")
    def stopped():
        ctx.debug("EXAMPLE_STOP", "Example lifecycle stopped")
    return dict(services={"example_value":example_value}, pages={"Example module":page},
                events={"settings_changed":changed}, start=started, stop=stopped)
'''
EXAMPLE = make_package('example','Example module',EXAMPLE_SOURCE,min_core='0.1.1',max_core='0.1.1')
OFFICIAL = {hashlib.sha256(EXAMPLE).hexdigest()}


class ModuleStore:
    """Desired installation snapshot. The running snapshot is never hot-reloaded.

    Immutable digest-addressed package files + atomic index replacement ensure a
    restart cannot observe a partly written package/index pair. Orphaned packages
    may be pruned only outside the active snapshot. A-v0.1.4 owns online rollback.
    """
    def __init__(self, root):
        self.root=Path(root).resolve(); self.folder=self.root/'modules'; self.index=self.folder/'installed-alpha.json'
        self.packages=self.folder/'packages'; self.error=None; self.entries={}; self.online={}
        try:
            for p in (self.folder,self.packages):
                if p.is_symlink() or p.resolve().parent!=p.parent: raise ValueError('Unsafe module folder')
                p.mkdir(exist_ok=True)
            trust=self.folder/'official-online.json'
            if trust.exists() or trust.is_symlink():
                approved=parse_json(read_limited(trust,256*1024))
                if not isinstance(approved,dict) or len(approved)>MAX_MODULES or any(not valid_id(k) or not isinstance(v,str) or not DIGEST.fullmatch(v) for k,v in approved.items()):raise ValueError('Invalid online approval index')
                self.online=approved
            if self.index.is_symlink(): raise ValueError('Unsafe module index')
            if self.index.exists():
                obj=parse_json(read_limited(self.index,256*1024))
                if not isinstance(obj,dict) or set(obj)!={'schema','modules'} or type(obj['schema']) is not int or obj['schema']!=1:
                    raise ValueError('Unsupported installed index')
                entries=obj['modules']
                if not isinstance(entries,dict) or len(entries)>MAX_MODULES: raise ValueError('Invalid installed modules')
                for mid,e in entries.items():
                    if not valid_id(mid) or not isinstance(e,dict) or set(e)!={'sha256','size','enabled'} or not isinstance(e['sha256'],str) or not DIGEST.fullmatch(e['sha256']) or type(e['size']) is not int or not 0<e['size']<=MAX_BYTES or type(e['enabled']) is not bool:
                        raise ValueError('Invalid installed module record')
                self.entries=entries
        except (OSError,ValueError,TypeError,UnicodeError,RecursionError) as exc:
            self.error=clean(exc); self.entries={}

    def _check(self):
        if self.error: raise ValueError('Module index unavailable; preserve it for recovery: '+self.error)
        if self.index.is_symlink() or any(p.is_symlink() or p.resolve().parent!=p.parent for p in (self.folder,self.packages)):
            raise ValueError('Unsafe module storage')

    def path(self, digest):
        if not isinstance(digest,str) or not DIGEST.fullmatch(digest): raise ValueError('Invalid package digest')
        return self.packages/(digest+'.qmodule')

    def official(self, package):return package.digest in OFFICIAL or self.online.get(package.id)==package.digest

    def read(self, mid, entry, core=None):
        self._check(); raw=read_limited(self.path(entry['sha256']))
        if len(raw)!=entry['size'] or hashlib.sha256(raw).hexdigest()!=entry['sha256']:
            raise ValueError('Installed package size/checksum mismatch')
        package=Package.parse(raw,core)
        if package.id!=mid: raise ValueError('Installed package identity mismatch')
        if mid=='example' and not self.official(package): raise ValueError('Reserved official module identity')
        return package

    def _save(self, entries):
        self._check()
        if len(entries)>MAX_MODULES: raise ValueError('Module count limit reached')
        atomic_text(self.index,json.dumps({'schema':1,'modules':entries},sort_keys=True,indent=2)+'\n')
        self.entries=entries

    def install(self, raw, *, approved_digest, allow_third_party=False):
        self._check(); p=Package.parse(raw)
        if approved_digest!=p.digest: raise ValueError('Approved checksum does not match package')
        if p.digest not in OFFICIAL and not allow_third_party: raise ValueError('Third-party modules are disabled')
        # A third-party package cannot replace the bundled official identity.
        if p.id=='example' and p.digest not in OFFICIAL: raise ValueError('Reserved official module identity')
        if p.id not in self.entries and len(self.entries)>=MAX_MODULES: raise ValueError('Module count limit reached')
        dest=self.path(p.digest)
        if dest.is_symlink(): raise ValueError('Unsafe package path')
        try: existing=read_limited(dest) if dest.exists() else None
        except (OSError,ValueError):existing=None
        if existing!=raw:
            atomic_text(dest,raw.decode('utf-8'))
        # atomic_text writes UTF-8 without newline translation, including Windows.
        if read_limited(dest)!=raw: raise ValueError('Package write verification failed')
        self._save(self.entries|{p.id:dict(sha256=p.digest,size=len(raw),enabled=self.entries.get(p.id,{}).get('enabled',True))})
        return p

    def enable(self, mid, enabled):
        if type(enabled) is not bool or mid not in self.entries: raise ValueError('Unknown module or invalid state')
        self._save(self.entries|{mid:self.entries[mid]|{'enabled':enabled}})

    def remove(self, mid):
        if mid not in self.entries: raise ValueError('Unknown module')
        self._save({k:v for k,v in self.entries.items() if k!=mid})

    def prune(self, keep=()):
        """Only delete owned, unreferenced digest package files; never user data."""
        self._check(); retained={e['sha256'] for e in self.entries.values()}|set(keep)
        for p in self.packages.glob('*.qmodule'):
            if DIGEST.fullmatch(p.stem) and p.stem not in retained and p.is_file() and not p.is_symlink():
                p.unlink()


class ModuleUnavailable(RuntimeError): pass


class Context:
    """Versioned scoped services; use main-thread events/services and shared tasks."""
    def __init__(self, runtime, package): self.runtime=runtime; self.package=package
    def log(self, level, code, message, **kwargs):
        self.runtime.log.record(level,'Module:'+self.package.id,code,message,component_version=self.package.version,**kwargs)
    def debug(self, code, message): self.log('Debug',code,message)
    def trace(self, code, message): self.log('Trace',code,message)
    def service(self, name, *args, **kwargs): return self.runtime.call(self.package.id,name,*args,**kwargs)
    def optional_view(self,name):
        # A disabled or failed provider cannot disable the Garage host.
        self.runtime.require_main();self.runtime.require_active(self.package.id)
        providers={'battle_performance_summary':'battle_performance','crew_vehicle_view':'crew','inventory_equipment_view':'inventory','inventory_ammunition_view':'inventory','inventory_consumables_view':'inventory','research_vehicle_view':'research'}
        if self.package.id!='garage' or name not in providers:raise ValueError('Unsupported optional view')
        provider=providers[name];pair=self.runtime.services.get(name)
        if not pair or pair[0]!=provider or not self.runtime.active(provider):return None
        try:return self.runtime.invoke(provider,pair[1])
        except ModuleUnavailable:return None
    def data_task(self,key,service,*args,**kwargs):
        """Approved read-only data services run on the shared worker queue."""
        self.runtime.require_main();self.runtime.require_active(self.package.id)
        if service not in ('core_data_battle_performance','core_data_garage_snapshot','core_data_garage_detail','core_data_crew_snapshot','core_data_crew_reference','core_data_inventory_snapshot','core_data_inventory_reference','core_data_inventory_fit','core_data_research_snapshot','core_data_research_path','core_data_research_image','core_data_suitability_probe','core_data_suitability_snapshot','core_data_suitability_assess','core_data_suitability_progression'):raise ValueError('Unsupported worker data service')
        import sqlite3
        def read(cancel):
            if cancel.is_set():return None
            try:
                if self.runtime.data is None:return {'error':'Data unavailable'}
                if service in ('core_data_battle_performance','core_data_research_snapshot','core_data_research_path','core_data_suitability_probe','core_data_suitability_snapshot','core_data_suitability_assess','core_data_suitability_progression'):return self.runtime.data.read_service(service,*args,cancel=cancel,**kwargs)
                return self.runtime.data.read_service(service,*args,**kwargs)
            except (ValueError,OSError,RuntimeError,sqlite3.Error) as exc:
                self.debug('DATA_READ_UNAVAILABLE','Requested shared data unavailable: '+type(exc).__name__)
                return {'error':'Data unavailable'}
        return self.runtime.submit(self.package.id,key,read,priority=45 if service=='core_data_suitability_snapshot' else 35)
    def playstyle_controller(self):
        self.runtime.require_main();self.runtime.require_active(self.package.id)
        if self.package.id!='playstyles':raise ValueError('Unsupported preference controller')
        return self.runtime.playstyle_ui
    def set_playstyle(self,account,primary,specialisation):
        self.runtime.require_main();self.runtime.require_active(self.package.id)
        if self.package.id!='playstyles':raise ValueError('Unsupported preference writer')
        result=self.runtime.data.playstyles.set(account,primary,specialisation)
        self.runtime.events.emit('core_playstyle_changed',None)
        return result
    def select_playstyle_account(self,account):
        self.runtime.require_main();self.runtime.require_active(self.package.id)
        if self.package.id!='playstyles':raise ValueError('Unsupported account selector')
        return self.runtime.data.playstyles.select_account(account)
    def follow_vehicle(self,value=None):
        self.runtime.require_main();self.runtime.require_active(self.package.id)
        settings=self.runtime.settings
        if settings is None:raise ModuleUnavailable('Application settings unavailable')
        if value is not None:
            if type(value) is not bool:raise ValueError('Invalid follow vehicle setting')
            if settings.flag('follow_vehicle')!=value:
                settings.update(follow_vehicle='yes' if value else 'no')
                self.runtime.events.emit('settings_changed',None)
        return settings.flag('follow_vehicle')
    def emit(self, event, value=None):
        self.runtime.require_main(); self.runtime.require_active(self.package.id)
        if not valid_id(event): raise ValueError('Invalid event name')
        self.runtime.events.emit(self.package.id+'_'+event,value)
    def task(self, key, fn, priority=10): return self.runtime.submit(self.package.id,key,fn,priority)
    def guard(self, callback):
        """Wrap Qt callbacks so failures affect the owning module, not the core."""
        if not callable(callback):raise TypeError('Expected callback')
        def guarded(*args,**kwargs):
            try:return self.runtime.invoke(self.package.id,callback,*args,**kwargs)
            except ModuleUnavailable:return None
        return guarded


class Runtime:
    def __init__(self, store, log, tasks, events, *, allow_third_party=False, safe=False):
        self.store,self.log,self.tasks,self.events=store,log,tasks,events
        self.snapshot={k:v.copy() for k,v in store.entries.items()}
        self.allow_third_party,self.safe=allow_third_party,safe
        self.packages={}; self.status={}; self.loaded={}; self.services={}; self.pages={}; self.subscriptions={}; self.order=[]
        self.data=None; self.settings=None; self.jobs={}; self.lock=threading.RLock(); self.main_thread=threading.get_ident(); self.closing=False; self.started=False

    def require_main(self):
        if threading.get_ident()!=self.main_thread: raise RuntimeError('Module services/events/pages require main thread')
    def active(self, mid):
        with self.lock: return self.status.get(mid)=='Loaded' and not self.closing
    def require_active(self, mid):
        if not self.active(mid): raise ModuleUnavailable('Module unavailable: '+mid)
    def note(self, mid, level, event, message, **kwargs):
        p=self.packages.get(mid)
        self.log.record(level,'Module:'+mid,event,message,component_version=p.version if p else None,**kwargs)
    def load(self):
        self.require_main()
        if self.started: raise RuntimeError('Modules already initialised')
        self.started=True
        if self.store.error:
            self.log.error('Modules','INDEX_FAILED',self.store.error); return self
        try:
            if not any((self.store.root/'updates'/n).exists() for n in ('active.json','previous.json')):self.store.prune(e['sha256'] for e in self.snapshot.values())
        except OSError as exc:self.log.error('Modules','PACKAGE_CLEANUP_FAILED','Unreferenced package cleanup failed',exception=exc)
        self.log.debug('Modules','DISCOVERY',f'{len(self.snapshot)} registered packages; safe mode={self.safe}')
        # Validate all enabled packages before any Python execution.
        for mid,e in sorted(self.snapshot.items()):
            try:
                p=self.store.read(mid,e); self.packages[mid]=p
                if not e['enabled']: self.status[mid]='Disabled'
                elif self.safe: self.status[mid]='Safe mode'
                elif not self.store.official(p) and not self.allow_third_party: self.status[mid]='Third-party blocked'
                else: self.status[mid]='Pending'
                self.note(mid,'Debug','PACKAGE_VALIDATED',self.status[mid])
            except Exception as exc:
                self.status[mid]='Invalid package: '+clean(exc); self.note(mid,'Error','PACKAGE_REJECTED',self.status[mid],exception=exc)
        pending={mid for mid,state in self.status.items() if state=='Pending'}
        while pending:
            progress=False
            for mid in sorted(pending):
                p=self.packages[mid]
                bad=next((d for d,v in p.dependencies.items() if d not in self.packages or version(self.packages[d].version)<version(v) or (d not in pending and not self.active(d))),None)
                if bad:
                    self.status[mid]='Dependency unavailable: '+bad; self.note(mid,'Error','DEPENDENCY_FAILED',self.status[mid])
                elif any(d in pending for d in p.dependencies): continue
                else:
                    try: self._register(p)
                    except (Exception,SystemExit) as exc:
                        self.status[mid]='Load failed: '+clean(exc); self.note(mid,'Error','LOAD_FAILED',self.status[mid],exception=exc)
                pending.remove(mid); progress=True
            if not progress:
                for mid in sorted(pending):
                    self.status[mid]='Unresolved or cyclic dependency'; self.note(mid,'Error','DEPENDENCY_CYCLE',self.status[mid])
                break
        return self

    def _register(self, p):
        module=types.ModuleType('qm_alpha_'+p.id); ctx=Context(self,p)
        exec(compile(p.source,'<qmodule:'+p.id+'>','exec'),module.__dict__)
        reg=module.register(ctx)
        if not isinstance(reg,dict) or set(reg)-{'services','pages','events','start','stop'}: raise ValueError('Invalid registration fields')
        services,pages,events=(reg.get(k,{}) for k in ('services','pages','events'))
        for mapping in (services,pages,events):
            if not isinstance(mapping,dict) or len(mapping)>64 or any(not isinstance(k,str) or not callable(v) for k,v in mapping.items()): raise ValueError('Invalid registration mapping')
        if any(not valid_id(k) or k in self.services or k.startswith('core_data_') for k in services): raise ValueError('Invalid or duplicate service')
        occupied={n.casefold() for n in (*CORE_PAGES,*self.pages)}
        for title in pages:
            allowed_slot=PLANNED_PAGES.get(title)==p.id and title not in self.pages
            if not 1<=len(title)<=80 or not title.isprintable() or (title.casefold() in occupied and not allowed_slot): raise ValueError('Invalid or duplicate page')
            occupied.add(title.casefold())
        if len(self.pages)+len(pages)>128 or len(self.services)+len(services)>512: raise ValueError('Module registry capacity exceeded')
        if any(not valid_id(k) for k in events): raise ValueError('Invalid event subscription')
        if any(k in reg and not callable(reg[k]) for k in ('start','stop')): raise ValueError('Invalid lifecycle callback')
        # All registration validated before publishing. If start fails, remove
        # published registrations and cancel jobs; unrelated modules continue.
        self.loaded[p.id]=(module,ctx,reg.get('stop')); self.order.append(p.id); self.status[p.id]='Loaded'
        self.services.update({k:(p.id,v) for k,v in services.items()}); self.pages.update({k:(p.id,v) for k,v in pages.items()})
        self.subscriptions[p.id]=[]
        for event,fn in events.items():
            def callback(value,mid=p.id,fn=fn):
                if self.active(mid):
                    try:self.invoke(mid,fn,value)
                    except ModuleUnavailable: pass
            self.events.subscribe(event,callback); self.subscriptions[p.id].append((event,callback))
        if 'start' in reg:
            try: self.invoke(p.id,reg['start'])
            except ModuleUnavailable as exc:
                self.fault(p.id,exc)
                for k in services:self.services.pop(k,None)
                for k in pages:self.pages.pop(k,None)
                for event,callback in self.subscriptions.pop(p.id,[]):self.events.unsubscribe(event,callback)
                return
        if not self.active(p.id):return
        self.note(p.id,'Normal','MODULE_LOADED',f'{p.id} {p.version} loaded')

    def fault(self, mid, exc):
        with self.lock:
            if self.status.get(mid)!='Loaded':return
            self.status[mid]='Runtime failed: '+clean(exc)
            self.note(mid,'Error','MODULE_FAULT',self.status[mid],exception=exc)
            affected={mid}; changed=True
            while changed:
                changed=False
                for other,p in self.packages.items():
                    if self.status.get(other)=='Loaded' and affected.intersection(p.dependencies):
                        affected.add(other); self.status[other]='Dependency failed'; self.note(other,'Error','DEPENDENCY_FAILED','Required module failed'); changed=True
            keys=[key for key,owner in self.jobs.items() if owner in affected]
        for key in keys:self.tasks.cancel(key)

    def invoke(self, mid, fn, *args, **kwargs):
        self.require_main(); self.require_active(mid)
        try:return fn(*args,**kwargs)
        except ModuleUnavailable:raise
        except (Exception,SystemExit) as exc:
            self.fault(mid,exc); raise ModuleUnavailable('Module failed: '+mid) from exc

    def call(self, requester, name, *args, **kwargs):
        self.require_main(); self.require_active(requester)
        if name.startswith('core_data_'):
            if self.data is None:raise ModuleUnavailable('Core data service unavailable')
            try:return self.data.read_service(name,*args,**kwargs)
            except (ValueError,OSError,RuntimeError) as exc:raise ModuleUnavailable('Core data unavailable or request invalid') from exc
        pair=self.services.get(name)
        if not pair or (pair[0]!=requester and pair[0] not in self.packages[requester].dependencies):
            raise ModuleUnavailable('Undeclared or unavailable service: '+name)
        return self.invoke(pair[0],pair[1],*args,**kwargs)

    def page(self, title):
        mid,fn=self.pages[title]; return self.invoke(mid,fn)

    def submit(self, mid, key, fn, priority=10):
        self.require_main(); self.require_active(mid)
        if not valid_id(key) or not callable(fn) or type(priority) is not int or not 0<=priority<=100: raise ValueError('Invalid module task')
        task_key='module:'+mid+':'+key
        def work(cancel):
            if cancel.is_set() or not self.active(mid):return None
            try:return fn(cancel)
            except (Exception,SystemExit) as exc:
                self.fault(mid,exc); raise RuntimeError("Module task failed") from exc
        with self.lock:
            f=self.tasks.submit(task_key,work,priority); self.jobs[task_key]=mid
        def done(future):
            with self.lock:self.jobs.pop(task_key,None)
        f.add_done_callback(done); return f

    def pending(self): return self.snapshot!=self.store.entries
    def summary(self):
        with self.lock:
            loaded=sum(s=='Loaded' for s in self.status.values()); failed=sum(s.startswith(('Invalid','Load failed','Runtime failed','Dependency','Unresolved')) for s in self.status.values())
        return f'Modules: {loaded} loaded, {failed} unavailable'+(' · Safe mode' if self.safe else '')+(' · Restart required' if self.pending() else '')+(' · Index unavailable' if self.store.error else '')

    def begin_shutdown(self):
        self.require_main()
        with self.lock:self.closing=True; keys=list(self.jobs)
        for key in keys:self.tasks.cancel(key)
        for subscriptions in self.subscriptions.values():
            for event,callback in subscriptions:self.events.unsubscribe(event,callback)
        self.subscriptions.clear()

    def shutdown(self):
        """Call after shared task workers drain. Stop hooks run in reverse order."""
        self.require_main(); self.begin_shutdown(); ok=True
        for mid in reversed(self.order):
            stop=self.loaded[mid][2]
            try:
                if stop:stop()
                self.note(mid,'Debug','MODULE_STOPPED','Module lifecycle stopped')
            except (Exception,SystemExit) as exc:
                ok=False; self.note(mid,'Error','STOP_FAILED','Module shutdown failed',exception=exc)
        self.order.clear(); self.loaded.clear(); self.pages.clear(); self.services.clear()
        return ok
