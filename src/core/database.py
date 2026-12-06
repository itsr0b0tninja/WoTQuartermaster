"""Versioned, account-scoped persistent storage. No legacy or live game imports."""
from __future__ import annotations
import json
import sqlite3
import threading
import time
from contextlib import contextmanager, closing
from pathlib import Path
from uuid import uuid4
from dataclasses import dataclass

SCHEMA = 1
APP_ID = 0x514D504C
GROUPS = frozenset(('preferences','careers','garage','crew','depot','research','finance','pending'))
QUALITIES = frozenset(('verified','estimated','missing','stale','conflict','unverified'))


def identifier(value):
    if not isinstance(value,str) or not value or len(value)>160 or not value.isprintable():
        raise ValueError('Invalid identity')
    return value


def payload(value):
    data=json.dumps(value,ensure_ascii=False,separators=(',',':'),sort_keys=True,allow_nan=False)
    if len(data.encode('utf-8'))>2*1024*1024:raise ValueError('Record too large')
    return data


@dataclass(frozen=True)
class Scope:
    region: str
    account: str
    session: str
    epoch: str


class PlayerDB:
    """Each operation owns a connection. Writes serialize, with explicit session fencing."""
    def __init__(self, root):
        self.path=Path(root)/'database'/'player.sqlite3'
        self.lock=threading.RLock(); self.active=None; self.last_garage_account=None
        self.error=None
        try:self._prepare()
        except (OSError,ValueError,sqlite3.Error) as exc:self.error=str(exc)
    @contextmanager
    def connect(self, write=False, create=False):
        if self.path.is_symlink() or any(Path(str(self.path)+s).is_symlink() for s in ('-wal','-shm','-journal')):raise ValueError('Unsafe database path')
        if not create and self.error:raise ValueError('Player database unavailable')
        mode='rwc' if create else 'rw' if write else 'ro'
        with closing(sqlite3.connect(self.path.resolve().as_uri()+'?mode='+mode,uri=True,timeout=2)) as db:
            db.execute('PRAGMA trusted_schema=OFF');db.execute('PRAGMA foreign_keys=ON')
            if not create and (db.execute('PRAGMA application_id').fetchone()[0]!=APP_ID or db.execute('PRAGMA user_version').fetchone()[0]!=SCHEMA):raise ValueError('Unexpected player database identity or schema')
            if write:db.execute('BEGIN IMMEDIATE')
            with db:yield db
    def _prepare(self):
        exists=self.path.exists() or self.path.is_symlink()
        if exists:
            with self.connect() as db:
                if db.execute('PRAGMA user_version').fetchone()[0]!=SCHEMA:raise ValueError('Unsupported player database schema')
                if db.execute('PRAGMA quick_check').fetchall()!=[('ok',)]:raise ValueError('Player database integrity failure')
                for t in ('accounts','records','battles'):db.execute('SELECT * FROM '+t+' LIMIT 0')
                db.execute('SELECT sequence FROM battles LIMIT 0')
            return
        if any(Path(str(self.path)+s).exists() for s in ('-wal','-shm','-journal')):raise ValueError('Orphaned database recovery files; preserved')
        with self.connect(write=True,create=True) as db:
            db.execute(f'PRAGMA application_id={APP_ID}')
            db.execute(f'PRAGMA user_version={SCHEMA}')
            db.execute('CREATE TABLE accounts(region TEXT,account TEXT,session TEXT NOT NULL,revision INTEGER NOT NULL DEFAULT 0,PRIMARY KEY(region,account)) WITHOUT ROWID')
            db.execute('CREATE TABLE records(region TEXT,account TEXT,kind TEXT,key TEXT,revision INTEGER NOT NULL,quality TEXT NOT NULL,observed REAL NOT NULL,payload TEXT NOT NULL,PRIMARY KEY(region,account,kind,key),FOREIGN KEY(region,account) REFERENCES accounts(region,account)) WITHOUT ROWID')
            db.execute('CREATE TABLE battles(region TEXT,account TEXT,battle TEXT,sequence INTEGER NOT NULL,observed REAL NOT NULL,payload TEXT NOT NULL,PRIMARY KEY(region,account,battle),FOREIGN KEY(region,account) REFERENCES accounts(region,account)) WITHOUT ROWID')
            db.execute('CREATE UNIQUE INDEX battle_sequence ON battles(region,account,sequence DESC)')
    def activate(self, region, account, session):
        scope=Scope(identifier(region),identifier(account),identifier(session),uuid4().hex)
        with self.lock:
            with self.connect(write=True) as db:
                db.execute('INSERT INTO accounts(region,account,session) VALUES(?,?,?) ON CONFLICT(region,account) DO UPDATE SET session=excluded.session',(region,account,session))
            self.active=scope; self.last_garage_account=(scope.region,scope.account)
        return scope
    def _check(self, scope):
        if not isinstance(scope,Scope) or scope!=self.active:raise ValueError('Stale or inactive account session')
        return scope.region,scope.account
    def revision(self,scope):
        with self.lock,self.connect() as db:return db.execute('SELECT revision FROM accounts WHERE region=? AND account=?',self._check(scope)).fetchone()[0]
    def write(self,scope,revision,records):
        # Validate entire batch first; revision is a compare-and-swap fence.
        if type(revision) is not int or revision<0 or len(records)>1000:raise ValueError('Invalid batch')
        rows=[]; seen=set()
        for kind,key,value,quality in records:
            if kind not in GROUPS or quality not in QUALITIES:raise ValueError('Invalid record type or quality')
            k=(kind,identifier(key))
            if k in seen:raise ValueError('Duplicate batch record')
            seen.add(k);rows.append((kind,key,revision+1,quality,time.time(),payload(value)))
        with self.lock,self.connect(write=True) as db:
            ident=self._check(scope)
            if db.execute('UPDATE accounts SET revision=revision+1 WHERE region=? AND account=? AND revision=?',(*ident,revision)).rowcount!=1:raise ValueError('Stale account revision')
            db.executemany('INSERT INTO records VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(region,account,kind,key) DO UPDATE SET revision=excluded.revision,quality=excluded.quality,observed=excluded.observed,payload=excluded.payload',[(*ident,*r) for r in rows])
        return revision+1
    def read(self,scope,kind,key):
        if kind not in GROUPS:raise ValueError('Invalid record type')
        with self.lock,self.connect() as db:
            r=db.execute('SELECT revision,quality,observed,payload FROM records WHERE region=? AND account=? AND kind=? AND key=?',(*self._check(scope),kind,identifier(key))).fetchone()
            return None if r is None else dict(revision=r[0],quality=r[1],observed=r[2],value=json.loads(r[3]))
    def garage_snapshot(self,account=None,inventory_id=None,include_crew=False,include_depot=False,include_research=False):
        """Coherent read-only garage snapshot; live identity always wins.
        Offline: explicit known saved account, last live account in this process,
        or sole saved account. Never arbitrarily select among multiple accounts.
        """
        if account is not None:
            if not isinstance(account,(tuple,list)) or len(account)!=2:raise ValueError('Invalid saved account selection')
            account=tuple(identifier(x) for x in account)
        if inventory_id is not None and (type(inventory_id) is not int or inventory_id<=0):raise ValueError('Invalid inventory identity')
        with self.lock,self.connect() as db:
            db.execute('BEGIN')
            revisions={(r,a):rev for r,a,rev in db.execute('SELECT region,account,revision FROM accounts ORDER BY region,account')}
            live=self.active is not None
            ident=(self.active.region,self.active.account) if live else account if account is not None else self.last_garage_account
            if not live and ident is None and len(revisions)==1:ident=next(iter(revisions))
            if ident not in revisions:ident=None
            out=dict(account=ident,accounts=list(revisions),live=bool(live and ident),revision=revisions.get(ident),records={},performance_revisions={})
            if ident is None:return out
            keys=['inventory','inventory.partial','selected','selected.partial','configurations','configurations.partial']
            if inventory_id is not None:keys.extend(['performance.'+str(inventory_id),'performance.'+str(inventory_id)+'.partial'])
            marks=','.join('?' for _ in keys)
            for key,rev,quality,observed,raw in db.execute('SELECT key,revision,quality,observed,payload FROM records WHERE region=? AND account=? AND kind=? AND key IN ('+marks+')',(*ident,'garage',*keys)):
                out['records'][key]=dict(revision=rev,quality=quality,observed=observed,value=json.loads(raw))
            if include_crew:
                for kind,key in (('crew','roster'),('finance','crew_training_costs')):
                    for k,rev,quality,observed,raw in db.execute('SELECT key,revision,quality,observed,payload FROM records WHERE region=? AND account=? AND kind=? AND key IN (?,?)',(*ident,kind,key,key+'.partial')):
                        out['records'][kind+'/'+k]=dict(revision=rev,quality=quality,observed=observed,value=json.loads(raw))
            if include_depot:
                for key in ('stock','details','loot_boxes','personal_reserves'):
                    for k,rev,quality,observed,raw in db.execute('SELECT key,revision,quality,observed,payload FROM records WHERE region=? AND account=? AND kind=? AND key IN (?,?)',(*ident,'depot',key,key+'.partial')):
                        out['records']['depot/'+k]=dict(revision=rev,quality=quality,observed=observed,value=json.loads(raw))
            if include_research:
                for kind,key in (('research','unlocks'),('research','owned_paths'),('research','blueprints'),('finance','free_xp'),('finance','credits')):
                    for k,rev,quality,observed,raw in db.execute('SELECT key,revision,quality,observed,payload FROM records WHERE region=? AND account=? AND kind=? AND key IN (?,?)',(*ident,kind,key,key+'.partial')):
                        out['records'][kind+'/'+k]=dict(revision=rev,quality=quality,observed=observed,value=json.loads(raw))
            for key,rev in db.execute("SELECT key,revision FROM records WHERE region=? AND account=? AND kind='garage' AND key LIKE 'performance.%'",ident):
                parts=key.split('.')
                if len(parts) in (2,3) and parts[1].isdigit():
                    out['performance_revisions'][parts[1]]=max(rev,out['performance_revisions'].get(parts[1],0))
            return out
    def add_battles(self,scope,records):
        if len(records)>1000:raise ValueError('Batch too large')
        with self.lock,self.connect(write=True) as db:
            ident=self._check(scope); count=0
            seq=db.execute('SELECT COALESCE(MAX(sequence),0) FROM battles WHERE region=? AND account=?',ident).fetchone()[0]
            for battle,value in records:
                b=identifier(battle); data=payload(value)
                old=db.execute('SELECT payload FROM battles WHERE region=? AND account=? AND battle=?',(*ident,b)).fetchone()
                if old:
                    if old[0]!=data:raise ValueError('Conflicting duplicate battle')
                    continue
                seq+=1
                db.execute('INSERT INTO battles VALUES(?,?,?,?,?,?)',(*ident,b,seq,time.time(),data)); count+=1
            if count:db.execute('UPDATE accounts SET revision=revision+1 WHERE region=? AND account=?',ident)
            return count
    def observe_battle(self,scope,battle,observation,intent=None):
        """One row per account/arena; immutable distinct native observations.
        Never add result revisions as extra battles or sum their rewards."""
        b=identifier(battle)
        digest=observation.get('digest')
        if not isinstance(digest,str) or len(digest)!=64:raise ValueError('Invalid battle observation')
        with self.lock,self.connect(write=True) as db:
            ident=self._check(scope)
            old=db.execute('SELECT payload FROM battles WHERE region=? AND account=? AND battle=?',(*ident,b)).fetchone()
            if old:
                value=json.loads(old[0])
                if not isinstance(value,dict) or value.get('battle_schema')!=1:raise ValueError('Existing battle has different record format')
                observations=value['observations']
                if any(x['digest']==digest for x in observations):return 'duplicate'
                if len(observations)>=16:raise ValueError('Battle revision limit; observation preserved in inbox')
                observations.append(observation)
                result='revision'
            else:
                observations=[observation]
                result='new'
            # Prefer a complete observation over a partial one; among equally
            # complete observations use observed time, never arrival order.
            latest=max(range(len(observations)),key=lambda i:(observations[i]['quality']=='complete',observations[i]['observed_at'],i))
            modes={x['mode'] for x in observations}
            confirmed=modes-{'unknown','random_unverified'}
            mode='ai_or_mixed' if 'ai_or_mixed' in confirmed else ('conflict' if len(confirmed)>1 else next(iter(confirmed)) if confirmed else 'random_unverified' if 'random_unverified' in modes else 'unknown')
            from .playstyles import battle_intent
            label=value.get('playstyle') if old else battle_intent(intent)
            value=dict(battle_schema=1,mode=mode,mode_conflict=len(confirmed)>1,latest=latest,observations=observations)
            if label is not None:value['playstyle']=label
            data=payload(value)
            if old:
                db.execute('UPDATE battles SET payload=?,observed=? WHERE region=? AND account=? AND battle=?',(data,time.time(),*ident,b))
            else:
                seq=db.execute('SELECT COALESCE(MAX(sequence),0)+1 FROM battles WHERE region=? AND account=?',ident).fetchone()[0]
                db.execute('INSERT INTO battles VALUES(?,?,?,?,?,?)',(*ident,b,seq,time.time(),data))
            db.execute('UPDATE accounts SET revision=revision+1 WHERE region=? AND account=?',ident)
            return result
    def battle_summary(self,scope):
        with self.lock,self.connect() as db:
            ident=self._check(scope)
            counts={};qualities={}
            for mode,quality,n in db.execute("SELECT COALESCE(json_extract(payload,'$.mode'),'unknown'),COALESCE(json_extract(payload,'$.observations[' || COALESCE(json_extract(payload,'$.latest'),0) || '].quality'),'unknown'),count(*) FROM battles WHERE region=? AND account=? GROUP BY 1,2",ident):
                counts[mode]=counts.get(mode,0)+n
                qualities[quality]=qualities.get(quality,0)+n
            rows=db.execute('SELECT battle,payload FROM battles WHERE region=? AND account=? ORDER BY sequence DESC LIMIT 5',ident).fetchall()
            recent=[]
            for battle,raw in rows:
                value=json.loads(raw)
                if value.get('battle_schema')!=1:continue
                obs=value['observations'][value['latest']]
                personal=obs['data']['personal']
                # Never silently sum multiple personal vehicles or avatar totals.
                own=next(iter(personal.values())) if len(personal)==1 else {}
                recent.append(dict(battle=battle,mode=value['mode'],quality=obs['quality'],credits=own.get('credits'),xp=own.get('xp'),revisions=len(value['observations']),fields=sorted(own)))
            return dict(total=sum(counts.values()),modes=counts,qualities=qualities,recent=recent)
    def battles(self,scope,limit=100):
        if type(limit) is not int or not 1<=limit<=1000:raise ValueError('Invalid limit')
        with self.lock,self.connect() as db:
            return [(k,json.loads(v)) for k,v in db.execute('SELECT battle,payload FROM battles WHERE region=? AND account=? ORDER BY sequence DESC LIMIT ?',(*self._check(scope),limit))]
    def status(self,verify=False):
        if self.error:return dict(status='Unavailable — database preserved',accounts=None,battles=None,schema=None)
        try:
            with self.connect() as db:
                if verify and (db.execute('PRAGMA integrity_check').fetchall()!=[('ok',)] or db.execute('PRAGMA foreign_key_check').fetchone()):raise ValueError('Database integrity failure')
                return dict(status='Verified' if verify else 'Ready',accounts=db.execute('SELECT count(*) FROM accounts').fetchone()[0],battles=db.execute('SELECT count(*) FROM battles').fetchone()[0],schema=SCHEMA)
        except (OSError,ValueError,sqlite3.Error):return dict(status='Unavailable — database preserved',accounts=None,battles=None,schema=None)


