"""Inventory: exact identity, quantity, money, account and quality regressions."""
import tempfile,unittest,threading
from pathlib import Path
from src.core.foundation import Paths
from src.core.database import PlayerDB
from src.core.inventory import InventoryData,CATEGORIES
from src.core.garage import GarageData
from test_garage import Catalogue,Reconciler,config,inventory,wrapped

def seed(db,a):
    c=config()
    c['optDevices']=[{'intCD':101,'slot_index':0,'userName':'Fixture optics'},None]
    c['shells']=[{'intCD':201,'slot_index':0,'count':20,'userName':'Fixture AP'}]
    c['shells_layout']=[{'intCD':201,'count':20}]
    c['consumables']=[{'intCD':301,'slot_index':0,'userName':'Fixture kit'},None]
    c['battleBoosters']=[{'intCD':401,'slot_index':0,'userName':'Fixture directive'}]
    raw={cat:{} for cat in CATEGORIES};raw.update(OPTIONALDEVICE={'101':2},SHELL={'201':80},EQUIPMENT={'301':4,'401':3},BATTLE_BOOSTER={'401':3},PERSONAL_RESERVE={'10':2},LOOT_BOX=None,LOOT_BOX_status='unavailable',personal_reserve_details={'10':{'resource':[1,50]}},CUSTOMIZATION={'3':{'22':2}})
    def quote(i,n,name,price):
        return dict(count=n,item=dict(intCD=i,userName=name,buy=price,sell={'credits':10},default_buy=price))
    details={'OPTIONALDEVICE':{'101':quote(101,2,'Fixture optics',{'credits':100,'gold':0})},'SHELL':{'201':quote(201,80,'Fixture AP',{'credits':4})},'EQUIPMENT':{'301':quote(301,4,'Fixture kit',{'credits':50})},'BATTLE_BOOSTER':{'401':quote(401,3,'Fixture directive',{'crystal':5})}}
    db.write(a,db.revision(a),[('garage','inventory',[inventory()],'verified'),('garage','configurations',[dict(inventory_id=7,vehicle=c)],'verified'),('garage','selected',{'inventory_id':7,'tank_id':1},'verified'),('depot','stock',raw,'verified'),('depot','details',details,'verified'),('depot','loot_boxes',None,'missing')])
    return c,raw,details

class Reference(Reconciler):
    def read(self,category,identity,limit=1):
        if category=='vehicle_context':
            r=super().read(category,identity,limit)
            g=r['records'][0]['data']['turret_groups'][0][0]['guns'][0]
            g['shots']=[{'shell_id':201,'shot':{'speed':wrapped(999),'piercingPower':wrapped([100,85])},'shell':{'damage':wrapped(50)}}]
            return r
        if category in ('equipment','ammunition','consumables','boosters'):
            return dict(quality='file_reconciled',records=[{'data':dict(identity={'intCD':wrapped(int(identity)),'userName':wrapped('Database fixture '+identity),'fullDescription':wrapped('Database effect')},descriptor={'kind':wrapped('ARMOR_PIERCING')},rules={'cooldown':wrapped(80)},kpi=[{'name':'fixture','value':1.15}],base_buy={'credits':20},base_sell={'credits':10})}])
        return super().read(category,identity,limit)
    def source(self,name,key,limit):
        if name=='fit_vehicle_profiles':return [{'vehicle_id':key,'profile_id':1}]
        if name=='fit_profile_entries':return [{'profile_id':1,'item_id':101,'category':'equipment','slot':0,'allowed':1,'reason':None}]
        return []

