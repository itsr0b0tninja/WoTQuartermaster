import tempfile
import time
import unittest
from pathlib import Path

from PySide6.QtWidgets import QApplication
from src.core.database import DataServices
from src.core.diagnostics import Diagnostics
from src.core.foundation import Events, Paths, Settings, Tasks
from src.core.modules import ModuleStore, Package, Runtime, make_package


class PerformanceUI(unittest.TestCase):
    def test_history_filters_detail_and_garage(self):
        app = QApplication.instance() or QApplication([])
        app.setQuitOnLastWindowClosed(False)
        with tempfile.TemporaryDirectory() as tmp:
            root = Paths(Path(tmp)/'portable').prepare().root
            log = Diagnostics(root/'logs')
            tasks = Tasks(log)
            store = ModuleStore(root)
            for mid in ('garage','battle_performance'):
                path = Path(__file__).resolve().parents[1]/'modules'/mid/(mid+'.py')
                raw = make_package(mid,mid,path.read_text(encoding='utf-8'))
                store.install(raw,approved_digest=Package.parse(raw).digest,allow_third_party=True)
            rt = Runtime(store,log,tasks,Events(log),allow_third_party=True)
            rt.settings = Settings(root)
            rt.data = DataServices(root,log)
            db = rt.data.player
            scope = db.activate('eu','a'*24,'session')
            data = dict(common=dict(arenaCreateTime=10,duration=100),personal={'8':dict(typeCompDescr=42,damageDealt=150)},avatar={})
            obs = dict(digest='1'*64,data=data,quality='partial',observed_at=1,mode='ai_or_mixed')
            db.observe_battle(scope,'201',obs)
            rt.load()
            page = rt.page('Performance')
            garage = rt.page('Garage')
            try:
                page.show()
                def wait(predicate):
                    stop = time.monotonic()+12
                    while time.monotonic()<stop:
                        app.processEvents()
                        if predicate():return
                        time.sleep(.02)
                    self.fail(f'Performance page timeout {rt.status}')
                wait(lambda:len(page.rows)==1)
                self.assertEqual(page.tabs.count(),6)
                page.tabs.setCurrentIndex(1)
                page.tables[1].selectRow(0)
                self.assertIn('damageDealt',page.detail.toPlainText())
                self.assertIn('Performance',[garage.tabs.tabText(i) for i in range(garage.tabs.count())])
                page.controls[0].setCurrentIndex(page.controls[0].findData('random_pvp'))
                wait(lambda:not page.rows)
                self.assertTrue(rt.active('battle_performance'))
                self.assertEqual(rt.data.battle_performance.snapshot()['saved_filters'][0],'random_pvp')
            finally:
                page.timer.stop()
                garage.timer.stop()
                page.hide()
                garage.hide()
                rt.begin_shutdown()
                tasks.close()
                rt.shutdown()
                log.close()
