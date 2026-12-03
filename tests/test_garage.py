"""Garage regressions, using synthetic native structures matching the private pack's schema."""
import hashlib,json,struct,tempfile,threading,time,unittest,zipfile,zlib
from pathlib import Path
from src.core.foundation import Paths,Settings
from src.core.database import PlayerDB
from src.core.garage import GarageData,normalized_params,comparisons,SETUP


def wrapped(v):return {'status':'observed','value':v}
def config(inv=7,tank=1,gun=4):
    return dict(invID=inv,intCD=tank,name='ussr:Test_Tank',userName='Test Tank',type='lightTank',level=3,
        isPremium=False,isElite=False,isRented=False,isLocked=False,modules={'gun':{'intCD':gun,'userName':'Gun'},'turret':{'intCD':3,'userName':'Turret'},'chassis':{'intCD':2,'userName':'Chassis'},'engine':{'intCD':5,'userName':'Engine'},'radio':{'intCD':6,'userName':'Radio'},'fuelTank':{'intCD':8,'userName':'Fuel'}},
        optDevices=[None],shells=[{'intCD':9,'count':20}],shells_layout=[{'intCD':9,'count':20}],consumables=[None],battleBoosters=[],crew_slots=[{'slot':0,'crew_id':11}],ammo_capacity=20,
        purchase_price={'credits':100},resale_price={'credits':50},personal_discount_price=None)
def inventory(inv=7,tank=1,name='Test Tank'):
    return dict(inventory_id=inv,tank_id=tank,name=name,tier=3,nation_id=0,combat_xp=60)
def performance(c,stamp=None):
    return dict(inventory_id=c['invID'],vehicle_id=c['intCD'],setup={k:c[k] for k in SETUP},sampled_at=time.time() if stamp is None else stamp,
        parameters={'maxHealth':200,'circularVisionRadius':[300],'speedLimits':[45,20],'invisibilityStillFactor':{'current':20,'atShot':5}},physics={'terrainResistance':[1,1.5,2]},clip=[1,0],yaw_limits=wrapped(None))

class Catalogue:
    sha='fixture'
    lock=threading.RLock()
class Reconciler:
    def __init__(self):self.calls=[]
    def status(self):return {'status':'Database up to date'}
    def read(self,category,identity,limit=1):
        self.calls.append((category,identity));mid=int(identity)
        if category=='vehicles':d={'identity':{'intCD':wrapped(mid),'name':wrapped('ussr:Test_Tank'),'fullDescription':wrapped('Fixture')}}
        elif category=='vehicle_context':
            d={'vehicle_id':mid,'stock_parameters':{'maxHealth':180,'circularVisionRadius':[280],'speedLimits':[40,15]},'stock_modules':{'chassis':2,'engine':5,'radio':6,'fuelTank':8,'turrets':[[3,4]]},
                'descriptor':{'physics':wrapped({'terrainResistance':[1,1.5,2]})},'modules':{},'turret_groups':[[{'turret':{'compactDescr':wrapped(3)},'guns':[{'compactDescr':wrapped(4),'maxAmmo':wrapped(20),'clip':wrapped([1,0]),'turretYawLimits':wrapped(None),'reloadTime':wrapped(3)}]}]]}
        else:d={'identity':{'intCD':wrapped(mid),'userName':wrapped('Module '+identity)}}
        return {'quality':'file_reconciled','records':[{'data':d}]}

