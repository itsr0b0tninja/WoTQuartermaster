import tempfile,time,unittest
from pathlib import Path
from src.core.foundation import Paths,Settings,Tasks,Events
from src.core.diagnostics import Diagnostics
from src.core.database import DataServices
from src.core.modules import Runtime,ModuleStore,Package,make_package
from test_inventory import seed,Reference
try:
    from PySide6.QtWidgets import QApplication
except ImportError:QApplication=None

@unittest.skipIf(QApplication is None,'Qt unavailable')
class InventoryUI(unittest.TestCase):
    def test_depot_and_optional_garage_views(self):
        app=QApplication.instance() or QApplication([]);app.setQuitOnLastWindowClosed(False)
        with tempfile.TemporaryDirectory() as tmp:
            root=Paths(Path(tmp)/'portable').prepare().root;log=Diagnostics(root/'logs');tasks=Tasks(log);events=Events(log);rt=None;pages=[]
            try:
                store=ModuleStore(root)
                for mid,name in (('crew','Crew'),('garage','Garage'),('inventory','Inventory')):
                    raw=make_package(mid,name,(Path(__file__).resolve().parents[1]/'modules'/mid/(mid+'.py')).read_text(encoding='utf-8'))
                    store.install(raw,approved_digest=Package.parse(raw).digest,allow_third_party=True)
                rt=Runtime(store,log,tasks,events,allow_third_party=True);rt.settings=Settings(root);rt.data=DataServices(root,log)
                ref=Reference();rt.data.inventory.reconciler=ref;rt.data.garage.reconciler=ref;db=rt.data.player;seed(db,db.activate('eu','a','s'))
                rt.load();depot=rt.page('Depot');garage=rt.page('Garage');pages=[depot,garage]
                for w in pages:w.resize(1150,760);w.show()
                def wait(pred):
                    until=time.monotonic()+12
                    while time.monotonic()<until:
                        app.processEvents();time.sleep(.025)
                        if pred():return
                    self.fail('Inventory view did not reach expected state: '+str(rt.status))
                wait(lambda:depot.snapshot and depot.grid.rowCount()>5 and garage.inspected==7)
                self.assertEqual([garage.tabs.tabText(i) for i in range(garage.tabs.count())],['Overview','Modules','Crew','Equipment','Ammunition','Consumables'])
                depot.category.setCurrentText('Equipment');self.assertEqual(depot.grid.rowCount(),1)
                depot.grid.setCurrentCell(0,0);wait(lambda:depot.detail.ref is not None);self.assertIn('Database effect',depot.detail.text.toPlainText())
                depot.search.setText('no such item');self.assertEqual(depot.grid.rowCount(),0);depot.search.clear()
                for tab,view,n in ((3,garage.inventory_views[0],2),(4,garage.inventory_views[1],1),(5,garage.inventory_views[2],3)):
                    garage.tabs.setCurrentIndex(tab);wait(lambda:view.grid.rowCount()==n)
                    self.assertIn('Live account',view.note.text())
                garage.tabs.setCurrentIndex(4);view=garage.inventory_views[1];view.grid.setCurrentCell(0,0);wait(lambda:view.detail.ref is not None)
                self.assertIn('999',view.detail.text.toPlainText());self.assertIn('80 credits',view.summary.text())
                db.activate('eu','b','s');events.emit('core_account_changed',('eu','b'))
                wait(lambda:depot.account==('eu','b') and garage.account==('eu','b'))
                self.assertEqual(depot.grid.rowCount(),0);self.assertEqual(view.grid.rowCount(),0);self.assertTrue(rt.active('inventory'))
            finally:
                for w in pages:w.hide();w.timer.stop()
                if rt:rt.begin_shutdown()
                tasks.close()
                if rt:rt.shutdown()
                log.close()
