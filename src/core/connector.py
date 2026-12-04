"""Read-only Alpha Connector installation and bounded local snapshot ingestion."""
from __future__ import annotations
import hashlib, json, math, os, re, sys, time, zipfile, io, tempfile
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path
from uuid import uuid4
from .foundation import game_candidate
from .backups import unsafe
from . import updater
from .battle_inbox import BattleInbox

VERSION='0.1.12'
SUPPORTED_VERSIONS={'0.1.5','0.1.6','0.1.7','0.1.8','0.1.9','0.1.10','0.1.11',VERSION}
MOD='wot_companion_connector.wotmod'
MEMBER='res/scripts/client/gui/mods/mod_wot_companion_connector.pyc'
REGIONS=('eu','na','asia')
MAX=8*1024*1024
HEX24=re.compile(r'[a-f0-9]{24}\Z')
HEX32=re.compile(r'[a-f0-9]{32}\Z')
PATCH=re.compile(r'\d+\.\d+\.\d+\.\d+\Z')

# Record keys stay within the existing account-scoped schema 1.
SECTIONS={
    'account_extra':('finance','account_resources',dict),
    'research':('research','unlocks',dict),
    'configurations':('garage','configurations',list),
    'crew':('crew','roster',dict),
    'depot':('depot','stock',dict),
    'depot_details':('depot','details',dict),
    'blueprints':('research','blueprints',dict),
    'progression':('research','owned_paths',dict),
    'discounts':('finance','discounts',dict),
    'training_costs':('finance','crew_training_costs',dict),
}
SECTION_AGE=90
def checked_errors(value):
    if not isinstance(value,dict) or len(value)>257:raise ValueError('Invalid field errors')
    if any(not isinstance(k,str) or len(k)>240 or not isinstance(v,str) or len(v)>80 for k,v in value.items()):raise ValueError('Invalid field error')
    return value

def safe_error_summary(section,errors):
    # Only field names and exception classes, no row IDs, account names or values.
    counts=Counter()
    for path,err in errors.items():
        field=path.rsplit('.',1)[-1]
        if not re.fullmatch(r'[A-Za-z_][A-Za-z_0-9]{0,63}',field):field='row'
        if not re.fullmatch(r'[A-Za-z_][A-Za-z_0-9]{0,63}',err):err='Unavailable'
        counts[(section,field,err)]+=1
    return counts

def checked_section(name,section,now):
    if not isinstance(section,dict) or set(section)!={'status','data','errors','sampled_at','elapsed_ms'}:raise ValueError('Invalid section envelope')
    status=section['status'];data=section['data'];errors=checked_errors(section['errors'])
    stamp=section['sampled_at']
    if type(stamp) not in (int,float) or not math.isfinite(stamp) or stamp>now+5 or not amount(section['elapsed_ms']):raise ValueError('Invalid section timing')
    if status not in ('ok','partial','unavailable'):raise ValueError('Invalid section status')
    if status=='unavailable':
        if data is not None or not errors:raise ValueError('Invalid unavailable section')
    elif type(data) is not SECTIONS[name][2] or bool(errors)!=(status=='partial'):
        raise ValueError('Invalid section data or quality')
    # Section size/depth is validated before SQLite writes. Legacy projections
    # deliberately retain native field names; module-specific interpretation is later.
    if len(json.dumps(data,ensure_ascii=True,allow_nan=False))>450000:raise ValueError('Oversized section')
    if now-stamp>SECTION_AGE:return 'stale',None,errors
    return status,data,errors

