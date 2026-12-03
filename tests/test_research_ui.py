import tempfile,time,unittest
from pathlib import Path
from src.core.foundation import Paths,Settings,Tasks,Events
from src.core.diagnostics import Diagnostics
from src.core.database import DataServices
from src.core.modules import Runtime,ModuleStore,Package,make_package
from src.core.research import edge
try:
    from PySide6.QtWidgets import QApplication
except ImportError:QApplication=None

@unittest.skipIf(QApplication is None,'Qt unavailable')
class ResearchUI(unittest.TestCase):
    def test_page_garage_path_and_account_fence(self):
        app=QApplication.instance() or QApplication([]);app.setQuitOnLastWindowClosed(False)
        with tempfile.TemporaryDirectory() as tmp:
            root=Paths(Path(tmp)/'portable').prepare().root;log=Diagnostics(root/'logs');tasks=Tasks(log);events=Events(log);rt=None;pages=[]
            try:
                store=ModuleStore(root)
                for mid,name in (('garage','Garage'),('research','Research')):
                    raw=make_package(mid,name,(Path(__file__).resolve().parents[1]/'modules'/mid/(mid+'.py')).read_text(encoding='utf-8'))
                    store.install(raw,approved_digest=Package.parse(raw).digest,allow_third_party=True)
                rt=Runtime(store,log,tasks,events,allow_third_party=True);rt.settings=Settings(root);rt.data=DataServices(root,log)
                items={1:dict(id=1,category='vehicles',name='Test A',tier=2,quality='historical'),2:dict(id=2,category='vehicles',name='Test B',tier=3,price={'credits':500},quality='historical'),3:dict(id=3,category='vehicles',name='Test B',tier=4,price={'credits':600},quality='historical'),10:dict(id=10,category='guns',name='Test gun',price={'credits':100},quality='historical')}
                rt.data.research.reference=lambda cancel=None:(items,[edge(1,10,50,[],'historical'),edge(1,2,100,[10],'historical'),edge(1,3,200,[10],'historical')],{1:{10}})
                db=rt.data.player;a=db.activate('eu','a','s')
                db.write(a,db.revision(a),[('garage','inventory',[{'tank_id':1,'inventory_id':7,'combat_xp':100,'name':'Test A','tier':2,'nation_id':2}],'verified'),('garage','selected',{'tank_id':1,'inventory_id':7},'verified'),('research','unlocks',{'unlocked_item_ids':[1],'initial_unlocks':[1],'vehicle_xp':{'1':100}},'verified'),('finance','free_xp',75,'verified')])
                rt.load();page=rt.page('Research');garage=rt.page('Garage');pages=[page,garage]
                for w in pages:w.resize(1150,760);w.show()
                def wait(pred):
                    until=time.monotonic()+15
                    while time.monotonic()<until:
                        app.processEvents();time.sleep(.025)
                        if pred():return
                    self.fail('Research state not reached: '+str(rt.status))
                wait(lambda:page.s and page.vehicles.rowCount()==3 and garage.inspected==7)
                self.assertFalse(rt.settings.flag('include_free_xp'))
                self.assertEqual([garage.tabs.tabText(i) for i in range(garage.tabs.count())],['Overview','Modules','Research'])
                garage.tabs.setCurrentIndex(2);view=garage.inventory_views[0];wait(lambda:view.rows.rowCount()==3)
                self.assertEqual(view.compat.rowCount(),1)
                page.tabs.setCurrentIndex(2);page.target_box.setCurrentIndex(page.target_box.findData(2));page.calculate.click()
                wait(lambda:page.path_result is not None)
                self.assertEqual(page.path_result['target'],2);self.assertEqual(page.path_result['routes'][0]['outstanding_xp'],50)
                page.target_box.setCurrentIndex(page.target_box.findData(3));page.calculate.click();wait(lambda:page.path_result is not None)
                self.assertEqual(page.path_result['target'],3);self.assertEqual(page.path_result['routes'][0]['outstanding_xp'],150)
                rt.settings.update(include_free_xp='yes');events.emit('settings_changed',None)
                wait(lambda:page.s and page.s['include_free'])
                page.target_box.setCurrentIndex(page.target_box.findData(2));page.calculate.click();wait(lambda:page.path_result is not None)
                self.assertEqual(page.path_result['routes'][0]['free_xp_used'],50)
                self.assertEqual(page.path_result['routes'][0]['outstanding_xp'],0)
                self.assertTrue(Settings(root).flag('include_free_xp'))
                db.activate('eu','b','s');events.emit('core_account_changed',('eu','b'))
                wait(lambda:page.account==('eu','b') and garage.account==('eu','b'))
                self.assertIsNone(page.path_result);self.assertFalse(page.s['known']);self.assertTrue(rt.active('research'))
            finally:
                for w in pages:w.hide();w.timer.stop()
                if rt:rt.begin_shutdown()
                tasks.close()
                if rt:rt.shutdown()
                log.close()
