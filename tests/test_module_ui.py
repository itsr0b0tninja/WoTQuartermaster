"""Offscreen integration: real Qt widgets plus restart-bound local state."""
import os
import tempfile
import unittest
from pathlib import Path
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
try:
    from PySide6.QtWidgets import QApplication, QLabel
except ImportError:
    QApplication=None
from src.core.foundation import Paths,Settings,Tasks,Events
from src.core.diagnostics import Diagnostics
from src.core.health import Health
from src.core.modules import ModuleStore,Runtime,EXAMPLE,Package

@unittest.skipIf(QApplication is None,'PySide6 not installed')
class ModuleUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app=QApplication.instance() or QApplication([]);cls.app.setQuitOnLastWindowClosed(False)
    def setUp(self):
        t=tempfile.TemporaryDirectory();self.addCleanup(t.cleanup);self.paths=Paths(Path(t.name)/'alpha').prepare();self.log=Diagnostics(self.paths.root/'logs');self.addCleanup(self.log.close)
        self.tasks=Tasks(self.log);self.addCleanup(self.tasks.close)
    def window(self):
        from src.ui.window import Window
        settings=Settings(self.paths.root);settings.update(game_path=str(self.paths.root));events=Events(self.log)
        rt=Runtime(ModuleStore(self.paths.root),self.log,self.tasks,events,allow_third_party=settings.flag('third_party_modules'),safe=settings.flag('safe_modules')).load();self.addCleanup(rt.shutdown)
        w=Window(self.paths,settings,self.log,self.tasks,events,Health(self.log,self.tasks),rt);self.addCleanup(w.close);w.show_restored();self.app.processEvents();return w
    def finish(self,w):w.close();w.runtime.shutdown();self.app.processEvents()
    def test_example_install_activate_disable(self):
        w=self.window();w.navigate('Modules');self.assertEqual(w.module_list.count(),0);w.install_example();self.assertTrue(w.runtime.pending());self.assertNotIn('Example module',w.nav);self.assertEqual(w.module_list.count(),1);self.finish(w)
        w=self.window();w.navigate('Example module');self.assertIsInstance(w.module_widgets['Example module'],QLabel);self.assertIn('42',w.module_widgets['Example module'].text());w.navigate('Modules');w.module_list.setCurrentRow(0);self.assertIn('Loaded',w.module_list.item(0).text());w.module_mode.setCurrentText('Trace');self.assertEqual(self.log.component_mode('Module:example'),'Trace');w.toggle_module();self.assertTrue(w.runtime.active('example'));self.finish(w)
        w=self.window();self.assertNotIn('Example module',w.nav);self.assertEqual(w.runtime.status['example'],'Disabled');self.finish(w)
    def test_safe_mode_and_recovery(self):
        store=ModuleStore(self.paths.root);store.install(EXAMPLE,approved_digest=Package.parse(EXAMPLE).digest);Settings(self.paths.root).update(safe_modules='yes')
        w=self.window();w.navigate('Modules');self.assertIn('Safe mode',w.module_list.item(0).text());self.assertNotIn('Example module',w.nav);w.safe_modules.setChecked(False);self.finish(w)
        w=self.window();self.assertIn('Example module',w.nav);self.finish(w)
    def test_runtime_page_fault_does_not_break_navigation(self):
        store=ModuleStore(self.paths.root);store.install(EXAMPLE,approved_digest=Package.parse(EXAMPLE).digest);w=self.window()
        w.navigate('Example module');w.runtime.fault('example',RuntimeError('test failure'));w.refresh();self.assertNotIn('Example module',w.module_widgets);w.navigate('Overview');w.navigate('Modules');self.assertIn('Runtime failed',w.module_list.item(0).text());self.finish(w)

    def test_connector_manual_install_during_poll(self):
        from concurrent.futures import Future
        from unittest.mock import patch
        from PySide6.QtWidgets import QMessageBox
        w=self.window();w.timer.stop()
        if w.backup_job is not None:
            w.backup_job.result(timeout=30);w.refresh_backups()
        if w.update_job is not None:
            try:w.update_job.result(timeout=30)
            except Exception:pass
            w.refresh_updates()
        w.connector_region.setCurrentText('eu')
        poll=Future();install=Future()
        w.connector_job=poll;w.connector_next=float('inf')
        w.refresh_connector()
        self.assertTrue(w.connector_button.isEnabled())
        with patch.object(QMessageBox,'question',return_value=QMessageBox.StandardButton.Yes),patch.object(w.tasks,'submit',return_value=install) as submit:
            w.install_connector()
            self.assertFalse(w.connector_button.isEnabled())
            self.assertIsNotNone(w.connector_install_request)
            submit.assert_not_called()
            w.install_connector();submit.assert_not_called()
            poll.set_result({'state':'Polled'})
            w.refresh_connector()
            submit.assert_called_once()
            self.assertTrue(w.connector_job_install)
            self.assertIs(w.connector_job,install)
            install.set_result({})
            w.refresh_connector()
            self.assertFalse(w.connector_installing)
            self.assertTrue(w.connector_button.isEnabled())
            self.assertIn('Installed',w.connector_state['state'])
        w.backup_job=Future()
        w.refresh_connector()
        self.assertFalse(w.connector_button.isEnabled())
        w.backup_job=None
        self.finish(w)