def checked_performance(sample,rows,now):
    # Additional optional observation, independent of the ten required account sections.
    if sample is None:return None
    if not isinstance(sample,dict) or set(sample)!={'status','data','errors'}:raise ValueError('Invalid configured observation')
    status=sample['status'];v=sample['data'];errors=checked_errors(sample['errors'])
    fields={'inventory_id','vehicle_id','setup','parameters','physics','clip','yaw_limits','sampled_at'}
    if status not in ('ok','partial','unavailable') or not isinstance(v,dict) or set(v)!=fields:raise ValueError('Invalid configured payload')
    inv,tank=v['inventory_id'],v['vehicle_id']
    if not positive(inv) or not positive(tank) or not any(r.get('inventory_id')==inv and r.get('tank_id')==tank for r in rows or []):raise ValueError('Configured vehicle not in account inventory')
    stamp=v['sampled_at']
    if type(stamp) not in (int,float) or not math.isfinite(stamp) or not -5<=now-stamp<=90:raise ValueError('Invalid configured sample age')
    setup=v['setup'];required={'modules','optDevices','shells','shells_layout','consumables','battleBoosters','crew_slots'}
    if not isinstance(setup,dict) or set(setup)!=required:raise ValueError('Invalid configured setup')
    if setup['modules'] is not None and not isinstance(setup['modules'],dict):raise ValueError('Invalid configured modules')
    if any(setup[k] is not None and not isinstance(setup[k],list) for k in required-{'modules'}):raise ValueError('Invalid configured slots')
    params=v['parameters']
    if params is not None and not isinstance(params,dict):raise ValueError('Invalid parameters')
    if status=='ok' and (errors or not params or any(x is None for x in setup.values())):raise ValueError('Invalid complete configured sample')
    if status=='partial' and (not errors or not params):raise ValueError('Invalid partial configured sample')
    if status=='unavailable' and params:raise ValueError('Invalid unavailable configured sample')
    if not isinstance(v['physics'],dict) or not isinstance(v['yaw_limits'],dict):raise ValueError('Invalid configured physics')
    if len(json.dumps(v,ensure_ascii=True,allow_nan=False))>65536:raise ValueError('Configured sample too large')
    return inv,status,v


def read_bytes(p,limit=MAX):
    if unsafe(p) or not p.is_file():raise ValueError('Expected regular local file')
    with p.open('rb') as f:b=f.read(limit+1)
    if len(b)>limit:raise ValueError('File too large')
    return b

def obj(raw):
    def pairs(seq):
        d={}
        for k,v in seq:
            if k in d:raise ValueError('Duplicate JSON key')
            d[k]=v
        return d
    def bad(v):raise ValueError('Non-finite JSON')
    return json.loads(raw,object_pairs_hook=pairs,parse_constant=bad)

def game_patch(game):
    p=game_candidate(game)
    if p is None:raise ValueError('Select valid game folder')
    root=ET.fromstring(read_bytes(p/'version.xml',256*1024))
    for el in root.iter():
        if el.tag.lower() in ('version','versionname','clientversion') and el.text:
            m=re.search(r'\d+\.\d+\.\d+\.\d+',el.text)
            if m:return m.group()
    raise ValueError('Game patch not detected')

def bundle():
    p=Path(getattr(sys,'_MEIPASS',Path(__file__).resolve().parents[2]))/'connector'/MOD
    raw=read_bytes(p,1024*1024)
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        if z.namelist()!=[MEMBER] or z.getinfo(MEMBER).file_size>1024*1024 or z.testzip() is not None:raise ValueError('Invalid bundled Connector')
        b=z.read(MEMBER)
        if b[:4]!=b'\x03\xf3\r\n' or VERSION.encode('ascii') not in b:raise ValueError('Incorrect Connector bytecode')
    return raw

def atomic_bytes(path,raw):
    if unsafe(path):raise ValueError('Unsafe destination')
    fd,tmp=tempfile.mkstemp(dir=path.parent,prefix='.qm-')
    try:
        with os.fdopen(fd,'wb') as f:f.write(raw);f.flush();os.fsync(f.fileno())
        os.replace(tmp,path)
    finally:Path(tmp).unlink(missing_ok=True)

def positive(v):return type(v) is int and v>0
def amount(v):return type(v) is int and v>=0
def text(v,n=160):return isinstance(v,str) and 0<len(v)<=n and v.isprintable()

