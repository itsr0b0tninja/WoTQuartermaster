import unittest
from src.core.battle_performance import assessment, matches_mode, statistics


class PerformanceTests(unittest.TestCase):
    def test_modes(self):
        for mode in ('random_pvp', 'ai_or_mixed'):
            self.assertTrue(matches_mode({'mode': mode}))
        for mode in ('unknown', 'random_unverified', 'other_mode', 'conflict'):
            self.assertFalse(matches_mode({'mode': mode}))

    def test_paired(self):
        rows = [dict(metrics=dict(damage=d, received=r)) for d,r in [(10,0),(20,5),(80,None)]]
        self.assertEqual(statistics(rows)['trade'], dict(value=6, reporting=2, denominator=5))

    def test_comparison(self):
        rows = [dict(battle=str(i), date=i+1, mode=('random_pvp','ai_or_mixed')[i%2],
                     vehicle='1', primary='scout', metrics=dict(damage=100 if i<20 else 400,
                     radio=20, track=0, life=40, duration=80, spotted=2)) for i in range(40)]
        result = assessment(rows[::-1], '1', 'scout')
        self.assertEqual(result['usable_weight'], 90)
        self.assertAlmostEqual(result['index'], 10000/90)
        self.assertIsNone(assessment(rows[:-1], '1', 'scout')['index'])


class StoredHistoryTests(unittest.TestCase):
    def test_history_sizes(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from time import perf_counter
        from src.core.database import PlayerDB
        from src.core.playstyles import PlaystyleData
        from src.core.battle_performance import BattlePerformance
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root/'database').mkdir()
            player = PlayerDB(root)
            scope = player.activate('eu','a'*24,'fixture')
            service = BattlePerformance(player,PlaystyleData(root,player,None))
            def sample(i):
                data = dict(common=dict(arenaCreateTime=100000+i,duration=300,winnerTeam=1,arenaTypeID=3),
                            personal={'1':dict(typeCompDescr=42,lifeTime=150,damageDealt=100,damageAssistedRadio=40,
                                               damageAssistedTrack=20,spotted=2,team=1)},avatar={})
                observation = dict(digest='0'*64,quality='complete',data=data,mode='ai_or_mixed',observed_at=1)
                return dict(observations=[observation],latest=0,mode='ai_or_mixed',battle_schema=1,
                            playstyle=dict(primary='scout',profile_version=1))
            start = 0
            for size in (100,1000,10000,50000):
                for offset in range(start,size,1000):
                    player.add_battles(scope,[(str(i+1),sample(i)) for i in range(offset,min(offset+1000,size))])
                start = size
                t = perf_counter()
                result = service.snapshot(vehicle='42',primary='scout')
                cold = perf_counter()-t
                self.assertEqual(result['count'],size)
                self.assertEqual(result['assessment']['index'],100)
                self.assertEqual(result['stats']['win']['value'],1)
                t = perf_counter()
                self.assertIs(result, service.snapshot(vehicle='42',primary='scout'))
                warm = perf_counter()-t
                self.assertEqual(service.snapshot(mode='random_pvp')['count'],0)
                print(f'Performance history {size}: cold={cold:.3f}s warm={warm:.3f}s')
            obs = sample(50000)['observations'][0]
            obs.update(digest='1'*64,observed_at=2)
            obs['data']['personal']['1']['damageDealt']=300
            self.assertEqual(player.observe_battle(scope,'50000',obs),'revision')
            self.assertEqual(player.observe_battle(scope,'50000',obs),'duplicate')
            revised=service.snapshot(vehicle='42',primary='scout',period=10)
            self.assertEqual(revised['count'],10)
            self.assertEqual(revised['stats']['damage']['value'],120)
            self.assertEqual(revised['assessment']['count'],50000)
            player.activate('eu','b'*24,'other')
            self.assertEqual(service.snapshot()['count'],0)


class AssessmentBoundaries(unittest.TestCase):
    def test_coverage_threshold_and_all_profiles(self):
        from src.core.playstyles import PROFILES
        for style in PROFILES:
            rows = [dict(battle=str(i),date=i+1,vehicle='42',primary=style,mode='random_pvp',
                         metrics=dict(damage=50,radio=20,track=10,stun=40,kills=1,blocked=25,received=100,
                                      spotted=2,life=90,duration=100,shots=2,hits=1)) for i in range(40)]
            self.assertEqual(assessment(rows,'42',style)['index'],100)
            for r in rows[-6:]:
                r['metrics']['damage']=None
            index=assessment(rows,'42',style)
            self.assertIsNone(index['components']['damage']['contribution'])
            if style=='scout':
                self.assertEqual(index['usable_weight'],90)
                self.assertEqual(index['index'],100)
            else:self.assertIsNone(index['index'])
            rows[-6]['metrics']['damage']=50
            self.assertEqual(assessment(rows,'42',style)['usable_weight'],100)
            self.assertIsNone(assessment(rows,'42',style,'all'))
            self.assertIsNone(assessment(rows,'42','unclassified'))

    def test_ambiguous_personal_and_recorded_economy(self):
        from src.core.battle_performance import project
        data=dict(common=dict(winnerTeam=0,arenaCreateTime=10),personal={'3':dict(typeCompDescr=5,team=1,
                  credits=60,damageDealt=0,damageAssistedTrack=15)},avatar=dict(credits=90,freeXP=12))
        obs=dict(data=data,digest='a'*64,quality='partial')
        value=dict(observations=[obs],latest=0,mode='random_pvp')
        row=project('1',value)
        self.assertEqual(row['outcome'],'Draw')
        self.assertEqual(row['metrics']['combined_damage'],15)
        self.assertEqual(row['assistance_fields'],1)
        self.assertEqual(row['economy']['credits']['status'],'conflict')
        self.assertEqual(row['metrics']['economy.freeXP'],12)
        data['personal']['7']=dict(typeCompDescr=6,damageDealt=999)
        row=project('1',value)
        self.assertIsNone(row['vehicle'])
        self.assertIsNone(row['metrics']['damage'])
