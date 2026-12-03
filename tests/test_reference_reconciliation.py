"""Use saved source changes with the existing catalogue's column contracts."""
import gzip,json,sqlite3,time,unittest
from contextlib import closing
import test_reference_maintenance as fixtures
from src.core.reference_reconciliation import Reconciler
from src.core.qmpack import canonical,digest,file_hash
class Log(fixtures.Log):
    def debug(self,*a,**k):pass
class ReconciliationTests(unittest.TestCase):
    put=fixtures.ReferenceTests.put
    check=fixtures.ReferenceTests.check
    def setUp(self):
        fixtures.ReferenceTests.setUp(self)
        p=self.root/'base.qmpack'
        sections=[
          ('file_records',['id','category','nation','name','source_id','path','owner'],[[10,'vehicles','usa','TestTank',1,'/root',None]]),
          ('identity_links',['native_row','category','identity','file_record'],[[20,'vehicles','129',10]]),
          ('native_row_headers',['id','category','identity'],[[20,'vehicles','129']]),
          ('data_file_fields',['id','record_id','field','value_json','unit','source_id','path','status'],[[30,10,'speed',1,None,1,'/root/speed[0]','file_value']]),
          ('value_pool',['id','value'],[[1,'"40"']]),
        ]
        with closing(sqlite3.connect(p)) as db,db:
            for i,(name,cols,rows) in enumerate(sections,3):
                raw=canonical(rows);h=digest(raw)
                db.execute('INSERT INTO sections VALUES(?,?,?,?,?,?)',(i,name,json.dumps(cols),json.dumps([cols[0]]),len(rows),h))
                db.execute('INSERT INTO blocks VALUES(?,?,?,?,?,?,?,?,?,?,?)',(i,i,0,rows[0][0],rows[-1][0],len(rows),'rows',len(raw),h,h,gzip.compress(raw)))
        self.cat.install(p);self.original_path=self.cat.pack.path;self.original=self.cat.sha
        self.put('scripts.pkg',{fixtures.A:fixtures.NEW})
        self.assertEqual(self.check()['pending'],1)
        self.assertEqual(self.check()['hashed'],0)
        self.r=Reconciler(self.cat,Log())
        self.folder=self.root/'cache'/'connector';self.folder.mkdir(parents=True,exist_ok=True)
        self.meta=dict(version='0.1.6',installation='a'*32,region='eu',patch='2.4.2.1')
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
        m=dict(chassis=130,engine=133,radio=135,fuelTank=136,turrets=[[131,132]])
        row=dict(vehicle_id=129,catalogue={'identity':{'intCD':{'value':129}}},context={'vehicle_id':129},configurations=[m]*100,research_edges=[{'target':258,'xp':1234}],fitting_items=[['equipment',251]]*500)
        reply=dict(key=task['key'],status='observed',data=row,error=None)
        self.response(req,[dict(reply,data=dict(row,vehicle_id=999))])
        with self.assertRaises(ValueError):self.exchange()
        self.response(req,[reply]);self.assertIsNone(self.exchange())
        self.assertEqual(self.r.read('research','129')['records'][0]['data'][0]['xp'],1234)
        self.assertEqual(self.prepare()['waiting'],0)
        self.assertEqual(self.prepare()['requests'],1)
        self.assertEqual(self.prepare()['status'],'Database up to date')
        self.assertEqual(self.r.read('vehicles','129')['records'][0]['data']['identity']['intCD']['value'],129)
    def test_same_values_changed_file_no_requests(self):
        self.put('scripts.pkg',{fixtures.A:b'<root> <speed>40</speed> </root>'})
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
    def test_session_change_preserves_pending(self):
        self.prepare();req=self.exchange();self.snap['session']='d'*32
        now=time.time();self.assertIsNone(self.exchange(now))
        retry=self.exchange(now+121)
        self.assertNotEqual(retry['id'],req['id'])
        self.assertEqual(retry['tasks'],req['tasks'])
