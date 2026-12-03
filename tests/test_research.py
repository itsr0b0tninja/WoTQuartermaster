import unittest
from src.core.research import edge,projection,plans_for

class ResearchTests(unittest.TestCase):
    def setUp(self):
        self.items={i:dict(id=i,category='vehicles' if i in (1,2,3,4) else 'guns',name=str(i),price={'credits':100},quality='historical') for i in (1,2,3,4,10)}
        self.graph=(self.items,[edge(1,10,100,[],'historical'),edge(1,2,200,[10],'historical'),edge(1,3,300,[10],'historical'),edge(2,4,400,[10],'historical'),edge(3,4,500,[10],'historical')],{})
    def snapshot(self):
        def r(v):return dict(value=v,quality='verified',revision=1)
        return dict(account=('eu','a'),accounts=[('eu','a')],revision=1,live=True,records={
            'inventory':r([{'tank_id':1,'inventory_id':11,'combat_xp':150}]),
            'research/unlocks':r({'unlocked_item_ids':[1],'initial_unlocks':[1],'vehicle_xp':{'1':150}}),
            'finance/free_xp':r(200),'depot/stock':r({'GUN':{'10':1}})})
    def test_routes_and_shared_prerequisites(self):
        p=projection(self.snapshot(),self.graph,True);v=plans_for(p,4)
        self.assertEqual(len(v['routes']),2);a=v['routes'][0]
        self.assertEqual([e['target'] for e in a['steps']],[10,2,4])
        self.assertEqual(a['raw_xp'],700);self.assertEqual(a['remaining_xp'],550);self.assertEqual(a['free_xp_used'],200);self.assertEqual(a['outstanding_xp'],350)
        self.assertEqual(a['purchases'],[2,4]);self.assertEqual(a['purchase_prices'],{'credits':200})
    def test_no_free_xp_and_missing_prerequisite(self):
        p=projection(self.snapshot(),self.graph,False)
        self.assertEqual(plans_for(p,4)['routes'][0]['free_xp_used'],0)
        p['edges']=[e for e in p['edges'] if e['target']!=10]
        self.assertEqual(plans_for(p,4)['routes'],[])
    def test_unverified_unlocks_not_affordable(self):
        s=self.snapshot();s['records']['research/unlocks']['quality']='stale'
        p=projection(s,self.graph,True)
        self.assertFalse(p['known']);self.assertEqual(plans_for(p,4)['routes'],[])
    def test_native_discount_and_source_identity(self):
        s=self.snapshot();s['records']['research/owned_paths']={'quality':'verified','value':{'owned_vehicle_paths':{'11':{'vehicle_id':1,'combat_xp':150,'edges':[{'target_id':2,'xp_raw':200,'prerequisite_ids':[],'target':{'blueprint_adjusted_xp':100,'buy':{'credits':80}}}]}}}}
        p=projection(s,self.graph,False);e=next(e for e in p['edges'] if e['target']==2)
        self.assertEqual(e['adjusted_xp'],100);self.assertEqual(e['outstanding_xp'],0);self.assertEqual(e['purchase_price'],{'credits':80})
        self.assertTrue(p['items'][10]['owned'])
    def test_stock_default_grant_and_shared_free_xp(self):
        p=projection(self.snapshot(),self.graph,True)
        p['items'][2]['automatic_defaults']=[11]
        for e in p['edges']:
            if e['source']==2 and e['target']==4:e['requires'].append(11)
        routes=plans_for(p,4)['routes']
        self.assertEqual(len(routes),2)
        self.assertNotIn(11,[e['target'] for e in routes[0]['steps']])
        self.assertNotIn(11,p['unlocked'])
    def test_cycle_and_unknown(self):
        p=projection(self.snapshot(),self.graph,True);p['edges']=[edge(2,3,1,[],'historical'),edge(3,2,1,[],'historical')]
        for e in p['edges']:e['effective_xp']=e['xp']
        self.assertEqual(plans_for(p,2)['routes'],[])
        self.assertIsNone(edge(1,2,20,[None],'historical'))