class Connector:
    def __init__(self,root,player,log,reconciler=None):
        self.root=Path(root);self.player=player;self.log=log;self.reconciler=reconciler
        self.folder=self.root/'cache'/'connector';self.meta=self.root/'components'/'connector.json'
        self.scope=None;self.last=None;self.state=None;self.retired=set();self.last_digest=None;self.last_coverage=None;self.last_performance_issue=None
        self.battle_inbox=BattleInbox(self.root,self.player,self.log)
    def metadata(self):
        if not self.meta.exists():return None
        m=obj(read_bytes(self.meta,16384))
        if not isinstance(m,dict) or set(m)!={'game','patch','region','installation','sha256','version'} or m['region'] not in REGIONS or not HEX32.fullmatch(m['installation']) or not PATCH.fullmatch(m['patch']) or not re.fullmatch('[a-f0-9]{64}',m['sha256']):raise ValueError('Invalid Connector installation metadata')
        return m
    def install(self,game,region,cancel):
        if region not in REGIONS:raise ValueError('Choose the actual account region')
        if not updater.game_closed():raise ValueError('Close World of Tanks before installing')
        game=game_candidate(game)
        if game is None:raise ValueError('Select a valid game folder')
        patch=game_patch(game);folder=game/'mods'/patch
        if unsafe(game/'mods') or unsafe(folder) or not folder.is_dir():raise ValueError('Current mods folder unavailable')
        raw=bundle();target=folder/MOD;ini=folder/'connector.ini'
        # Same legacy module name: refuse duplicate copies under another filename.
        for p in folder.glob('*.wotmod'):
            if p==target:continue
            if unsafe(p):raise ValueError('Unsafe mod path')
            try:
                with zipfile.ZipFile(p) as z:
                    if MEMBER in z.namelist():raise ValueError('Another copy of the Connector is installed: '+p.name)
            except zipfile.BadZipFile:continue
        old={}
        for p in (target,ini,self.meta):
            if unsafe(p):raise ValueError('Unsafe installation path')
            old[p]=read_bytes(p,1024*1024) if p.exists() else None
        if unsafe(self.folder):raise ValueError('Unsafe Connector cache')
        self.folder.mkdir(exist_ok=True)
        token=uuid4().hex
        config=('[Connector]\nalpha_path='+str(self.folder)+'\nregion='+region+'\ninstallation='+token+'\n').encode('utf-8')
        m=dict(game=str(game),patch=patch,region=region,installation=token,sha256=hashlib.sha256(raw).hexdigest(),version=VERSION)
        backup=self.root/'backups'/('connector-'+token);backup.mkdir()
        for p,b in old.items():
            if b is not None:atomic_bytes(backup/('previous-installation.json' if p==self.meta else p.name),b)
        if cancel.is_set() or not updater.game_closed():raise ValueError('Installation cancelled or game running')
        changed=[]
        try:
            for p,b in ((ini,config),(target,raw),(self.meta,json.dumps(m,sort_keys=True).encode())):
                atomic_bytes(p,b);changed.append(p)
            if read_bytes(target)!=raw or read_bytes(ini)!=config:raise ValueError('Installation readback failed')
        except Exception:
            for p in reversed(changed):
                if old[p] is None:p.unlink(missing_ok=True)
                else:atomic_bytes(p,old[p])
            raise
        self.log.normal('Connector','INSTALL_COMPLETE','Read-only Connector installed',component_version=VERSION)
        return m
    def disconnect(self):
        with self.player.lock:
            if self.scope==self.player.active:self.player.active=None
        self.scope=None;self.last_coverage=None;self.last_performance_issue=None
    def report(self,state,**kw):
        if state!=self.state:
            self.log.normal('Connector','CONNECTION_STATE',state,component_version=VERSION)
            self.state=state
        return dict(state=state,**kw)
    def poll(self,game,cancel,now=None):
        try:
            return self._poll(game,cancel,time.time() if now is None else now)
        except Exception as exc:
            self.disconnect()
            if self.state!='Invalid or unavailable data':self.log.error('Connector','SNAPSHOT_REJECTED','Connector data rejected; database preserved',exception=exc)
            return self.report('Invalid or unavailable data')
    def _poll(self,game,cancel,now):
        m=self.metadata()
        if m is None:self.disconnect();return self.report('Not installed')
        if not game or game_candidate(game)!=Path(m['game']):self.disconnect();return self.report('Game folder changed — reinstall Connector')
        patch=game_patch(game)
        if patch!=m['patch']:self.disconnect();return self.report('Game patch changed — reinstall Connector')
        path=Path(game)/'mods'/patch/MOD
        if unsafe(Path(game)/'mods') or unsafe(path.parent):raise ValueError('Unsafe mods folder')
        if not path.exists() or m['version'] not in SUPPORTED_VERSIONS or hashlib.sha256(read_bytes(path,1024*1024)).hexdigest()!=m['sha256']:
            self.disconnect();return self.report('Connector missing or different version — reinstall')
        p=self.folder/'connector.json'
        if unsafe(self.folder):raise ValueError('Unsafe cache')
        if not p.exists():self.disconnect();return self.report('Installed — waiting for game')
        raw=read_bytes(p);s=obj(raw);digest=hashlib.sha256(raw).hexdigest()
        if not isinstance(s,dict) or type(s.get('schema')) is not int or s.get('schema')!=1 or s.get('connector_version')!=m['version'] or s.get('installation')!=m['installation'] or s.get('region')!=m['region'] or s.get('game_version')!=patch:
            self.disconnect();return self.report('Waiting for current Connector session')
        heartbeat=s.get('heartbeat_at')
        if type(heartbeat) not in (int,float) or not math.isfinite(heartbeat) or not -5<=now-heartbeat<=25:
            self.disconnect();return self.report('Disconnected — no recent heartbeat')
        if not isinstance(s.get('session'),str) or not HEX32.fullmatch(s['session']) or not positive(s.get('revision')):raise ValueError('Invalid session')
        marker=(s['installation'],s['session'])
        if self.last and self.last[:2]!=marker:
            self.retired.add(self.last[:2])
        if marker in self.retired:raise ValueError('Retired session')
        if self.last and self.last[:2]==marker:
            if s['revision']<self.last[2] or (s['revision']==self.last[2] and digest!=self.last_digest):raise ValueError('Out-of-order or conflicting snapshot')
        if len(self.retired)>4096:raise ValueError('Too many retired sessions; restart Quartermaster')
        if s.get('status')!='garage':
            self.last=(*marker,s['revision']);self.last_digest=digest;self.disconnect()
            return self.report({'starting':'Starting','stopped':'Game closed','outside_garage':'Outside garage','waiting_for_sync':'Waiting for account synchronisation','error':'Game collection failed'}.get(s.get('status'),'Unknown game state'))
        key=s.get('account');data=s.get('data');errors=s.get('field_errors')
        if not isinstance(key,str) or not HEX24.fullmatch(key) or not isinstance(data,dict) or not isinstance(errors,dict):raise ValueError('Missing account identity')
        checked_errors(errors)
        balances={k:data.get(k) for k in ('credits','gold','bonds','free_xp')}
        if any(v is not None and not amount(v) for v in balances.values()):raise ValueError('Invalid balances')
        selected=data.get('selected_tank')
        if selected is not None and (not isinstance(selected,dict) or not positive(selected.get('tank_id')) or ('inventory_id' in selected and not positive(selected['inventory_id']))):raise ValueError('Invalid selected vehicle')
        rows=data.get('garage')
        if rows is not None:
            if not isinstance(rows,list) or len(rows)>5000:raise ValueError('Invalid garage')
            ids=set()
            for v in rows:
                if not isinstance(v,dict) or not positive(v.get('inventory_id')) or not positive(v.get('tank_id')) or v['inventory_id'] in ids:raise ValueError('Invalid garage row')
                ids.add(v['inventory_id'])
                checked_errors(v.get('field_errors',{}))
                for k in ('tier','nation_id','combat_xp'):
                    if v.get(k) is not None and not amount(v[k]):raise ValueError('Invalid vehicle field')
                if v.get('name') is not None and not text(v['name'],512):raise ValueError('Invalid vehicle name')
        premium=data.get('premium');expiry=data.get('premium_expiry')
        if premium is not None and type(premium) is not bool:raise ValueError('Invalid premium flag')
        if expiry is not None and not amount(expiry):raise ValueError('Invalid premium expiry')
        sections=data.get('sections',{})
        if not isinstance(sections,dict) or set(sections)-set(SECTIONS):raise ValueError('Invalid account sections')
        parsed={name:checked_section(name,value,now) for name,value in sections.items()}
        diagnostics=safe_error_summary('basic',errors)
        for row in rows or []:diagnostics.update(safe_error_summary('garage',row.get('field_errors',{})))
        for name,(_,_,err) in parsed.items():diagnostics.update(safe_error_summary(name,err))
        coverage={name:parsed[name][0] if name in parsed else 'pending' for name in SECTIONS}
        optional={}
        depot_status,depot_data,_=parsed.get('depot',('pending',None,{}))
        if isinstance(depot_data,dict) and 'LOOT_BOX_status' in depot_data:
            box_status=depot_data['LOOT_BOX_status'];boxes=depot_data.get('LOOT_BOX')
            if box_status not in ('ok','unavailable','error') or (box_status=='ok' and not isinstance(boxes,dict)) or (box_status!='ok' and boxes is not None) or (box_status=='error' and depot_status!='partial'):raise ValueError('Invalid optional loot-box observation')
            optional['LOOT_BOX']=box_status
            # Preserve required depot record shape, including explicit unknown;
            # an unavailable quantity must never be interpreted as empty stock.

        if isinstance(depot_data,dict) and 'PERSONAL_RESERVE' in depot_data:
            reserve=depot_data.get('PERSONAL_RESERVE');rd=depot_data.get('personal_reserve_details')
            if reserve is not None and (not isinstance(reserve,dict) or not isinstance(rd,dict)):raise ValueError('Invalid personal reserve observation')
            optional['PERSONAL_RESERVE']='ok' if isinstance(reserve,dict) else 'unavailable'

        perf=None;perf_issue=None
        try:perf=checked_performance(data.get('garage_performance'),rows,now)
        except (ValueError,TypeError,KeyError) as exc:perf_issue=str(exc)
        if perf_issue!=self.last_performance_issue:
            if perf_issue:self.log.debug('Connector','GARAGE_SAMPLE_REJECTED',perf_issue)
            self.last_performance_issue=perf_issue
        if cancel.is_set():return self.report('Collection cancelled')
        if self.scope is None or (self.scope.region,self.scope.account,self.scope.session)!=(m['region'],key,s['session']):
            self.scope=self.player.activate(m['region'],key,s['session']);self.last_coverage=None
            try:
                from .playstyles import PlaystyleData
                PlaystyleData(self.root,self.player,self.log).sync((m['region'],key))
            except Exception:self.log.debug('Playstyles','PLAYSTYLE_MIRROR_FAILED','Battle-start preference mirror unavailable')
            self.log.normal('Connector','ACCOUNT_CONNECTED','Account recognised in configured region')
        records=[]
        # Keep last known complete sections separate from new partial observations.
        # An unavailable or partial collection must not erase prior verified data.
        def capture(kind,k,value,status):
            previous=self.player.read(self.scope,kind,k)
            if status=='ok':
                records.append((kind,k,value,'verified'))
                if self.player.read(self.scope,kind,k+'.partial') is not None:
                    records.append((kind,k+'.partial',None,'stale'))
            else:
                if previous is not None:
                    records.append((kind,k,previous['value'],'stale'))
                elif status!='pending':
                    records.append((kind,k,value,'unverified' if status=='partial' else 'missing'))
                if status=='partial':records.append((kind,k+'.partial',value,'unverified'))
                elif self.player.read(self.scope,kind,k+'.partial') is not None:
                    old=self.player.read(self.scope,kind,k+'.partial')
                    records.append((kind,k+'.partial',old['value'],'stale'))
        for k,v in balances.items():
            if v is not None and k not in errors:records.append(('finance',k,v,'verified'))
            else:
                previous=self.player.read(self.scope,'finance',k)
                if previous is not None:records.append(('finance',k,previous['value'],'stale'))
        capture('garage','inventory',rows,'unavailable' if rows is None else ('partial' if any(v.get('field_errors') for v in rows) else 'ok'))
        capture('garage','selected',selected,'unavailable' if 'selected_tank' in errors else ('partial' if any(k in errors for k in ('tank_name','tank_tier','combat_xp')) else 'ok'))
        if 'premium' in data:
            capture('finance','premium',premium,'ok' if premium is not None and 'premium' not in errors else 'unavailable')
        if 'premium_expiry' in data:
            capture('finance','premium_expiry',expiry,'ok' if 'premium_expiry' not in errors and (expiry is not None or premium is False) else 'unavailable')
        if 'LOOT_BOX' in optional:
            # Separate quantity quality from availability of the ordinary depot.
            box_status=optional['LOOT_BOX']
            if box_status=='ok':
                capture('depot','loot_boxes',depot_data['LOOT_BOX'],'ok')
            else:
                previous=self.player.read(self.scope,'depot','loot_boxes')
                old_stock=self.player.read(self.scope,'depot','stock')
                if previous is None and old_stock is not None and old_stock['quality']=='verified' and isinstance(old_stock['value'],dict) and isinstance(old_stock['value'].get('LOOT_BOX'),dict):
                    records.append(('depot','loot_boxes',old_stock['value']['LOOT_BOX'],'stale'))
                else:
                    capture('depot','loot_boxes',None,'unavailable')
        elif 'sections' in data and self.player.read(self.scope,'depot','loot_boxes') is not None:
            capture('depot','loot_boxes',None,'unavailable')
        if 'PERSONAL_RESERVE' in optional:
            capture('depot','personal_reserves',{'stock':reserve,'details':rd} if optional['PERSONAL_RESERVE']=='ok' else None,optional['PERSONAL_RESERVE'])
        elif 'sections' in data and self.player.read(self.scope,'depot','personal_reserves') is not None:
            capture('depot','personal_reserves',None,'unavailable')
        if 'sections' in data:
            for name,(kind,k,_) in SECTIONS.items():
                status,value,_=parsed.get(name,('pending',None,{}))
                capture(kind,k,value,status)
        if perf is not None:
            inv,status,value=perf;k='performance.'+str(inv)
            previous=self.player.read(self.scope,'garage',k+('.partial' if status=='partial' else ''))
            old=previous['value'] if previous and isinstance(previous['value'],dict) else {}
            quality='unverified' if status=='partial' else 'verified'
            # Keep sample age current without rewriting identical statistics every five seconds.
            identical=previous and previous['quality']==quality and {x:y for x,y in old.items() if x!='sampled_at'}=={x:y for x,y in value.items() if x!='sampled_at'} and 0<=value['sampled_at']-old.get('sampled_at',0)<60
            if not identical:
                capture('garage',k,value if status!='unavailable' else None,status)
                if status!='unavailable' and (not old or {x:y for x,y in old.items() if x!='sampled_at'}!={x:y for x,y in value.items() if x!='sampled_at'}):self.log.debug('Connector','GARAGE_PERFORMANCE_SAVED','Configured vehicle sample received; '+status)
        # The coverage record changes only on status/field failure transitions.
        detail=['%s.%s: %s (%d)'%(section,field,err,count) for (section,field,err),count in sorted(diagnostics.items())]
        safe_detail=detail[:64]
        if len(detail)>64:safe_detail.append('Additional field errors omitted: '+str(len(detail)-64))
        health={'sections':coverage,'issues':safe_detail,'optional_inventory':optional}
        if 'sections' in data:
            records.append(('pending','connector_coverage',health,'unverified' if diagnostics or any(v!='ok' for v in coverage.values()) else 'verified'))
        changed=[]
        for kind,k,v,q in records:
            prev=self.player.read(self.scope,kind,k)
            if prev is None or prev['value']!=v or prev['quality']!=q:changed.append((kind,k,v,q))
        if changed:
            with self.player.lock:self.player.write(self.scope,self.player.revision(self.scope),changed)
            self.log.debug('Connector','SNAPSHOT_SAVED',f'{len(changed)} changed account records persisted')
        if health!=self.last_coverage:
            if 'sections' in data:
                self.log.debug('Connector','SYNC_COVERAGE','; '.join(name+'='+status for name,status in coverage.items()))
            for line in safe_detail:self.log.debug('Connector','FIELD_UNAVAILABLE',line)
            for name,status in optional.items():self.log.debug('Connector','OPTIONAL_INVENTORY',name+': '+status)
            self.last_coverage=health
        battle_summary=self.battle_inbox.collect(self.scope,m,data.get('battle_collection'),cancel,now)
        self.last=(*marker,s['revision']);self.last_digest=digest
        if self.reconciler is not None and m['version'] in ('0.1.8','0.1.9','0.1.10','0.1.11',VERSION):
            try:self.reconciler.exchange(self.folder,game,m,s,now,cancel)
            except Exception as exc:self.log.error('Catalogue','REFERENCE_EXCHANGE_DEFERRED','Targeted game request deferred; account collection retained',exception=exc)
        partial=rows is None or bool(diagnostics) or any(v in ('partial','unavailable','stale') for v in coverage.values())
        state='Connected — partial data' if partial else ('Connected — synchronising' if 'sections' in data and 'pending' in coverage.values() else 'Connected — garage')
        return self.report(state,balances=balances,garage_count=None if rows is None else len(rows),selected=selected,account=key,region=m['region'],coverage=coverage,issues=safe_detail,optional_inventory=optional,battle_summary=battle_summary)
