import unittest,tempfile
from pathlib import Path
from src.core.playstyles import PROFILES,GROUPS,ARTILLERY,choice,battle_intent,PlaystyleData
from src.core.suitability import ballistic,rank,signature,reachable
from src.core.database import PlayerDB
from src.core.foundation import Paths
from src.core.diagnostics import Diagnostics

class PlaystylesTests(unittest.TestCase):
    def test_weights(self):
        self.assertEqual(len(PROFILES),5);self.assertEqual(sum(len(v['specialisations']) for v in PROFILES.values()),10)
        for p in PROFILES.values():
            self.assertEqual(sum(p['performance'].values()),100)
            if p['weights']:self.assertEqual(sum(p['weights']),100)
        for g in (*GROUPS,ARTILLERY):self.assertEqual(sum(w for _,w in g),100)
        self.assertIsNone(battle_intent({'primary':'scout','profile_version':True}))
        with self.assertRaises(ValueError):choice('scout','flanker')
    def test_ballistics(self):
        r,t=ballistic(100,10,45);self.assertAlmostEqual(r,1000);self.assertGreater(t,4)
        self.assertIsNone(ballistic(10,10,45)[1])
    def test_ranking(self):
        v={i:dict(level=i,type='lighttank',nationID=1,isPremium=False,isSecret=False,isCollectible=False,userName=str(i)) for i in (1,2)}
        m=dict(chassis=1,engine=2,radio=3,fuelTank=4,turrets=[[5,6]])
        attrs={f:10 for g in GROUPS for f,w in g};attrs.update(bloomm=10,bloomh=10,bloomt=10)
        c=lambda x:dict(modules=m,attrs=dict(attrs,view=x),casemate=False,stock=True)
        rows,ref=rank(reachable(v,[(1,2)]),{1:[c(10)],2:[c(20)]},'scout')
        self.assertEqual(rows[0]['id'],2);self.assertEqual(len(rows),2)
        self.assertEqual(ref[(1,False,'view')],[10]);self.assertEqual(ref[(2,False,'view')],[20]);self.assertIsNone(signature({}))
    def test_account_preference(self):
        with tempfile.TemporaryDirectory() as d:
            root=Paths(Path(d)/'portable').prepare().root;db=PlayerDB(root);log=Diagnostics(root/'logs')
            try:
                a=db.activate('eu','a'*24,'one');service=PlaystyleData(root,db,log)
                self.assertIsNone(service.snapshot()['choice']);s=service.set(('eu','a'*24),'scout','passive_scout');self.assertTrue(s['battle_capture_ready'])
                db.activate('eu','b'*24,'two');self.assertIsNone(service.snapshot()['choice'])
                with self.assertRaises(ValueError):service.set(('eu','a'*24),'scout','active_scout')
                db.activate('eu','a'*24,'three');self.assertEqual(PlaystyleData(root,db,log).snapshot()['choice']['primary'],'scout')
            finally:log.close()

    def test_battle_intent_immutable(self):
        with tempfile.TemporaryDirectory() as d:
            root=Paths(Path(d)/'portable').prepare().root;db=PlayerDB(root)
            a=db.activate('eu','a'*24,'one')
            def obs(n):return dict(digest=str(n)*64,quality='complete',observed_at=n,mode='random_unverified',data={'personal':{}})
            scout=dict(primary='scout',profile_version=1)
            fire=dict(primary='fire_support',profile_version=1)
            self.assertEqual(db.observe_battle(a,'1',obs(1),intent=scout),'new')
            self.assertEqual(db.observe_battle(a,'1',obs(2),intent=fire),'revision')
            db.observe_battle(a,'2',obs(3));db.observe_battle(a,'2',obs(4),intent=fire)
            b=dict(db.battles(a))
            self.assertEqual(b['1']['playstyle'],scout);self.assertNotIn('playstyle',b['2'])
