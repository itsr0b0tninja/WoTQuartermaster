"""Use saved source changes with the existing catalogue's column contracts."""
import gzip,json,sqlite3,time,unittest
from contextlib import closing
import test_reference_maintenance as fixtures
from src.core.reference_reconciliation import Reconciler
from src.core.reference_fields import native_entity_candidate
from src.core.qmpack import canonical,digest,file_hash,key
from src.core import reference_apply as active_data
class Log(fixtures.Log):
    def __init__(self):self.events=[]
    def normal(self,*a,**k):self.events.append(a)
    def debug(self,*a,**k):self.events.append(a)
    def error(self,*a,**k):self.events.append(a)
class ReconciliationTests(unittest.TestCase):
    put=fixtures.ReferenceTests.put
    check=fixtures.ReferenceTests.check
    def setUp(self):
        fixtures.ReferenceTests.setUp(self)
        p=self.root/'base.qmpack'
        self.stock=dict(chassis=130,engine=133,radio=135,fuelTank=136,turrets=[[131,132]])
        self.old_xml=b'<root><speed>40</speed><price>1000</price></root>'
        self.new_xml=b'<root><speed>45</speed><price>1000</price></root>'
        # Exact field/observation relationships from the Collector schema.
        # Values and game identities are entirely synthetic.
        values=[[1,'"40"'],[2,'40'],[3,json.dumps({'speed':40})],[4,json.dumps(self.stock)],[5,'129'],
                [6,json.dumps({'intCD':{'value':129,'status':'observed'}})],[7,'{"credits":1000}'],[8,'{"credits":500}'],[9,'"1000"']]
        sections=[
          ('file_records',['id','category','nation','name','source_id','path','owner'],['id'],[[10,'vehicles','usa','TestTank',1,'/root',None]]),
          ('identity_links',['native_row','category','identity','file_record'],['native_row'],[[20,'vehicles','129',10],[21,'vehicle_context','129',10]]),
          ('native_row_headers',['id','category','identity'],['id'],[[20,'vehicles','129'],[21,'vehicle_context','129']]),
          ('data_file_fields',['id','record_id','field','value_json','unit','source_id','path','status'],['id'],[[30,10,'speed',1,None,1,'/root/speed[0]','file_value'],[31,10,'price',9,None,1,'/root/price[1]','file_value'],[32,10,'base_price',7,'currency',1,'/root/price[1]','file_price']]),
          ('value_pool',['id','value'],['id'],values),
          ('native_document_parts',['row_id','ordinal','key_json','value_id'],['row_id','ordinal'],[[20,0,'"identity"',6],[20,1,'"base_buy"',7],[20,2,'"base_sell"',8],[21,0,'"stock_modules"',4],[21,1,'"stock_parameters"',3],[21,2,'"vehicle_id"',5]]),
          ('symbols',['id','value'],['id'],[[1,'stock_parameters'],[2,'129'],[3,'usa:TestTank'],[4,'stock.parameter_provider.speed'],[5,'speed'],[6,'observed'],[7,'vehicles'],[8,'catalogue'],[9,'item.buyPrices.itemPrice.defPrice'],[10,'base_price']]),
          ('native_fact_values',['id','category','identity','context','accessor','field','status','value_id'],['id'],[[40,1,2,3,4,5,6,2],[41,7,2,8,9,10,6,7]]),
          ('native_field_observations',['id','native_row','category','context','accessor','fact_id'],['id'],[[1,21,1,3,4,40],[2,20,7,8,9,41]]),
        ]
        with closing(sqlite3.connect(p)) as db,db:
            src=[[1,'scripts.pkg/'+fixtures.A,digest(self.old_xml),'plain_xml'],[2,'maps.pkg/'+fixtures.B,digest(fixtures.MAP),'plain_xml']]
            raw=canonical(src);h=digest(raw)
            db.execute("UPDATE sections SET sha256=? WHERE id=2",(h,))
            db.execute("UPDATE blocks SET raw_bytes=?,raw_sha256=?,row_sha256=?,payload=? WHERE section=2",(len(raw),h,h,gzip.compress(raw)))
            for i,(name,cols,sort,rows) in enumerate(sections,3):
                raw=canonical(rows);h=digest(raw)
                db.execute('INSERT INTO sections VALUES(?,?,?,?,?,?)',(i,name,json.dumps(cols),json.dumps(sort),len(rows),h))
                db.execute('INSERT INTO blocks VALUES(?,?,?,?,?,?,?,?,?,?,?)',(i,i,0,rows[0][0],rows[-1][0],len(rows),'rows',len(raw),h,h,gzip.compress(raw)))
            for name,cols,width,rows in [
                ('native_catalogue',['category','identity','id'],2,[['vehicle_context','129',21],['vehicles','129',20]]),
                ('native_semantic',['category','identity','field','context','id'],4,[['stock_parameters','129','speed','usa:TestTank',40],['vehicles','129','base_price','catalogue',41]])]:
                raw=canonical(rows);h=digest(raw)
                db.execute('INSERT INTO retrieval_sections VALUES(?,?,?,?,?)',(name,width,json.dumps(cols),len(rows),h))
                db.execute('INSERT INTO retrieval_blocks VALUES(?,?,?,?,?,?,?,?,?,?)',(name,0,key(rows[0][:width]),key(rows[-1][:width]),len(rows),'rows',len(raw),h,h,gzip.compress(raw)))
        self.cat.install(p);self.original_path=self.cat.pack.path;self.original=self.cat.sha
        self.put('scripts.pkg',{fixtures.A:self.new_xml})
        self.assertEqual(self.check()['pending'],1)
        self.assertEqual(self.check()['hashed'],0)
        self.log=Log();self.r=Reconciler(self.cat,self.log)
        self.folder=self.root/'cache'/'connector';self.folder.mkdir(parents=True,exist_ok=True)
        self.meta=dict(version='0.1.8',installation='a'*32,region='eu',patch='2.4.2.1')
        self.snap=dict(session='b'*32,account='c'*24,revision=1)
    def prepare(self):
        return self.r.prepare(str(self.game),self.cancel,closed=lambda:True)
    def exchange(self,now=None):
        self.r.exchange(self.folder,str(self.game),self.meta,self.snap,time.time() if now is None else now,self.cancel)
        p=self.folder/'reference-request.json'
        return json.loads(p.read_text()) if p.exists() else None
    def response(self,req,results):
        (self.folder/'reference-response.json').write_text(json.dumps(dict(request=req,results=results)))
    def test_saved_definitions(self):
        s=self.prepare();self.assertEqual(s['files'],1);self.assertEqual(s['waiting'],1)
        result=self.r.read('file','scripts.pkg/'+fixtures.A)
        self.assertEqual(result['quality'],'file_observed')
        self.assertEqual(result['records'][0]['fields']['/root/speed[0]']['value'],'45')
        self.assertEqual(file_hash(self.original_path),self.original)
        self.assertEqual(self.cat.pack.rule('rule')['value'],{'example':True})
        self.assertEqual(self.check()['hashed'],0)
        self.assertEqual(self.prepare()['waiting'],1)
        row=self.r.source('data_file_fields',30,1)[0]
        self.assertEqual(json.loads(self.r.source('value_pool',row['value_json'],1)[0]['value']),'45')
    def test_response_never_expands_configurations_or_fitting(self):
        self.prepare();req=self.exchange();self.assertEqual(len(req['tasks']),1)
        task=req['tasks'][0];self.assertEqual(task['task'],{'category':'vehicle_context','identity':'129'})
        row=self.native_row()
        row.update(configurations=[self.stock]*100,research_edges=[{'target':258,'xp':1234}],fitting_items=[['equipment',251]]*500,configuration_error='Unavailable',fitting_error='Unavailable')
        reply=dict(key=task['key'],status='partial',data=row,error=None)
        self.response(req,[dict(reply,data=dict(row,vehicle_id=999))])
        with self.assertRaises(ValueError):self.exchange()
        self.response(req,[reply]);self.assertIsNone(self.exchange())
        self.assertEqual(self.r.read('research','129')['records'][0]['data'][0]['xp'],1234)
        self.assertEqual(self.prepare()['waiting'],0)
        self.assertEqual(self.prepare()['requests'],1)
        self.assertEqual(self.prepare()['status'],'Database up to date')
        self.assertEqual(self.r.read('vehicles','129')['records'][0]['data']['identity']['intCD']['value'],129)
    def test_same_values_changed_file_no_requests(self):
        self.put('scripts.pkg',{fixtures.A:b'<root> <speed>40</speed> <price>1000</price> </root>'})
        self.assertEqual(self.check()['pending'],1)
        s=self.prepare();self.assertEqual(s['waiting'],0);self.assertEqual(s['changed_fields'],0)
    def test_old_run_queue_discarded(self):
        self.prepare()
        with closing(self.r.connect()) as db,db:
            db.execute("UPDATE meta SET value='1' WHERE key='schema'")
            for i in range(100):
                db.execute("INSERT INTO tasks(key,request,status) VALUES(?,?,'pending')",(str(i),'{}'))
        s=self.prepare();self.assertEqual(s['waiting'],1);self.assertEqual(s['requests'],1)
    def test_field_delta(self):
        self.prepare()
        r=self.r.read('field_changes','scripts.pkg/'+fixtures.A)['records']
        self.assertEqual([(v['old'],v['new']) for v in r],[('40','45')])
    def native_row(self,speed=45):
        return dict(vehicle_id=129,catalogue={'identity':{'intCD':{'value':129,'status':'observed'}}},context={'vehicle_id':129,'stock_modules':self.stock,'stock_parameters':{'speed':speed}},research_edges=[])
    def test_existing_native_fact_and_document_changed(self):
        self.prepare();req=self.exchange()
        self.response(req,[dict(key=req['tasks'][0]['key'],status='partial',data=self.native_row(),error=None)])
        self.assertIsNone(self.exchange())
        self.assertEqual(self.r.status()['status'],'Database up to date')
        self.assertEqual(self.r.read('vehicle_context','129')['records'][0]['data']['stock_parameters']['speed'],45)
        fact=self.r.source('native_fact_values',40,1)[0]
        self.assertEqual(json.loads(self.r.source('value_pool',fact['value_id'],1)[0]['value']),45)
        self.assertEqual(self.r.lookup('native_semantic',['stock_parameters','129'])[0]['id'],40)
        self.assertEqual(self.r.source('native_fact_values',41,1)[0]['value_id'],7)
        with closing(self.r.connect()) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM tasks WHERE result IS NOT NULL').fetchone()[0],0)
            self.assertEqual(db.execute("SELECT count(*) FROM entities WHERE fields!='{}'").fetchone()[0],0)
    def test_required_error_logged_and_previous_value_preserved(self):
        self.prepare();req=self.exchange();row=self.native_row()
        row['context']['stock_parameters']=None
        row['context']['field_errors']={'stock.parameter_provider':{'exception':'Unavailable','message':'No usable calculated parameters'}}
        self.response(req,[dict(key=req['tasks'][0]['key'],status='partial',data=row,error=None)])
        self.assertIsNone(self.exchange())
        self.assertEqual(self.r.status()['review'],1)
        self.assertEqual(self.r.status()['waiting'],0)
        self.assertEqual(self.r.source('native_fact_values',40,1)[0]['value_id'],2)
        errors=[e[2] for e in self.log.events if e[1]=='REFERENCE_REQUEST_INCOMPLETE']
        self.assertEqual(len(errors),1)
        self.assertIn('vehicle_context/129',errors[0]);self.assertIn('No usable calculated parameters',errors[0])
        self.assertIn('stock.parameter_provider',errors[0])
    def test_price_update_applied_before_garage(self):
        self.put('scripts.pkg',{fixtures.A:b'<root><speed>40</speed><price>1200</price></root>'})
        self.check();self.prepare()
        self.assertEqual(self.r.read('vehicles','129')['records'][0]['data']['base_buy'],{'credits':1200})
        fact=self.r.source('native_fact_values',41,1)[0]
        self.assertEqual(json.loads(self.r.source('value_pool',fact['value_id'],1)[0]['value']),{'credits':1200})
        req=self.exchange()
        self.assertEqual([v['task'] for v in req['tasks']],[{'category':'vehicles','identity':'129'}])
        self.response(req,[dict(key=req['tasks'][0]['key'],status='observed',data={'identity':{'intCD':{'value':129,'status':'observed'}},'base_buy':{'credits':1200},'base_sell':{'credits':600}},error=None)])
        self.assertIsNone(self.exchange())
        self.assertEqual(self.r.read('vehicles','129')['records'][0]['data']['base_sell'],{'credits':600})
        self.assertEqual(self.r.status()['status'],'Database up to date')
    def test_reuses_same_build_replies_and_reclaims_space(self):
        self.prepare()
        with closing(self.r.connect()) as db,db:
            db.execute("UPDATE meta SET value='3' WHERE key='schema'")
            db.execute("UPDATE tasks SET status='partial',result=?",(json.dumps(self.native_row()),))
            db.execute("UPDATE entities SET fields=?",(json.dumps('x'*(12*1024*1024)),))
        before=self.r.path.stat().st_size
        self.assertGreater(before,10*1024*1024)
        self.assertEqual(self.prepare()['waiting'],0)
        self.assertEqual(self.r.status()['status'],'Database up to date')
        self.assertLess(self.r.path.stat().st_size,1024*1024)
        self.assertEqual(self.r.read('vehicle_context','129')['records'][0]['data']['stock_parameters']['speed'],45)
    def test_value_pool_content_deduplicated(self):
        self.prepare()
        with closing(self.r.connect()) as db,db:
            k=active_data.pooled(db,self.cat.pack,{'same':'a'*100000})
            self.assertEqual(k,active_data.pooled(db,self.cat.pack,{'same':'a'*100000}))
            self.assertEqual(json.loads(active_data.pool_text(db,k)),{'same':'a'*100000})
    def test_reader_identity_and_properties(self):
        base='scripts.pkg/scripts/'
        self.assertFalse(native_entity_candidate(base+'item_defs/tankmen/usa.xml','crew_perks','captain','/root/ranks[0]/captain[0]',1,'definition_entry'))
        self.assertFalse(native_entity_candidate(base+'arena_defs/new_map.xml','maps','geometry','/root/geometry[0]',None,'definition_entry'))
        self.assertTrue(native_entity_candidate(base+'arena_defs/new_map.xml','maps','new_map','/root',None,'document'))
        self.assertFalse(native_entity_candidate(base+'item_defs/vehicles/usa/components/shells.xml','ammunition','icons','/root/icons[0]',None,'component_entry'))
        self.assertTrue(native_entity_candidate(base+'item_defs/vehicles/usa/components/shells.xml','ammunition','Shell','/root/Shell[0]',10,'component_entry'))
        observed=lambda v:dict(value=v,status='observed')
        self.assertTrue(self.r.reader_field_seen({'descriptor':{'turretYawLimits':observed(None)}},'guns','turretYawLimits'))
        self.assertIsNone(active_data.native_accessor({'descriptor':{'turretYawLimits':observed(None)}},'item.descriptor.turretYawLimits','guns','12'))
        self.assertIsNone(active_data.merge({'descriptor':{'turretYawLimits':observed([-1,1])}},{'descriptor':{'turretYawLimits':observed(None)}})['descriptor']['turretYawLimits']['value'])
        self.assertFalse(self.r.reader_field_seen({'descriptor':{'turretYawLimits':dict(value=None,status='unavailable')}},'guns','turretYawLimits'))
        self.assertTrue(self.r.reader_field_seen({'descriptor':{'armorDamage':observed([40,40])}},'ammunition','damage/armor'))
        self.assertTrue(self.r.reader_field_seen({'descriptor':{'materials':observed({'1':{'armor':25}})}},'turrets','armor'))
    def test_schema_four_plan_repair_preserves_values(self):
        self.prepare();req=self.exchange()
        self.response(req,[dict(key=req['tasks'][0]['key'],status='observed',data=self.native_row(),error=None)])
        self.exchange()
        with closing(self.r.connect()) as db,db:
            db.execute("UPDATE meta SET value='4' WHERE key='schema'")
            member='scripts.pkg/scripts/item_defs/tankmen/usa.xml'
            self.r.add(db,member,dict(category='resolve',target='crew_perks',identity='captain',nation=None),'new entity')
        self.assertEqual(self.prepare()['requests'],1)
        self.assertEqual(self.prepare()['observed'],1)
        self.assertEqual(self.r.read('vehicle_context','129')['records'][0]['data']['stock_parameters']['speed'],45)
    def test_session_change_preserves_pending(self):
        self.prepare();req=self.exchange();self.snap['session']='d'*32
        now=time.time();self.assertIsNone(self.exchange(now))
        retry=self.exchange(now+121)
        self.assertNotEqual(retry['id'],req['id'])
        self.assertEqual(retry['tasks'],req['tasks'])
