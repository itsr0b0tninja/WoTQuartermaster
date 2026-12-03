import json,tempfile,threading,time,unittest
from pathlib import Path
from unittest.mock import patch
from src.core.foundation import Paths
from src.core.database import PlayerDB
from src.core.diagnostics import Diagnostics
from src.core.connector import Connector,MOD,VERSION

class ConnectorTests(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory();self.addCleanup(t.cleanup)
        self.root=Paths(Path(t.name)/'portable').prepare().root
        self.game=Path(t.name)/'game';self.game.mkdir();(self.game/'WorldOfTanks.exe').touch()
        (self.game/'version.xml').write_text('<root><version>2.4.2.1</version></root>')
        self.mods=self.game/'mods'/'2.4.2.1';self.mods.mkdir(parents=True)
        self.db=PlayerDB(self.root);self.log=Diagnostics(self.root/'logs');self.addCleanup(self.log.close)
        self.c=Connector(self.root,self.db,self.log);self.cancel=threading.Event()
        with patch('src.core.connector.bundle',return_value=b'test connector'),patch('src.core.updater.game_closed',return_value=True):
            self.m=self.c.install(self.game,'eu',self.cancel)
        self.now=time.time()
        self.s=dict(schema=1,connector_version=VERSION,installation=self.m['installation'],region='eu',game_version='2.4.2.1',session='a'*32,revision=1,heartbeat_at=self.now,status='garage',account='b'*24,data=dict(credits=100,free_xp=5,gold=0,bonds=0,garage=[dict(inventory_id=1,tank_id=2,name='Synthetic',tier=3,nation_id=0,combat_xp=10,field_errors={})],selected_tank=None),field_errors={})
    def poll(self):
        (self.c.folder/'connector.json').write_text(json.dumps(self.s))
        return self.c.poll(str(self.game),self.cancel,self.now)
    def test_garage_optional_performance_isolated_and_preserved(self):
        from test_garage import config,performance
        c=config(1,2);sample=performance(c,self.now)
        self.s['data']['garage_performance']=dict(status='ok',data=sample,errors={})
        self.poll();a=self.db.active;self.assertEqual(self.db.read(a,'garage','performance.1')['value']['vehicle_id'],2)
        self.s['revision']+=1;sample['vehicle_id']=999
        self.assertIn('Connected',self.poll()['state']);self.assertEqual(self.db.read(a,'garage','performance.1')['value']['vehicle_id'],2)
        self.s['revision']+=1;sample['vehicle_id']=2;sample['sampled_at']=self.now-180
        self.assertIn('Connected',self.poll()['state']);self.assertEqual(self.db.read(a,'garage','performance.1')['value']['vehicle_id'],2)
    def test_sync_and_idempotence(self):
        self.assertEqual(self.poll()['state'],'Connected — garage')
        a=self.db.active;r=self.db.revision(a)
        self.assertEqual(self.db.read(a,'finance','credits')['value'],100)
        self.assertEqual(self.db.read(a,'garage','inventory')['value'][0]['tank_id'],2)
        self.s['revision']+=1;self.poll();self.assertEqual(self.db.revision(a),r)
        self.s['data']['credits']=200;self.s['revision']+=1;self.poll()
        self.assertEqual(self.db.read(a,'finance','credits')['value'],200)
    def test_switch_and_stale(self):
        self.poll();a=self.db.active
        self.s['account']='c'*24;self.s['revision']+=1;self.s['data']['credits']=20;self.poll()
        self.assertEqual(self.db.status()['accounts'],2)
        with self.assertRaises(ValueError):self.db.read(a,'finance','credits')
        self.s['heartbeat_at']-=60;self.assertIn('Disconnected',self.poll()['state']);self.assertIsNone(self.db.active)
        self.s['heartbeat_at']=self.now;self.s['account']='b'*24;self.s['revision']+=1;self.s['data']['credits']=None;self.poll()
        self.assertEqual(self.db.read(self.db.active,'finance','credits')['value'],100)
    def test_reject_bad_install_and_snapshot(self):
        self.s['installation']='f'*32;self.assertIn('Waiting',self.poll()['state']);self.assertEqual(self.db.status()['accounts'],0)
        self.s['installation']=self.m['installation'];self.s['data']['credits']=-5
        self.assertIn('Invalid',self.poll()['state']);self.assertEqual(self.db.status()['accounts'],0)
    def test_game_running_blocks_install(self):
        with patch('src.core.updater.game_closed',return_value=False):
            with self.assertRaises(ValueError):self.c.install(self.game,'eu',self.cancel)
        self.assertEqual((self.mods/MOD).read_bytes(),b'test connector')
    def test_stopped_and_restarted(self):
        self.poll();self.s['status']='stopped';self.s['revision']+=1;self.assertEqual(self.poll()['state'],'Game closed')
        self.s['session']='d'*32;self.s['revision']=1;self.s['status']='garage';self.assertIn('Connected',self.poll()['state'])
        self.s['session']='a'*32;self.assertIn('Invalid',self.poll()['state'])

    def test_install_does_not_require_account_and_repair_preserves_old_bytes(self):
        self.assertIsNone(self.db.active)
        self.assertEqual(self.db.status()['accounts'],0)
        old_ini=(self.mods/'connector.ini').read_bytes()
        old_meta=self.c.meta.read_bytes()
        with patch('src.core.connector.bundle',return_value=b'repaired'),patch('src.core.updater.game_closed',return_value=True):
            m=self.c.install(self.game,'eu',self.cancel)
        backup=self.root/'backups'/('connector-'+m['installation'])
        self.assertEqual((backup/MOD).read_bytes(),b'test connector')
        self.assertEqual((backup/'connector.ini').read_bytes(),old_ini)
        self.assertEqual((backup/'previous-installation.json').read_bytes(),old_meta)
        self.assertEqual((self.mods/MOD).read_bytes(),b'repaired')
        self.assertIsNone(self.db.active)
    def test_missing_fields_mark_previous_values_stale(self):
        self.s['data']['selected_tank']={'tank_id':2}
        self.poll()
        self.s['revision']+=1
        self.s['data']['credits']=None
        self.s['data']['garage']=None
        self.s['data']['selected_tank']=None
        self.s['field_errors']={'credits':'Unavailable','garage':'Unavailable','selected_tank':'Unavailable'}
        self.assertIn('partial',self.poll()['state'])
        a=self.db.active
        for kind,key,value in [('finance','credits',100),('garage','selected',{'tank_id':2})]:
            r=self.db.read(a,kind,key)
            self.assertEqual(r['value'],value)
            self.assertEqual(r['quality'],'stale')
        self.assertEqual(self.db.read(a,'garage','inventory')['quality'],'stale')
    def test_conflicting_same_revision_rejected(self):
        self.poll()
        self.s['data']['credits']=123
        self.assertIn('Invalid',self.poll()['state'])
        self.assertIsNone(self.db.active)
        self.s['revision']+=1
        self.s['data']['credits']=None
        self.s['field_errors']={'credits':'Unavailable'}
        self.poll()
        self.assertEqual(self.db.read(self.db.active,'finance','credits')['value'],100)

    def section(self,name,value,status='ok',errors=None,stamp=None):
        self.s['data'].setdefault('sections',{})[name]=dict(status=status,data=value,errors=errors or {},sampled_at=self.now if stamp is None else stamp,elapsed_ms=1)
    def test_account_sections_preserve_and_recover(self):
        self.section('crew',{'11':{'skills':['recon']}})
        self.section('depot',{'SHELL':{'12':100}})
        self.section('research',{'unlocked_item_ids':[2,3]})
        self.section('configurations',[{'inventory_id':1,'vehicle':{'modules':{'gun':{'intCD':5}}}}])
        self.s['data']['premium']=False;self.s['data']['premium_expiry']=None
        self.assertIn('synchronising',self.poll()['state'])
        a=self.db.active
        self.assertEqual(self.db.read(a,'crew','roster')['value']['11']['skills'],['recon'])
        self.assertEqual(self.db.read(a,'depot','stock')['quality'],'verified')
        self.assertIs(self.db.read(a,'finance','premium')['value'],False)
        revision=self.db.revision(a);self.s['revision']+=1;self.poll()
        self.assertEqual(self.db.revision(a),revision)
        self.s['revision']+=1
        self.section('crew',{'11':{'skills':None}},'partial',{'crew.11.skills':'AttributeError'})
        result=self.poll()
        self.assertIn('partial',result['state'])
        self.assertIn('crew.skills: AttributeError (1)',result['issues'])
        self.assertEqual(self.db.read(a,'crew','roster')['value']['11']['skills'],['recon'])
        self.assertEqual(self.db.read(a,'crew','roster')['quality'],'stale')
        self.assertEqual(self.db.read(a,'crew','roster.partial')['quality'],'unverified')
        self.s['revision']+=1
        self.section('crew',{'11':{'skills':['recon','concealment']}})
        self.poll()
        self.assertEqual(self.db.read(a,'crew','roster')['quality'],'verified')
        self.assertEqual(self.db.read(a,'crew','roster.partial')['quality'],'stale')
        self.assertIsNone(self.db.read(a,'crew','roster.partial')['value'])
    def test_section_age_and_scope(self):
        self.section('depot',{'SHELL':{'12':100}})
        self.poll();old=self.db.active
        self.s['revision']+=1
        self.section('depot',{'SHELL':{}},stamp=self.now-91)
        self.assertEqual(self.poll()['coverage']['depot'],'stale')
        self.assertEqual(self.db.read(old,'depot','stock')['value'],{'SHELL':{'12':100}})
        self.s['revision']+=1;self.s['account']='c'*24
        self.s['data']['sections']={}
        self.poll()
        self.assertIsNone(self.db.read(self.db.active,'depot','stock'))
        self.s['revision']+=1;self.s['account']='b'*24
        self.poll()
        self.assertEqual(self.db.read(self.db.active,'depot','stock')['value'],{'SHELL':{'12':100}})
    def test_invalid_section_cannot_overwrite(self):
        self.section('crew',{'11':{'skills':[]}})
        self.poll()
        self.s['revision']+=1
        self.section('crew',[],status='ok')
        self.assertIn('Invalid',self.poll()['state'])
        self.assertIsNone(self.db.active)
        self.s['revision']+=1;self.s['data']['sections']={}
        self.poll()
        self.assertEqual(self.db.read(self.db.active,'crew','roster')['value'],{'11':{'skills':[]}})
    def test_all_sections_complete_and_changed_only(self):
        from src.core.connector import SECTIONS
        for name,(_,_,shape) in SECTIONS.items():self.section(name,shape())
        r=self.poll();self.assertEqual(r['state'],'Connected — garage')
        self.assertEqual(set(r['coverage'].values()),{'ok'})
        a=self.db.active;revision=self.db.revision(a)
        self.s['revision']+=1;self.poll();self.assertEqual(self.db.revision(a),revision)

    def test_optional_loot_box_unknown_not_empty(self):
        from src.core.connector import SECTIONS
        for name,(_,_,shape) in SECTIONS.items():self.section(name,shape())
        self.section('depot',{'SHELL':{'12':100},'LOOT_BOX':None,'LOOT_BOX_status':'unavailable'})
        r=self.poll();self.assertEqual(r['state'],'Connected — garage')
        self.assertEqual(r['optional_inventory'],{'LOOT_BOX':'unavailable'})
        a=self.db.active
        row=self.db.read(a,'depot','stock')
        self.assertIsNone(row['value']['LOOT_BOX'])
        self.assertEqual(row['value']['LOOT_BOX_status'],'unavailable')
        self.assertEqual(self.db.read(a,'depot','loot_boxes')['quality'],'missing')
        self.s['revision']+=1
        self.section('depot',{'SHELL':{'12':100},'LOOT_BOX':{},'LOOT_BOX_status':'ok'})
        self.assertEqual(self.poll()['optional_inventory']['LOOT_BOX'],'ok')
        self.assertEqual(self.db.read(a,'depot','loot_boxes')['quality'],'verified')
        self.s['revision']+=1
        self.section('depot',{'SHELL':None,'LOOT_BOX':None,'LOOT_BOX_status':'unavailable'},'partial',{'SHELL':'Unavailable'})
        self.assertIn('partial',self.poll()['state'])
        self.assertEqual(self.db.read(a,'depot','stock')['value']['SHELL'],{'12':100})
        self.assertEqual(self.db.read(a,'depot','loot_boxes')['quality'],'stale')
        self.assertEqual(self.db.read(a,'depot','loot_boxes')['value'],{})
    def test_invalid_optional_inventory_rejected(self):
        self.section('depot',{'LOOT_BOX':{},'LOOT_BOX_status':'unavailable'})
        self.assertIn('Invalid',self.poll()['state'])

    def battle_file(self,aid='123',account=None,mode=1,bots=False,xp=45,token=None,stamp=None):
        import hashlib
        account=account or self.s['account']
        d=dict(common={'bonusType':mode,'arenaTypeID':5},personal={'2':{'credits':1000,'xp':xp,'damageDealt':123,'autoLoadCost':[20,0]}},avatar={'team':1},bots_present=bots,field_errors={})
        digest=hashlib.sha256(json.dumps(d,ensure_ascii=True,sort_keys=True,separators=(',',':')).encode('ascii')).hexdigest()
        from src.core.battle_inbox import mode_of
        r=dict(schema=1,account=account,region='eu',installation=token or self.m['installation'],game_version='2.4.2.1',session='a'*32,battle_id=aid,observed_at=self.now if stamp is None else stamp,source='notice',digest=digest,mode=mode_of(d),data=d)
        folder=self.root/'database'/'pending'/'battle-results'/'eu'/account/'results'
        folder.mkdir(parents=True,exist_ok=True)
        p=folder/(aid+'.'+digest+'.json');p.write_text(json.dumps(r))
        return p,r
    def test_battle_inbox_import_revisions_restart_and_modes(self):
        p,_=self.battle_file()
        r=self.poll()['battle_summary'];self.assertEqual(r['total'],1);self.assertEqual(r['modes'],{'random_pvp':1});self.assertFalse(p.exists())
        a=self.db.active;rev=self.db.revision(a)
        self.battle_file();self.poll()
        self.assertEqual(self.db.revision(a),rev)
        self.battle_file(xp=67,stamp=self.now+1)
        r=self.poll()['battle_summary'];self.assertEqual(r['total'],1);self.assertEqual(r['recent'][0]['xp'],67);self.assertEqual(r['recent'][0]['revisions'],2)
        self.battle_file(aid='124',mode=46)
        self.battle_file(aid='125',bots=None)
        r=self.poll()['battle_summary'];self.assertEqual(r['total'],3);self.assertEqual(r['modes'],{'random_pvp':1,'ai_or_mixed':1,'random_unverified':1})
        self.c=Connector(self.root,self.db,self.log)
        self.battle_file();self.assertEqual(self.poll()['battle_summary']['total'],3)
        self.assertEqual(len(self.db.battles(self.db.active)),3)
    def test_battle_inbox_account_isolation_and_invalid(self):
        p,_=self.battle_file(account='c'*24)
        self.assertEqual(self.poll()['battle_summary']['total'],0);self.assertTrue(p.exists())
        self.s['account']='c'*24;self.s['revision']+=1
        self.assertEqual(self.poll()['battle_summary']['total'],1);self.assertFalse(p.exists())
        p,r=self.battle_file(aid='124')
        r['data']['personal']['2']['playerName']='private';p.write_text(json.dumps(r))
        result=self.poll();self.assertEqual(result['state'],'Connected — garage');self.assertEqual(result['battle_summary']['total'],1);self.assertEqual(result['battle_summary']['quarantined'],1)
        self.assertFalse(p.exists())
        self.s['account']='b'*24;self.s['revision']+=1
        self.assertEqual(self.poll()['battle_summary']['total'],0)
    def test_battle_inbox_previous_installation(self):
        p,_=self.battle_file()
        with patch('src.core.connector.bundle',return_value=b'repaired'),patch('src.core.updater.game_closed',return_value=True):
            self.m=self.c.install(self.game,'eu',self.cancel)
        self.s['installation']=self.m['installation'];self.s['session']='d'*32
        self.assertEqual(self.poll()['battle_summary']['total'],1)
        self.assertFalse(p.exists())

    def test_recovery_health_and_awaiting_survive_repair(self):
        from src.core.connector import SECTIONS
        for name,(_,_,shape) in SECTIONS.items():self.section(name,shape())
        folder=self.root/'database'/'pending'/'battle-results'/'eu'/self.s['account']/'awaiting'
        folder.mkdir(parents=True);marker=folder/'123.json';marker.write_text('{}')
        recovery=dict(requests=1,success=0,native_failure=1,timeout=0,discard=0,projection_error=0,request_error=0,exhausted=0,expired=0,rearmed=1,last='native_failure',code=-7)
        self.s['data']['battle_collection']=dict(hooks=['arena','notice','posted'],events=0,saved=0,recovered=0,errors=0,last_error=None,recovery=recovery)
        result=self.poll();self.assertEqual(result['battle_summary']['awaiting'],1)
        self.assertEqual(result['battle_summary']['total'],0);self.assertEqual(result['battle_summary']['hook_health']['recovery'],recovery)
        self.assertEqual(set(result['coverage'].values()),{'ok'})
        with patch('src.core.connector.bundle',return_value=b'repaired'),patch('src.core.updater.game_closed',return_value=True):
            self.m=self.c.install(self.game,'eu',self.cancel)
        self.s['installation']=self.m['installation'];self.s['session']='d'*32
        self.assertEqual(self.poll()['battle_summary']['awaiting'],1);self.assertTrue(marker.exists())
        self.battle_file()
        result=self.poll()['battle_summary'];self.assertEqual(result['total'],1);self.assertEqual(result['awaiting'],0);self.assertFalse(marker.exists())