class GarageTests(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory();self.addCleanup(t.cleanup);self.root=Paths(Path(t.name)/'portable').prepare().root
        self.db=PlayerDB(self.root);self.a=self.db.activate('eu','a','s');self.rec=Reconciler();self.g=GarageData(self.root,self.db,Catalogue(),self.rec)
        self.c=config();self.put(self.a,self.c)
    def put(self,a,c,name='Test Tank'):
        inv=c['invID'];tank=c['intCD'];self.db.write(a,self.db.revision(a),[('garage','inventory',[inventory(inv,tank,name)],'verified'),('garage','configurations',[{'inventory_id':inv,'vehicle':c}],'verified'),('garage','selected',{'inventory_id':inv,'tank_id':tank},'verified'),('garage','performance.'+str(inv),performance(c),'verified')])
    def test_actual_owned_context_and_stats(self):
        snap=self.g.snapshot();self.assertEqual(snap['selected'],7);self.assertEqual(len(snap['vehicles']),1)
        self.assertEqual(snap['vehicles'][0]['configuration']['modules']['gun']['intCD'],4)
        detail=self.g.detail(7,('eu','a'));stats={x['key']:x for x in detail['statistics']}
        self.assertEqual(stats['maxHealth']['delta'],20);self.assertEqual(stats['circularVisionRadius']['current'],300);self.assertEqual(stats['forward_speed']['stock'],40)
        self.assertEqual(stats['yaw_limits']['stock'],[-180,180]);self.assertEqual(stats['terrainResistance']['stock'],[1,1.5,2]);self.assertEqual(stats['still_shot']['current'],5)
        gun=next(x for x in detail['modules'] if x['role']=='gun');self.assertEqual(gun['stock_name'],'Module 4');self.assertEqual(gun['mounted_name'],'Gun');self.assertEqual(gun['characteristics']['reloadTime'],{'stock':3,'mounted':3})
        self.assertIsNone(self.g.detail(99,('eu','a')))
    def test_configuration_mismatch_and_old_samples(self):
        c=config(gun=999);self.db.write(self.a,self.db.revision(self.a),[('garage','configurations',[{'inventory_id':7,'vehicle':c}],'verified')]);d=self.g.detail(7,('eu','a'))
        self.assertEqual(d['vehicle']['performance_quality'],'missing');self.assertTrue(all(x['current'] is None for x in d['statistics']))
        self.db.write(self.a,self.db.revision(self.a),[('garage','performance.7',performance(c,time.time()-180),'verified')]);d=self.g.detail(7,('eu','a'));self.assertEqual(d['vehicle']['performance_quality'],'saved / stale')
    def test_offline_restart_and_multi_account_isolation(self):
        self.db.active=None;reopened=PlayerDB(self.root);g=GarageData(self.root,reopened,Catalogue(),self.rec)
        self.assertFalse(g.snapshot()['live']);self.assertEqual(g.snapshot()['account'],('eu','a'));self.assertEqual(g.detail(7,('eu','a'))['vehicle']['performance_quality'],'saved / stale')
        b=reopened.activate('eu','b','s2');self.db=reopened;self.put(b,config(7,17),'Other Tank')
        self.assertEqual(g.snapshot(('eu','a'))['account'],('eu','b'));self.assertIsNone(g.detail(7,('eu','a')))
        reopened.active=None;new=PlayerDB(self.root);g=GarageData(self.root,new,Catalogue(),self.rec)
        self.assertIsNone(g.snapshot()['account']);self.assertEqual(g.snapshot(('eu','a'))['vehicles'][0]['tank_id'],1);self.assertEqual(g.snapshot(('eu','b'))['vehicles'][0]['tank_id'],17)
    def test_duplicate_type_no_arbitrary_follow(self):
        self.db.write(self.a,self.db.revision(self.a),[('garage','inventory',[inventory(),inventory(8)],'verified'),('garage','selected',{'tank_id':1},'verified')])
        self.assertIsNone(self.g.snapshot()['selected'])
        self.db.write(self.a,self.db.revision(self.a),[('garage','selected',{'tank_id':1,'inventory_id':99},'verified')]);self.assertIsNone(self.g.snapshot()['selected'])
        self.db.write(self.a,self.db.revision(self.a),[('garage','selected',{'tank_id':1,'inventory_id':8},'verified')]);self.assertEqual(self.g.snapshot()['selected'],8)
    def test_sold_vehicle_is_not_advised(self):
        self.db.write(self.a,self.db.revision(self.a),[('garage','inventory',[],'verified')]);self.assertEqual(self.g.snapshot()['vehicles'],[]);self.assertIsNone(self.g.detail(7,('eu','a')))
    def test_local_image_and_cache(self):
        # Tiny valid PNG, no game assets distributed.
        def chunk(k,b):return struct.pack('>I',len(b))+k+b+struct.pack('>I',zlib.crc32(k+b)&0xffffffff)
        png=b'\x89PNG\r\n\x1a\n'+chunk(b'IHDR',struct.pack('>2I5B',1,1,8,2,0,0,0))+chunk(b'IDAT',zlib.compress(b'\0\xff\0\0'))+chunk(b'IEND',b'')
        game=self.root.parent/'game';(game/'res'/'packages').mkdir(parents=True);(game/'WorldOfTanks.exe').touch();(game/'version.xml').write_text('<root><version>2.4.2.1</version></root>');Settings(self.root).update(game_path=str(game))
        path=game/'res'/'packages'/'gui-part1.pkg'
        with zipfile.ZipFile(path,'w') as z:z.writestr('gui/maps/icons/vehicle/unique/normal_ussr-Test_Tank.png',png)
        result=Path(self.g.image('ussr:Test_Tank'));self.assertEqual(result.read_bytes(),png);path.unlink();self.assertEqual(self.g.image('ussr:Test_Tank'),str(result));self.assertIsNone(self.g.image('../outside'))
        (game/'version.xml').write_text('<root><version>2.4.2.2</version></root>');self.assertIsNone(self.g.image('ussr:Test_Tank'))
    def test_unknown_not_zero(self):
        r={x['key']:x for x in comparisons(normalized_params({}),normalized_params({'maxHealth':0}))}
        self.assertIsNone(r['maxHealth']['stock']);self.assertEqual(r['maxHealth']['current'],0);self.assertIsNone(r['maxHealth']['delta'])

if __name__=='__main__':unittest.main()
