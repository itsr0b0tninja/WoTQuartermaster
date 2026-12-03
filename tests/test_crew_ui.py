import os,tempfile,time,unittest
from pathlib import Path
from src.core.foundation import Paths,Settings,Tasks,Events
from src.core.diagnostics import Diagnostics
from src.core.database import DataServices
from src.core.modules import Runtime,ModuleStore,Package,make_package
from test_crew import seed,Reference
try:
    from PySide6.QtWidgets import QApplication
    from PySide6.QtCore import Qt
except ImportError:QApplication=None
@unittest.skipIf(QApplication is None,'Qt unavailable')
class CrewUI(unittest.TestCase):
    def test_shared_view_profile_navigation_and_account_switch(self):
        app=QApplication.instance() or QApplication([]);app.setQuitOnLastWindowClosed(False)
        with tempfile.TemporaryDirectory() as tmp:
            root=Paths(Path(tmp)/'portable').prepare().root;log=Diagnostics(root/'logs');tasks=Tasks(log);events=Events(log);rt=None;pages=[]
            try:
                store=ModuleStore(root)
                for mid,name in (('crew','Crew'),('garage','Garage')):
                    raw=make_package(mid,name,(Path(__file__).resolve().parents[1]/'modules'/mid/(mid+'.py')).read_text(encoding='utf-8'))
                    store.install(raw,approved_digest=Package.parse(raw).digest,allow_third_party=True)
                rt=Runtime(store,log,tasks,events,allow_third_party=True);rt.settings=Settings(root);rt.data=DataServices(root,log);rt.data.crew.reconciler=Reference();db=rt.data.player;seed(db,db.activate('eu','a','s'))
                rt.load();crew=rt.page('Crew');garage=rt.page('Garage');pages=[crew,garage]
                for w in pages:w.resize(1150,760);w.show()
                def wait(pred):
                    until=time.monotonic()+15
                    while time.monotonic()<until:
                        app.processEvents();time.sleep(.025)
                        if pred():return
                    self.fail('Crew page did not reach expected state')
                wait(lambda:crew.snapshot and crew.roster.list.count()==2 and garage.inspected==7)
                self.assertEqual(crew.barracks.list.count(),1)
                crew.roster.list.setCurrentRow(0);wait(lambda:crew.roster.perks.rowCount()==9)
                self.assertEqual(crew.roster.perks.palette().base().color().name(),'#202429')
                wait(lambda:'Database recon' in crew.names.values())
                self.assertEqual([garage.tabs.tabText(i) for i in range(garage.tabs.count())],['Overview','Modules','Crew'])
                garage.tabs.setCurrentIndex(2);view=garage.crew_view
                wait(lambda:view.grid.rowCount()==3)
                self.assertEqual(view.rows,[11,None,None])
                opened=[];events.subscribe('crew_open_profile',lambda v:opened.append(v))
                view.grid.setCurrentCell(0,0);view.open.click();self.assertEqual(opened,[(('eu','a'),11)])
                crew.open_profile(('eu','a'),11);self.assertEqual(crew.roster.member,11)
                crew.open_perk('recon');wait(lambda:crew.ref_detail is not None);self.assertIn('Database recon',crew.ref_text.toPlainText())
                db.activate('eu','b','s');events.emit('core_account_changed',('eu','b'))
                wait(lambda:crew.account==('eu','b') and garage.account==('eu','b'))
                self.assertEqual(crew.roster.list.count(),0);self.assertEqual(view.grid.rowCount(),0)
                self.assertTrue(rt.active('crew'));self.assertTrue(rt.active('garage'))
            finally:
                for w in pages:w.hide();w.timer.stop()
                if rt:rt.begin_shutdown()
                tasks.close()
                if rt:rt.shutdown()
                log.close()
