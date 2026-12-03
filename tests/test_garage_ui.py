"""Exercise the official independently installable Garage against the real runtime and Qt."""
import os,tempfile,time,unittest,threading
from pathlib import Path
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
try:
    from PySide6.QtWidgets import QApplication
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QPalette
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
                a=db.activate('eu','a','s');c=config();d=config(8,17);d['userName']='Other Tank';d['isPremium']=True;d['type']='heavyTank';other=inventory(8,17,'Other Tank');other.update(tier=10,combat_xp=1000,nation_id=2);db.write(a,db.revision(a),[('garage','inventory',[inventory(),other],'verified'),('garage','configurations',[{'inventory_id':7,'vehicle':c},{'inventory_id':8,'vehicle':d}],'verified'),('garage','selected',{'inventory_id':7,'tank_id':1},'verified'),('garage','performance.7',performance(c),'verified')])
                rt.load();page=rt.page('Garage');page.show()
                def wait(pred):
                    end=time.monotonic()+10
                    while time.monotonic()<end:
                        self.app.processEvents();time.sleep(.025)
                        if pred():return
                    self.fail('Garage page did not reach expected state')
                wait(lambda:page.detail is not None and page.inspected==7)
                self.assertEqual([page.tabs.tabText(i) for i in range(page.tabs.count())],['Overview','Modules']);self.assertGreater(page.stats.rowCount(),20);self.assertEqual(page.modules.rowCount(),6);self.assertEqual(page.vehicles.count(),2)
                # Use the actual application stylesheet and check the rendered native cells.
                from src.ui.window import STYLE
                page.setStyleSheet(STYLE);page.resize(1250,800);self.app.processEvents()
                for table in (page.stats,page.modules):
                    page.tabs.setCurrentIndex(0 if table is page.stats else 1);self.app.processEvents()
                    table.clearSelection();self.app.processEvents()
                    self.assertEqual(table.palette().color(QPalette.ColorRole.Base).name(),'#202429')
                    self.assertEqual(table.palette().color(QPalette.ColorRole.AlternateBase).name(),'#2b3036')
                    self.assertEqual(table.palette().color(QPalette.ColorRole.Text).name(),'#e2e5e8')
                    def dark_region(widget,rect):
                        im=widget.grab().toImage();scale=im.devicePixelRatio()
                        pixels=[im.pixelColor(int(x*scale),int(y*scale)) for x in range(rect.left()+3,rect.right()-2,4) for y in range(rect.top()+3,rect.bottom()-2,3) if 0<=int(x*scale)<im.width() and 0<=int(y*scale)<im.height()]
                        self.assertGreater(len(pixels),10)
                        self.assertGreater(sum(max(c.red(),c.green(),c.blue())<150 for c in pixels)/len(pixels),0.7)
                    for i in range(2):dark_region(table.viewport(),table.visualItemRect(table.item(i,0)))
                    from PySide6.QtCore import QRect
                    dark_region(table.horizontalHeader(),QRect(0,0,table.columnWidth(0),table.horizontalHeader().height()))
                page.tabs.setCurrentIndex(0)
                def order():
                    return [page.vehicles.item(i).data(Qt.ItemDataRole.UserRole) for i in range(page.vehicles.count())]
                for sort,ascending in (('Tier',[7,8]),('Nation',[8,7]),('Vehicle class',[8,7]),('Combat XP',[7,8]),('Premium status',[7,8])):
                    page.sort_by.setCurrentText(sort);page.sort_order.setCurrentText('Ascending')
                    self.assertEqual(order(),ascending);self.assertEqual(page.inspected,7)
                    page.sort_order.setCurrentText('Descending');self.assertEqual(order(),ascending[::-1]);self.assertEqual(page.inspected,7)
                page.sort_by.setCurrentText('Vehicle name');page.sort_order.setCurrentText('Ascending')
                self.assertEqual(order(),[8,7])
                # Immediate heading, then cached return with no new read.
                page.search.setText('Other');self.assertEqual(page.vehicles.count(),1);page.vehicles.setCurrentRow(0);self.assertIn('Other Tank',page.title.text());wait(lambda:page.detail is not None and page.inspected==8);self.assertFalse(settings.flag('follow_vehicle'))
                page.search.clear()
                page.vehicles.setCurrentRow(order().index(7));self.assertEqual(page.inspected,7);self.assertIsNotNone(page.detail);self.assertEqual(page.detail['vehicle']['inventory_id'],7)
                self.assertIn(7,page.detail_cache);self.assertIn(8,page.detail_cache)
                # An unchanged detail must retain its existing table items, not rebuild them.
                item=page.stats.item(0,0);page.render_detail(page.detail);self.assertIs(page.stats.item(0,0),item)
                # Force an outstanding old read and switch before it finishes.
                page.detail_cache.clear();page.select(8);page.selection_started-=1
                entered=threading.Event();release=threading.Event();original=rt.data.garage.detail
                def slow(inv,account):
                    if inv==8:entered.set();release.wait(5)
                    return original(inv,account)
                rt.data.garage.detail=slow
                try:
                    page.request_detail();self.assertTrue(entered.wait(3))
                    page.select(7);self.assertIn('Test Tank',page.title.text());page.selection_started-=1;page.request_detail()
                    wait(lambda:page.inspected==7 and page.detail is not None);self.assertEqual(page.detail['vehicle']['inventory_id'],7)
                    release.set();wait(lambda:not page.detail_jobs);self.assertEqual(page.detail['vehicle']['inventory_id'],7)
                finally:release.set();rt.data.garage.detail=original
                # Change a mounted gun: old cache must not be reused.
                c['modules']['gun']['intCD']=999;db.write(a,db.revision(a),[('garage','configurations',[{'inventory_id':7,'vehicle':c},{'inventory_id':8,'vehicle':d}],'verified')])
                wait(lambda:page.detail is not None and page.detail['vehicle']['configuration']['modules']['gun']['intCD']==999)
                self.assertEqual(page.detail['vehicle']['performance_quality'],'missing')
                page.follow.setChecked(True);wait(lambda:page.inspected==7 and page.detail is not None);self.assertTrue(settings.flag('follow_vehicle'))
                b=db.activate('eu','b','s');db.write(b,db.revision(b),[('garage','inventory',[],'verified')]);events.emit('core_account_changed',('eu','b'));wait(lambda:page.account==('eu','b'));self.assertEqual(page.vehicles.count(),0);self.assertIsNone(page.detail);self.assertEqual(page.detail_cache,{})
                self.assertTrue(rt.active('garage'))
            finally:
                if page:page.hide();page.timer.stop()
                if rt:rt.begin_shutdown()
                tasks.close()
                if rt:rt.shutdown()
                log.close()
