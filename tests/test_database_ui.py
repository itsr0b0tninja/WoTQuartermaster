"""Qt tests for asynchronous Data Manager workflow using generated fixtures."""
import os,time,tempfile,unittest
from pathlib import Path
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
try:
    from PySide6.QtWidgets import QApplication
    from PySide6.QtTest import QTest
except ImportError:QApplication=None
from src.core.foundation import Paths,Settings,Tasks,Events
from src.core.diagnostics import Diagnostics
from src.core.health import Health
from src.core.modules import Runtime,ModuleStore,EXAMPLE,Package
from test_database import fixture

@unittest.skipIf(QApplication is None,'PySide6 not installed')
class DatabaseUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app=QApplication.instance() or QApplication([]);cls.app.setQuitOnLastWindowClosed(False)
    def setUp(self):
        t=tempfile.TemporaryDirectory();self.addCleanup(t.cleanup);self.paths=Paths(Path(t.name)/'alpha').prepare()
        self.log=Diagnostics(self.paths.root/'logs');self.addCleanup(self.log.close);self.tasks=Tasks(self.log);self.addCleanup(self.tasks.close)
        self.settings=Settings(self.paths.root);self.settings.update(game_path=str(self.paths.root));self.events=Events(self.log)
    def make_window(self):
        from src.ui.window import Window
        w=Window(self.paths,self.settings,self.log,self.tasks,self.events,Health(self.log,self.tasks));self.addCleanup(w.close);w.show_restored();self.app.processEvents();self.wait_job(w);return w
    def wait_job(self,w):
        deadline=time.monotonic()+10
        while w.db_job is not None and time.monotonic()<deadline:
            QTest.qWait(20);w.refresh_database()
        self.assertIsNone(w.db_job)
    def test_import_check_reopen_and_diagnostics(self):
        w=self.make_window();w.navigate('Data Manager');self.assertIn('Stored accounts: 0',w.player_label.text());self.assertIn('No reference pack',w.catalogue_label.text())
        p=self.paths.root/'fixture.qmpack';fixture(p);w.db_start('Import QMPACK',lambda cancel:w.data.install(p,cancel));self.wait_job(w);self.assertIn('Revision test',w.catalogue_label.text())
        w.db_start('Check player database',w.data.check_player);self.wait_job(w);self.assertIn('Verified',w.player_label.text());w.db_start('Validate catalogue',w.data.verify);self.wait_job(w);self.assertIn('complete',w.db_status.text())
        w.navigate('Overview');self.assertIn('Offline candidate',w.db_health.text());w.close();w=self.make_window();self.assertIn('Revision test',w.catalogue_label.text());self.assertIn('Stored accounts: 0',w.player_label.text())
    def test_reference_scan_waits_for_health_and_keeps_navigation(self):
        import threading
        from unittest.mock import patch
        from src.ui.window import Window
        p=self.paths.root/'fixture.qmpack';fixture(p)
        from src.core.qmpack import Catalogue
        Catalogue(self.paths.root).install(p)
        started=threading.Event();release=threading.Event()
        def slow(*args,**kwargs):
            started.set();release.wait(5)
            return {'kind':'reference-maintenance','status':'Test completed'}
        w=Window(self.paths,self.settings,self.log,self.tasks,self.events,Health(self.log,self.tasks),update_health_pending=True)
        self.addCleanup(w.close)
        with patch.object(w.data.reference,'check',side_effect=slow) as scan:
            try:
                self.wait_job(w);w.refresh_reference()
                scan.assert_not_called()
                deadline=time.monotonic()+10
                while not w.backup_scanned or w.backup_job is not None:
                    self.assertLess(time.monotonic(),deadline);QTest.qWait(20);w.refresh_backups()
                w.update_health_pending=False;w.refresh_reference()
                self.assertTrue(started.wait(3));self.assertIsNotNone(w.db_job)
                for name in ('Overview','Settings','Data Manager','Updates'):
                    self.assertTrue(w.nav[name].isEnabled());w.nav[name].click()
                    self.assertIs(w.stack.currentWidget(),w.pages[name])
            finally:release.set()
            self.wait_job(w)
    def test_core_module_service(self):
        w=self.make_window();store=w.runtime.store;store.install(EXAMPLE,approved_digest=Package.parse(EXAMPLE).digest);w.close();w=self.make_window();self.assertTrue(w.runtime.active('example'))
        self.assertEqual(w.runtime.call('example','core_data_status')['player']['accounts'],0);self.assertIsNone(w.runtime.call('example','core_data_player','garage','tank'))
