"""Exercise the official independently installable Garage against the real runtime and Qt."""
import os,tempfile,time,unittest
from pathlib import Path
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
try:
    from PySide6.QtWidgets import QApplication
except ImportError:QApplication=None
from src.core.foundation import Paths,Settings,Tasks,Events
from src.core.diagnostics import Diagnostics
from src.core.database import DataServices
from src.core.modules import ModuleStore,Runtime,make_package
from test_garage import config,inventory,performance,Reconciler

@unittest.skipIf(QApplication is None,'PySide6 not installed')
class GarageUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app=QApplication.instance() or QApplication([]);cls.app.setQuitOnLastWindowClosed(False)
    def test_garage_module_real_page_and_selection(self):
        with tempfile.TemporaryDirectory() as folder:
            paths=Paths(Path(folder)/'portable').prepare();settings=Settings(paths.root);log=Diagnostics(paths.root/'logs');tasks=Tasks(log);events=Events(log)
            rt=None;page=None
            try:
                store=ModuleStore(paths.root);raw=make_package('garage','Garage',(Path(__file__).resolve().parents[1]/'modules'/'garage'/'garage.py').read_text(encoding='utf-8'))
                from src.core.modules import Package
                p=Package.parse(raw);store.install(raw,approved_digest=p.digest,allow_third_party=True)
                rt=Runtime(store,log,tasks,events,allow_third_party=True);rt.settings=settings;rt.data=DataServices(paths.root,log);rt.data.garage.reconciler=Reconciler();db=rt.data.player
                a=db.activate('eu','a','s');c=config();d=config(8,17);d['userName']='Other Tank';db.write(a,db.revision(a),[('garage','inventory',[inventory(),inventory(8,17,'Other Tank')],'verified'),('garage','configurations',[{'inventory_id':7,'vehicle':c},{'inventory_id':8,'vehicle':d}],'verified'),('garage','selected',{'inventory_id':7,'tank_id':1},'verified'),('garage','performance.7',performance(c),'verified')])
                rt.load();page=rt.page('Garage');page.show()
                def wait(pred):
                    end=time.monotonic()+10
                    while time.monotonic()<end:
                        self.app.processEvents();time.sleep(.025)
                        if pred():return
                    self.fail('Garage page did not reach expected state')
                wait(lambda:page.detail is not None and page.inspected==7)
                self.assertEqual([page.tabs.tabText(i) for i in range(page.tabs.count())],['Overview','Modules']);self.assertGreater(page.stats.rowCount(),20);self.assertEqual(page.modules.rowCount(),6);self.assertEqual(page.vehicles.count(),2)
                page.search.setText('Other');self.assertEqual(page.vehicles.count(),1);page.vehicles.setCurrentRow(0);wait(lambda:page.detail is not None and page.inspected==8);self.assertFalse(settings.flag('follow_vehicle'))
                page.search.clear();page.follow.setChecked(True);wait(lambda:page.inspected==7 and page.detail is not None);self.assertTrue(settings.flag('follow_vehicle'))
                b=db.activate('eu','b','s');db.write(b,db.revision(b),[('garage','inventory',[],'verified')]);events.emit('core_account_changed',('eu','b'));wait(lambda:page.account==('eu','b'));self.assertEqual(page.vehicles.count(),0);self.assertIsNone(page.detail)
                self.assertTrue(rt.active('garage'))
            finally:
                if page:page.hide();page.timer.stop()
                if rt:rt.begin_shutdown()
                tasks.close()
                if rt:rt.shutdown()
                log.close()
