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