class InventoryTests(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory();self.addCleanup(t.cleanup);self.root=Paths(Path(t.name)/'portable').prepare().root
        self.db=PlayerDB(self.root);self.a=self.db.activate('eu','a','s');self.c,self.raw,self.prices=seed(self.db,self.a)
        self.cat=Catalogue();self.ref=Reference();self.g=GarageData(self.root,self.db,self.cat,self.ref)
        self.service=InventoryData(self.db,self.cat,self.ref,self.g)
    def rows(self,s=None):return {(x['category'],x['id']):x for x in (s or self.service.snapshot())['rows']}
    def test_depot_and_mounted_exactly_once(self):
        s=self.service.snapshot();r=self.rows(s)
        self.assertEqual((r['OPTIONALDEVICE',101]['depot'],r['OPTIONALDEVICE',101]['mounted'],r['OPTIONALDEVICE',101]['total']),(2,1,3))
        self.assertEqual((r['SHELL',201]['depot'],r['SHELL',201]['mounted'],r['SHELL',201]['total']),(80,20,100))
        self.assertNotIn(('EQUIPMENT',401),r);self.assertEqual(r['BATTLE_BOOSTER',401]['total'],4)
        self.assertEqual(r['CUSTOMIZATION','3:22']['depot'],2)
        self.assertEqual(r['PERSONAL_RESERVE',10]['depot'],2)
        self.assertEqual(r['PERSONAL_RESERVE',10]['total'],2)
        self.assertFalse(r['PERSONAL_RESERVE',10]['mounted_applicable'])
        self.assertEqual(s['stock_quality']['LOOT_BOX'],'unavailable')
        self.assertEqual(s['vehicles'][7]['slots']['OPTIONALDEVICE'][1]['status'],'Empty')
    def test_specialist_stock_and_bound_customisation(self):
        raw=dict(self.raw,CUSTOMIZATION={'3':{'22':{'0':2,'123':4},'23':{'0':'bad'}}},CREW_BOOKS={'111':3},item_presentation={'CUSTOMIZATION':{'3:22':{'userName':'Native style'}}})
        self.db.write(self.a,self.db.revision(self.a),[('depot','stock',raw,'verified')])
        r=self.rows();self.assertEqual(r['CUSTOMIZATION','3:22']['depot'],6)
        self.assertEqual(r['CUSTOMIZATION','3:22']['stock_quality'],'unverified')
        self.assertEqual(r['CUSTOMIZATION','3:22']['name'],'Native style')
        self.assertIsNone(r['CUSTOMIZATION','3:22']['total'])
        self.assertEqual(r['CREW_BOOKS',111]['total'],3)
        self.assertFalse(r['CREW_BOOKS',111]['mounted_applicable'])
    def test_exact_shell_projection_cache(self):
        from unittest.mock import patch
        with patch.object(self.g,'native',wraps=self.g.native) as native:
            self.assertIn(201,self.service.fit(1,'SHELL',4,3)['items'])
            self.assertIn(201,self.service.fit(1,'SHELL',4,3)['items'])
            self.assertEqual(native.call_count,1)
            self.assertEqual(self.service.fit(1,'SHELL',999,3)['items'],{})
            self.assertEqual(native.call_count,2)
            self.cat.sha='new-reference'
            self.assertIn(201,self.service.fit(1,'SHELL',4,3)['items'])
            self.assertEqual(native.call_count,3)
    def test_prices_and_replacement_currencies(self):
        s=self.service.snapshot();self.assertEqual(s['depot_value']['currencies'],{'credits':890})
        self.assertFalse(s['depot_value']['complete'])
        self.assertEqual(s['vehicles'][7]['replacement']['SHELL']['currencies'],{'credits':80})
        self.assertEqual(s['vehicles'][7]['replacement']['BATTLE_BOOSTER']['currencies'],{'crystal':5})
    def test_missing_category_is_not_zero_and_conflicts_dedup(self):
        raw=dict(self.raw,OPTIONALDEVICE=None,BATTLE_BOOSTER={'401':2})
        self.db.write(self.a,self.db.revision(self.a),[('depot','stock',self.raw,'stale'),('depot','stock.partial',raw,'unverified')])
        r=self.rows();self.assertEqual(r['OPTIONALDEVICE',101]['depot'],2);self.assertEqual(r['OPTIONALDEVICE',101]['stock_quality'],'stale')
        self.assertNotIn(('EQUIPMENT',401),r);self.assertEqual(r['BATTLE_BOOSTER',401]['stock_quality'],'unverified')
        self.assertIsNone(r['OPTIONALDEVICE',101]['total'])
    def test_mounted_only_zero_and_stale_prices(self):
        raw=dict(self.raw,OPTIONALDEVICE={});p=dict(self.prices,OPTIONALDEVICE={'101':dict(count=0,item=self.prices['OPTIONALDEVICE']['101']['item'])})
        self.db.write(self.a,self.db.revision(self.a),[('depot','stock',raw,'verified'),('depot','details',p,'verified')])
        r=self.rows()['OPTIONALDEVICE',101];self.assertEqual(r['depot'],0);self.assertEqual(r['total'],1)
        self.assertEqual(r['price_quality'],'verified')
        self.db.write(self.a,self.db.revision(self.a),[('depot','details',self.prices,'verified')])
        self.assertEqual(self.rows()['OPTIONALDEVICE',101]['price_quality'],'unverified')
    def test_shared_reference_and_matching_gun(self):
        r=self.service.reference('SHELL',201,1,4,3);self.assertEqual(r['name'],'Database fixture 201');self.assertEqual(r['shot']['speed'],999)
        self.assertEqual(r['context_shell']['damage'],50);self.assertNotIn('shot',self.service.reference('SHELL',201,1,999,3))
        self.assertEqual(self.service.fit(1,'OPTIONALDEVICE')['quality'],'historical_stock_observation')
        self.assertEqual(self.service.fit(1,'SHELL',4,3)['items'][201][0]['allowed'],True)
        self.assertIsNone(self.service.reference('OPTIONALDEVICE',101,image_resource='../unsafe').get('image'))
    def test_offline_and_account_fencing(self):
        self.db.active=None;reopened=PlayerDB(self.root);svc=InventoryData(reopened,self.cat,self.ref,self.g)
        s=svc.snapshot();self.assertFalse(s['live']);self.assertEqual(s['account'],('eu','a'));self.assertEqual(self.rows(s)['SHELL',201]['price_quality'],'saved')
        b=reopened.activate('eu','b','s');self.assertIsNone(svc.snapshot(('eu','a'),7))
        self.assertEqual(svc.snapshot(('eu','a'))['rows'],[])
        reopened.active=None;new=PlayerDB(self.root);svc=InventoryData(new,self.cat,self.ref,self.g)
        self.assertIsNone(svc.snapshot()['account']);self.assertEqual(svc.snapshot(('eu','a'))['account'],('eu','a'))
    def test_mismatch_does_not_invent_mounting(self):
        c=dict(self.c,intCD=99)
        self.db.write(self.a,self.db.revision(self.a),[('garage','configurations',[dict(inventory_id=7,vehicle=c)],'verified')])
        r=self.rows()['OPTIONALDEVICE',101];self.assertIsNone(r['mounted']);self.assertIsNone(r['total'])
