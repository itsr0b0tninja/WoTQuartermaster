"""Production-path regression with a synthetic full-sized catalogue.
No real game/account data; the developer also runs the private-pack parity
benchmark separately. The fixture follows the actual packed source contracts.
"""
import gzip, hashlib, json, sqlite3, tempfile, threading, time, unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from src.core.foundation import Paths,Tasks
from src.core.database import DataServices
from src.core.diagnostics import Diagnostics
from src.core.playstyles import PROFILES
from src.core.qmpack import canonical,digest,key
from src.core.suitability import FORMULA_KEY,rank,reachable
from src.core.suitability_cache import content_key,load_cache,unpack_ranks,unpack_model
from src.core.reference_reconciliation import SCHEMA,task_key,dump
from src.core.reference_maintenance import version_digest
from src.core import reference_apply
from test_database import fixture


def section(db,name,cols,rows,sort):
    rows.sort(key=lambda r:tuple(r[cols.index(c)] for c in sort));sid=db.execute('SELECT coalesce(max(id),0)+1 FROM sections').fetchone()[0];h=hashlib.sha256();pos=cols.index(sort[0])
    for i in range(0,len(rows),512):
        b=rows[i:i+512];raw=canonical(b);h.update(raw);sha=digest(raw)
        db.execute('INSERT INTO blocks(section,ordinal,first_key,last_key,row_count,codec,raw_bytes,raw_sha256,row_sha256,payload) VALUES(?,?,?,?,?,?,?,?,?,?)',(sid,i//512,b[0][pos],b[-1][pos],len(b),'rows',len(raw),sha,sha,gzip.compress(raw)))
    db.execute('INSERT INTO sections VALUES(?,?,?,?,?,?)',(sid,name,json.dumps(cols),json.dumps(sort),len(rows),h.hexdigest()))


def fixture_suitability(path,n=429):
    """429 eligible tanks, 3,793 coherent configurations at full size."""
    fixture(path);headers=[];parts=[];fallback=[];pool=[];config_rows=[];defaults=[];edges=[];native=[];samples={};rid=0
    def value(x):
        pool.append([len(pool)+1,json.dumps(x,sort_keys=True)]);return pool[-1][0]
    def document(cat,identity,data,split=True):
        nonlocal rid
        rid+=1;headers.append([rid,cat,str(identity),1]);native.append([cat,str(identity),rid])
        if split:
            for j,(k,v) in enumerate(data.items()):parts.append([rid,j,json.dumps(k),value(v)])
        else:fallback.append([rid,value(data)])
        return rid
    obs=lambda v:dict(status='observed',value=v)
    document('ammunition',9000,{'descriptor':{'hasStun':obs(True)}})
    width=39 if n>=39 else max(1,n//3)
    for i in range(1,n+1):
        tier=min(11,1+(i-1)//width);arty=tier>1 and (i-1)%width<3
        ident=dict(intCD=i,level=tier,type='SPG' if arty else 'lightTank',nationID=1,isPremium=False,isSecret=False,isCollectible=False,userName='Synthetic '+str(i))
        document('vehicles',i,{'identity':{k:obs(v) for k,v in ident.items()}})
        if i>width:edges.append([i-width,i,'observed_tuple'])
        count=9 if i<=361 and n==429 else 8 if n==429 else 2
        samples[i]=[]
        for j in range(count):
            m=dict(chassis=i*100+1,engine=i*100+2+j,radio=i*100+20,fuelTank=i*100+21,turrets=[[i*100+22,i*100+23]])
            params=dict(circularVisionRadius=250+tier*10+j,invisibilityStillFactor={'current':.2+i%7*.01,'atShot':.06},invisibilityMovingFactor={'current':.15},enginePowerPerTon=12+j,speedLimits=[40+j,15],chassisRotationSpeed=25+j,avgDamagePerMinute=1300+i*2,avgPiercingPower=80+tier*10,avgDamage=90+tier*20,shotDispersionAngle=.4-j*.01,aimingTime=2.5, maxHealth=300+tier*100,hullArmor=[30+tier*5,20,15],turretArmor=[40+tier*5,25,20],pitchLimits=[-8,45],turretRotationSpeed=30,turretYawLimits=[-180,180],explosionRadius=7,stunMinDuration=5,stunMaxDuration=12)
            d=dict(modules=m,parameters=params,gun={'values':{'clip':[3,2],'burst':[1,0],'shotDispersionFactors':{'turretRotation':.15}}},chassis={'values':{'terrainResistance':[1,1.3,2],'shotDispersionFactors':[.15,.15]}},shots=[{'shell_id':9000,'speed':350 if arty else 850,'gravity':12}],crew_bonuses={},status='calculated',legality='native_component_checks_passed_load_unverified')
            cr=document('configurations',str(i)+'-'+str(j),d,split=(j%3!=0));config_rows.append([len(config_rows)+1,i,cr,d['legality']]);samples[i].append(d)
            if j==0:defaults.append([i,value(m),'stock_default_rule_applied_extra_fake_turrets_not_observed'])
    with closing(sqlite3.connect(path)) as db,db:
        for name,cols,rows,sort in [
            ('native_row_headers',['id','category','identity','has_document'],headers,['id']),
            ('native_document_parts',['row_id','ordinal','key_json','value_id'],parts,['row_id','ordinal']),
            ('native_document_fallback',['row_id','value_id'],fallback,['row_id']),
            ('value_pool',['id','value'],pool,['id']),
            ('data_config_records',['id','vehicle_id','native_row','legality'],config_rows,['id']),
            ('data_automatic_defaults',['vehicle_id','stock_json','status'],defaults,['vehicle_id']),
            ('data_research_edges',['vehicle_id','target','status'],edges,['vehicle_id','target'])]:section(db,name,cols,rows,sort)
        native.sort(key=lambda r:key(r[:2]));h=hashlib.sha256()
        for i in range(0,len(native),512):
            b=native[i:i+512];raw=canonical(b);h.update(raw);sha=digest(raw)
            db.execute('INSERT INTO retrieval_blocks VALUES(?,?,?,?,?,?,?,?,?,?)',('native_catalogue',i//512,key(b[0][:2]),key(b[-1][:2]),len(b),'rows',len(raw),sha,sha,gzip.compress(raw)))
        db.execute('INSERT INTO retrieval_sections VALUES(?,?,?,?,?)',('native_catalogue',2,json.dumps(['category','identity','id']),len(native),h.hexdigest()))
    return samples


class SuitabilityHotfix(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup);self.root=Paths(Path(tmp.name)/'portable').prepare().root
        self.log=Diagnostics(self.root/'logs');self.addCleanup(self.log.close);self.data=DataServices(self.root,self.log)
        p=self.root.parent/'synthetic.qmpack';self.samples=fixture_suitability(p,n=12);self.data.catalogue.install(p);self.s=self.data.suitability;self.cancel=threading.Event()
    def activate_overlay(self):
        game=self.root.parent/'game';game.mkdir(exist_ok=True);(game/'version.xml').write_text('<version>test</version>')
        with closing(self.data.reconciler.connect()) as db,db:
            db.executemany('INSERT OR REPLACE INTO meta VALUES(?,?)',dict(schema=str(SCHEMA),catalogue=self.data.catalogue.sha,game=str(game),version_hash=version_digest(game),patch='test').items())
        return game
    def test_persistent_cache_and_account_independence(self):
        a=self.data.player.activate('eu','a'*24,'s');self.data.playstyles.set(('eu','a'*24),'scout','passive_scout')
        result=self.s.snapshot('scout',('eu','a'*24));self.assertEqual(len(self.s.ranks),5)
        reference=result['reference'];account=result['account_key'];files=self.root/'cache/suitability';self.assertTrue((files/'rankings.json').is_file())
        with patch('src.core.suitability.rank',side_effect=AssertionError('unexpected rerank')),patch('src.core.suitability.load_baseline',side_effect=AssertionError('unexpected decode')):
            self.data.playstyles.set(('eu','a'*24),'scout','active_scout');self.data.player.write(a,self.data.player.revision(a),[('finance','credits',5000,'verified')]);self.data.player.add_battles(a,[('b',{'xp':5})])
            q=self.s.probe(('eu','a'*24),force=True);self.assertEqual((q['reference'],q['account_key']),(reference,account))
            self.assertEqual(self.s.snapshot('scout',('eu','a'*24))['vehicles'],result['vehicles'])
            reopened=DataServices(self.root,self.log);reopened.load(self.cancel)
            self.assertEqual(reopened.suitability.snapshot('scout')['vehicles'],result['vehicles']);self.assertEqual(len(reopened.suitability.ranks),5)
        (files/'rankings.json').write_text('{broken');reopened=DataServices(self.root,self.log);reopened.load(self.cancel)
        self.assertEqual(reopened.suitability.snapshot('scout')['vehicles'],result['vehicles']);self.assertIsNotNone(load_cache(self.root,'rankings',FORMULA_KEY,unpack_ranks))
        from src.core.backups import collect
        self.assertFalse(any(x.startswith('cache/suitability/') for x in collect(self.root,'full')))
    def test_overlay_relevant_changes_only(self):
        self.activate_overlay();before=self.s.snapshot('scout');key0=before['reference']
        r=self.data.reconciler
        with closing(r.connect()) as db,db:
            req={'category':'guns','identity':'123'};k=task_key(req);db.execute("INSERT INTO tasks(key,request,status) VALUES(?,?,'observed')",(k,dump(req)));db.execute('INSERT INTO task_needs VALUES(?,?,?)',(k,'synthetic','price'))
        with patch('src.core.suitability.rank',side_effect=AssertionError('price rerank')):
            same=self.s.snapshot('scout');self.assertNotEqual(same['reference'],key0);self.assertEqual(same['vehicles'],before['vehicles'])
            with closing(r.connect()) as db,db:db.execute('UPDATE tasks SET due=123,attempts=5,error=? WHERE key=?',('heartbeat',k))
            self.assertEqual(self.s.probe(force=True)['reference'],same['reference'])
            with closing(r.connect()) as db,db:reference_apply.patch_document(db,self.data.catalogue.pack,'vehicles','1',{'identity':{'userName':{'status':'observed','value':'Renamed'}}},'observed',r.baseline_document,r.historical_value)
            renamed=self.s.snapshot('scout');self.assertEqual(next(x for x in renamed['vehicles'] if x['id']==1)['name'],'Renamed')
        with closing(r.connect()) as db,db:
            req={'category':'vehicle_context','identity':'1'};k=task_key(req);db.execute("INSERT INTO tasks(key,request,status) VALUES(?,?,'observed')",(k,dump(req)));db.execute('INSERT INTO task_needs VALUES(?,?,?)',(k,'synthetic','enginePower'))
            for d in self.samples[1]:
                updated=json.loads(json.dumps(d));updated['parameters']['circularVisionRadius']+=100
                req={'category':'configurations','identity':'1','modules':d['modules']};db.execute("INSERT INTO tasks(key,request,status,result) VALUES(?,?,'observed',?)",(task_key(req),dump(req),dump(updated)))
        with patch('src.core.suitability.rank',wraps=rank) as scoring:
            changed=self.s.snapshot('scout');self.assertNotEqual(changed['vehicles'],renamed['vehicles']);self.assertEqual({x.args[2] for x in scoring.call_args_list},set(PROFILES)-{'artillery_support'})
        with patch('src.core.suitability.rank',side_effect=AssertionError('unchanged rerank')):self.s.snapshot('scout')
    def test_detached_locks_cancel_and_stale_fence(self):
        tasks=Tasks(self.log);self.addCleanup(tasks.close);started=threading.Event();release=threading.Event()
        original=rank
        def slow(*args,**kwargs):
            started.set()
            while not release.wait(.01):
                if args[3].is_set():raise ValueError('Cancelled')
            return original(*args,**kwargs)
        with patch('src.core.suitability.rank',side_effect=slow):
            future=tasks.submit('suitability-test',lambda c:self.s.snapshot('scout',cancel=c))
            self.assertTrue(started.wait(10))
            # The calculation must not monopolise either shared lock.
            self.assertTrue(self.data.catalogue.lock.acquire(timeout=.2));self.data.catalogue.lock.release()
            self.assertTrue(self.data.player.lock.acquire(timeout=.2));self.data.player.lock.release()
            self.assertEqual(tasks.submit('connector-test',lambda c:42).result(2),42)
            self.s.activity=lambda:'Outside garage';self.assertEqual(future.result(3),{'paused':True});self.assertIsNone(self.s.generation)
            self.assertEqual(self.s.probe(),{'paused':True});release.set()
        self.s.activity=lambda:None;self.s.snapshot('scout');self.assertIsNotNone(self.s.generation)
        self.activate_overlay();old=self.s.generation
        # Change the actual source during a detached calculation, so stale
        # results cannot become the current generation.
        original=self.s.source_token;calls=0
        def changing(*a,**kw):
            nonlocal calls
            calls+=1;r=original(*a,**kw)
            return ('changed','changed') if calls>=2 else r
        with patch.object(self.s,'source_token',side_effect=changing):
            with self.assertRaises(ValueError):self.s.snapshot('scout')
        self.assertEqual(self.s.generation,old)
    def test_full_size_production_service(self):
        p=self.root.parent/'full.qmpack';fixture_suitability(p);self.data.catalogue.install(p)
        t=time.monotonic();result=self.s.snapshot('scout');cold=time.monotonic()-t
        self.assertEqual(result['eligible'],429);self.assertEqual(result['configurations'],3793);self.assertEqual(len(self.s.ranks),5)
        for p,(rows,refs) in self.s.ranks.items():
            expected=rank(reachable(self.s.model[0],self.s.model[3]),self.s.model[1],p);self.assertEqual((rows,refs),expected)
        t=time.monotonic();self.s.snapshot('fire_support');warm=time.monotonic()-t
        reopened=DataServices(self.root,self.log);reopened.load(self.cancel);t=time.monotonic()
        with patch('src.core.suitability.rank',side_effect=AssertionError('restart rerank')),patch('src.core.suitability.load_baseline',side_effect=AssertionError('restart decode')):self.assertEqual(reopened.suitability.snapshot('scout')['vehicles'],result['vehicles'])
        print('Synthetic 429/3793 cold/warm/restart seconds:',round(cold,3),round(warm,3),round(time.monotonic()-t,3))