class DataServices:
    """Read-only shared module interface. Core owns identity and all persistent writes."""
    def __init__(self,root,log):
        from .qmpack import Catalogue
        from .reference_maintenance import ReferenceMaintenance
        from .reference_reconciliation import Reconciler
        self.log=log;self.player=PlayerDB(root);self.catalogue=Catalogue(root);self.reference=ReferenceMaintenance(self.catalogue,log);self.reconciler=Reconciler(self.catalogue,log)
        from .garage import GarageData
        self.garage=GarageData(root,self.player,self.catalogue,self.reconciler)
        from .crew import CrewData
        self.crew=CrewData(self.player,self.catalogue,self.reconciler,self.garage)
        from .inventory import InventoryData
        self.inventory=InventoryData(self.player,self.catalogue,self.reconciler,self.garage)
        from .research import ResearchData
        self.research=ResearchData(root,self.player,self.catalogue,self.reconciler,self.garage)
        from .playstyles import PlaystyleData
        from .suitability import SuitabilityData
        self.playstyles=PlaystyleData(root,self.player,self.log)
        from .battle_performance import BattlePerformance
        self.battle_performance=BattlePerformance(self.player,self.playstyles)
        self.suitability=SuitabilityData(self.catalogue,self.reconciler,self.garage)
        self.player_summary=self.player.status()
        if self.player.error:log.error('Database','PLAYER_DB_FAILED','Player database unavailable; original preserved')
        else:log.normal('Database','PLAYER_DB_READY','Player database schema 1 available')
    def load(self,cancel):
        try:
            info=self.catalogue.load(cancel)
            self.log.normal('Catalogue','CATALOGUE_READY' if info else 'CATALOGUE_MISSING','Local reference pack available' if info else 'No reference pack installed')
            return info
        except Exception:
            self.log.error('Catalogue','CATALOGUE_LOAD_FAILED','Catalogue unavailable; original preserved');raise ValueError('Catalogue load failed') from None
    def install(self,path,cancel):
        self.log.debug('Catalogue','IMPORT_START','Validating local reference pack')
        try:
            info=self.catalogue.install(path,cancel);self.reference.last={'status':'Not checked'}
            self.log.normal('Catalogue','IMPORT_COMPLETE','Validated reference pack activated');return info
        except Exception:
            self.log.error('Catalogue','IMPORT_REJECTED','Reference pack rejected; prior generation retained');raise ValueError('Reference pack rejected') from None
    def verify(self,cancel):
        pack=self.catalogue.pack
        if pack is None:raise ValueError('No catalogue installed')
        from .qmpack import file_hash
        try:
            if file_hash(pack.path,cancel)!=self.catalogue.sha:raise ValueError('Installed pack digest mismatch')
            info=pack.validate(cancel)
        except Exception:
            if not cancel.is_set():
                self.catalogue.pack=None;self.catalogue.error='Validation failed';self.log.error('Catalogue','VALIDATION_FAILED','Catalogue unavailable; original preserved')
            raise ValueError('Catalogue validation failed') from None
        self.log.normal('Catalogue','VALIDATION_COMPLETE','All reference blocks validated');return info
    def check_player(self,cancel):
        self.player_summary=self.player.status(verify=True)
        self.log.record('Normal' if self.player_summary['status']=='Verified' else 'Error','Database','PLAYER_DB_CHECK',self.player_summary['status'])
        return self.player_summary
    def check_reference(self,game,cancel,current=lambda:True,retry=False):
        result=self.reference.check(game,cancel,current=current)
        if 'game_patch' in result:
            try:
                result['reconciliation']=self.reconciler.prepare(game,cancel,current,retry=retry)
            except Exception as exc:
                self.log.error('Catalogue','RECONCILIATION_FAILED','Reconciliation deferred; saved definitions preserved',exception=exc)
                self.reconciler.last={'status':'Database update failed — see Debug log','catalogue':self.catalogue.sha,'errors':[str(exc)[:300]]}
                result['reconciliation']=dict(self.reconciler.last)
        return result
    def read_service(self,name,*args,**kw):
        # No arbitrary SQL or caller-selected account. Absent data stays absent.
        if name=='core_data_battle_performance':return self.battle_performance.snapshot(*args,**kw)
        if name=='core_data_playstyle_definitions':
            from .playstyles import definitions
            return definitions()
        if name=='core_data_playstyle_snapshot':return self.playstyles.snapshot(*args,**kw)
        if name=='core_data_suitability_probe':return self.suitability.probe(*args,**kw)
        if name=='core_data_suitability_snapshot':return self.suitability.snapshot(*args,**kw)
        if name=='core_data_suitability_assess':return self.suitability.assess(*args,**kw)
        if name=='core_data_suitability_progression':return self.suitability.progression(*args,**kw)
        if name=='core_data_research_snapshot':return self.research.snapshot(*args,**kw)
        if name=='core_data_research_path':return self.research.path(*args,**kw)
        if name=='core_data_research_image':return self.research.image(*args,**kw)
        if name=='core_data_inventory_snapshot':return self.inventory.snapshot(*args,**kw)
        if name=='core_data_inventory_reference':return self.inventory.reference(*args,**kw)
        if name=='core_data_inventory_fit':return self.inventory.fit(*args,**kw)
        if name=='core_data_crew_snapshot':return self.crew.snapshot(*args,**kw)
        if name=='core_data_crew_reference':return self.crew.reference(*args,**kw)
        if name=='core_data_garage_snapshot':return self.garage.snapshot(*args,**kw)
        if name=='core_data_garage_detail':return self.garage.detail(*args,**kw)
        if name=='core_data_status':return {'player':dict(self.player_summary),'catalogue':self.catalogue.status(),'reference_maintenance':dict(self.reference.last),'reconciliation':self.reconciler.status()}
        if name=='core_data_current':return self.reconciler.read(*args,**kw)
        if name=='core_data_lookup':
            pack=self.catalogue.pack
            return self.reconciler.lookup(*args,**kw)
        if name=='core_data_source':
            pack=self.catalogue.pack
            return self.reconciler.source(*args,**kw)
        if name=='core_data_rule':
            pack=self.catalogue.pack
            return None if pack is None else pack.rule(*args,**kw)
        if name=='core_data_player':
            scope=self.player.active
            return None if scope is None else self.player.read(scope,*args,**kw)
        raise ValueError('Unknown core data service')
