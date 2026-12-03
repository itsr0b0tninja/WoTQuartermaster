"""Crew observations and reference lookup regressions (synthetic, no player data)."""
import tempfile,threading,unittest
from pathlib import Path
from src.core.database import PlayerDB
from src.core.foundation import Paths
from src.core.crew import CrewData,perk_slots
from src.core.garage import GarageData
from test_garage import Catalogue,config,inventory

def member(cid=11,inv=7,slot=0):
    return dict(invID=cid,fullUserName='Fixture '+str(cid),nationID=0,role='commander',combinedRoles=['commander','radioman'],vehicleInvID=inv,vehicleSlotIdx=slot,isInTank=inv>0,isDismissed=False,roleLevel=100,skills=[{'name':'recon','level':100}],freeSkillsNames=['recon'],selectedFreeSkillsCount=1,newFreeSkillsCount=0,maxSkillsCount=5,newSkillsCount=[1,64],bonusSlotsLevels=[100,20,None],newBonusSkillsCountByRole={'radioman':1},bonus_skills={'radioman':[{'name':'fixture_bonus','level':100},None,None]},currentVehicleSkillsEfficiency=.85,free_crew_xp=123,next_skill_xp_cost=456,native_vehicle_id=1)
class Reference:
    def __init__(self):self.calls=[];self.generation=1
    def status(self):return {'generation':self.generation}
    def lookup(self,name,keys,limit=1000):
        self.calls.append((name,keys))
        return [{'identity':k} for k in ('recon','fixture_bonus','any','commander')]
    def read(self,category,key,limit=20):
        self.calls.append((category,key))
        return {'quality':'historical_unverified','records':[{'data':{'name':key,'definition':{'isGroupSkill':False},'roles':['commander'],'presentation':{'display_name':'Database '+key,'description':'Reference text '+str(self.generation)},'params':{'native_effect':10}}}]} if key in ('recon','fixture_bonus') else {'quality':'not_present','records':[]}
def seed(db,a):
    c=config();c['crew_slots']=[{'slot':0,'crew_id':11},{'slot':1,'crew_id':None},{'slot':2,'crew_id':99}]
    db.write(a,db.revision(a),[('garage','inventory',[inventory()],'verified'),('garage','configurations',[{'inventory_id':7,'vehicle':c}],'verified'),('garage','selected',{'inventory_id':7,'tank_id':1},'verified'),('crew','roster',{'11':member(),'12':member(12,-1,-1),'13':dict(member(13),isDismissed=True)},'verified'),('finance','crew_training_costs',{'tankmanCost':{'credits':20000}},'verified')])
class CrewTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup);self.root=Paths(Path(tmp.name)/'portable').prepare().root
        self.db=PlayerDB(self.root);self.a=self.db.activate('eu','a','s');seed(self.db,self.a)
        self.ref=Reference();self.cat=Catalogue();self.service=CrewData(self.db,self.cat,self.ref,GarageData(self.root,self.db,self.cat,self.ref))
    def test_primary_and_bonus_slots_and_efficiency(self):
        m=member();p=perk_slots(m);primary=[r for r in p if r['kind']=='Primary'];bonus=[r for r in p if r['kind']=='Bonus']
        self.assertEqual(len(primary),6);self.assertTrue(primary[0]['free']);self.assertEqual(primary[1]['level'],64);self.assertEqual(primary[1]['status'],'Available to select')
        self.assertEqual([r['status'] for r in bonus],['Trained','Available to select','Locked'])
        self.assertEqual(bonus[1]['level'],20);self.assertEqual(self.service.snapshot()['members'][0]['efficiency'],85)
        m['bonusSlotsLevels']=None;m['bonus_skills']=None
        self.assertEqual(perk_slots(m)[-1]['status'],'Slots unknown')
    def test_same_members_shared_between_views_and_empty_conflict(self):
        a=self.service.snapshot();v=self.service.snapshot(('eu','a'),7)
        self.assertEqual(v['members'],[a['members'][0]])
        self.assertEqual([x['status'] for x in v['slots'][7]],['Assigned','Empty','Unavailable / conflict'])
        self.assertEqual(a['members'][1]['assignment'],'Barracks');self.assertEqual(a['costs']['tankmanCost']['credits'],20000)
        self.assertTrue(a['members'][0]['assignment_verified'])
    def test_offline_restart_and_account_fence(self):
        self.db.active=None
        self.assertFalse(self.service.snapshot()['live'])
        b=self.db.activate('eu','b','s');self.assertIsNone(self.service.snapshot(('eu','a'),7));self.assertEqual(self.service.snapshot(('eu','a'))['members'],[])
        reopened=PlayerDB(self.root);r=CrewData(reopened,self.cat,self.ref,GarageData(self.root,reopened,self.cat,self.ref))
        self.assertIsNone(r.snapshot()['account']);self.assertEqual(r.snapshot(('eu','a'))['members'][0]['id'],11)
    def test_partial_assignment_not_verified(self):
        self.db.write(self.a,self.db.revision(self.a),[('crew','roster',{'11':member()},'stale'),('crew','roster.partial',{'11':member()},'unverified')])
        s=self.service.snapshot();self.assertEqual(s['roster_quality'],'unverified');self.assertFalse(s['members'][0]['assignment_verified'])
    def test_perks_from_reference_not_embedded(self):
        self.assertEqual(self.service.reference()['keys'],['fixture_bonus','recon'])
        self.assertEqual(self.service.reference(['recon'])['names']['recon'],'Database recon')
        self.assertEqual(self.service.reference('recon',False)['description'],'Reference text 1')
        self.ref.generation+=1;self.assertEqual(self.service.reference('recon',False)['description'],'Reference text 2')
        self.assertEqual(self.service.reference('unknown',False)['quality'],'missing')
