"""Native/offscreen UI regression through the real application window and workers."""
import os,tempfile,time,unittest,threading
from pathlib import Path
from unittest.mock import patch
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
try:
    from PySide6.QtWidgets import QApplication
    from PySide6.QtGui import QPalette
    from PySide6.QtCore import QTimer,QRect
except ImportError:QApplication=None
from src.core.foundation import Paths,Settings,Tasks,Events
from src.core.diagnostics import Diagnostics
from src.core.database import DataServices
from src.core.modules import ModuleStore,Runtime,make_package,Package
from src.core.health import Health
from src.core.playstyles import PROFILES
from src.core.suitability import rank
from test_suitability_hotfix import fixture_suitability

@unittest.skipIf(QApplication is None,'PySide6 not installed')
class PlaystylesUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app=QApplication.instance() or QApplication([]);cls.app.setQuitOnLastWindowClosed(False)
    def test_async_preference_and_cached_ranking(self):
        from src.ui.window import Window
        with tempfile.TemporaryDirectory() as folder:
            paths=Paths(Path(folder)/'portable').prepare();settings=Settings(paths.root);settings.update(safe_modules='no',update_checks='no',reference_auto='no',game_path=str(paths.root))
            log=Diagnostics(paths.root/'logs');tasks=Tasks(log);events=Events(log);rt=None;w=None;release=threading.Event();entered=threading.Event();timer=QTimer();ticks=[]
            try:
                store=ModuleStore(paths.root)
                for mid in ('garage','playstyles'):
                    source=(Path(__file__).resolve().parents[1]/'modules'/mid/(mid+'.py')).read_text(encoding='utf-8');raw=make_package(mid,mid.title(),source);p=Package.parse(raw);store.install(raw,approved_digest=p.digest,allow_third_party=True)
                rt=Runtime(store,log,tasks,events,allow_third_party=True);rt.settings=settings;rt.data=DataServices(paths.root,log)
                pack=Path(folder)/'synthetic.qmpack';fixture_suitability(pack,n=12);rt.data.catalogue.install(pack);db=rt.data.player;a=db.activate('eu','a'*24,'s');rt.data.playstyles.set(('eu','a'*24),'scout','passive_scout');rt.load()
                w=Window(paths,settings,log,tasks,events,Health(log,tasks),rt);w.show();self.app.processEvents();w.navigate('Playstyles');page=w.module_widgets['Playstyles']
                def wait(pred,seconds=25):
                    end=time.monotonic()+seconds
                    while time.monotonic()<end:
                        self.app.processEvents();time.sleep(.02)
                        if pred():return
                    self.fail('Playstyles state not reached: '+page.note.text()+' / '+page.selector.note.text())
                def choose(selector,primary,spec):
                    selector.commit(primary,spec)
                    wait(lambda:not selector.controller.busy and (selector.controller.state.get('choice') or {}).get('primary')==primary and (selector.controller.state.get('choice') or {}).get('specialisation')==spec)
                def slow(*args,**kw):
                    entered.set();release.wait(10);return rank(*args,**kw)
                timer.setInterval(50);timer.timeout.connect(lambda:ticks.append(time.monotonic()));timer.start()
                with patch('src.core.suitability.rank',side_effect=slow) as calculating:
                    wait(entered.is_set);w.navigate('Garage');self.assertTrue(w.pages['Garage'].isVisible());garage=w.module_widgets['Garage'];w.navigate('Overview')
                    choose(w.playstyle_selector,'mobile_fighter','flanker');w.navigate('Playstyles');release.set()
                    wait(lambda:page.token==(('eu','a'*24),'mobile_fighter') and page.data.get('vehicles') and page.table.rowCount()>0)
                    self.assertEqual(page.selector.primary.currentData(),'mobile_fighter');self.assertEqual(calculating.call_count,5)
                    self.assertEqual(page.table.styleSheet(),garage.stats.styleSheet())
                    for role in (QPalette.ColorRole.Base,QPalette.ColorRole.AlternateBase,QPalette.ColorRole.Text,QPalette.ColorRole.ButtonText,QPalette.ColorRole.Highlight):self.assertEqual(page.table.palette().color(role),garage.stats.palette().color(role))
                    hdr=page.table.horizontalHeader();im=hdr.grab().toImage();scale=im.devicePixelRatio();rect=QRect(0,0,page.table.columnWidth(0),hdr.height())
                    pixels=[im.pixelColor(int(x*scale),int(y*scale)) for x in range(3,rect.width()-3,4) for y in range(3,rect.height()-3,3) if int(x*scale)<im.width() and int(y*scale)<im.height()];self.assertGreater(len(pixels),10);self.assertGreater(sum(max(c.red(),c.green(),c.blue())<150 for c in pixels)/len(pixels),.7)
                    item=page.table.item(0,0);rows=page.data['vehicles'];choose(page.selector,'mobile_fighter','combat_scout');page.invalidate();page.invalidate();wait(lambda:page.job is None and not page.refresh_requested);self.assertIs(page.table.item(0,0),item);self.assertEqual(page.data['vehicles'],rows)
                    for primary,profile in PROFILES.items():
                        choose(page.selector,primary,next(iter(profile['specialisations'])));wait(lambda:page.token[1]==primary and bool(page.data.get('vehicles')));self.assertGreater(page.table.rowCount(),0)
                    self.assertEqual(calculating.call_count,5)
                self.assertGreater(len(ticks),5);self.assertLess(max(b-a for a,b in zip(ticks,ticks[1:])),1.5)
                self.assertTrue(rt.active('playstyles'));self.assertTrue(rt.active('garage'))
            finally:
                release.set();timer.stop()
                if w:
                    for page in w.module_widgets.values():
                        if hasattr(page,'timer'):page.timer.stop()
                    w.close();self.app.processEvents()
                if rt:rt.begin_shutdown()
                tasks.close()
                if rt:rt.shutdown()
                log.close()
