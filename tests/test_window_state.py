"""Qt regression for persistent maximized and ordinary window state."""
import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
try:
    from PySide6.QtWidgets import QApplication
    from PySide6.QtCore import Qt
except ImportError:
    QApplication=None

from src.core.foundation import Paths,Settings,Tasks,Events
from src.core.diagnostics import Diagnostics
from src.core.health import Health

@unittest.skipIf(QApplication is None,'PySide6 not installed')
class WindowState(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app=QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        self.paths=Paths(Path(tmp.name)/'alpha').prepare()
        s=Settings(self.paths.root);s.update(game_path=str(self.paths.root))
        self.log=Diagnostics(self.paths.root/'logs');self.addCleanup(self.log.close)
        self.tasks=Tasks(self.log);self.addCleanup(self.tasks.close)

    def create_window(self):
        from src.ui.window import Window
        w=Window(self.paths,Settings(self.paths.root),self.log,self.tasks,Events(self.log),Health(self.log,self.tasks))
        self.addCleanup(w.close)
        w.show_restored();self.app.processEvents()
        return w

    def finish(self,w):
        w.close();self.app.processEvents()

    def test_maximized_and_normal_restart(self):
        w=self.create_window();self.assertFalse(w.isMaximized())
        w.showMaximized();self.app.processEvents();self.assertTrue(w.isMaximized())
        self.finish(w);self.assertTrue(Settings(self.paths.root).flag('maximized'))
        w=self.create_window();self.assertTrue(w.isMaximized())
        w.showNormal();self.app.processEvents();self.assertFalse(w.isMaximized())
        self.finish(w);self.assertFalse(Settings(self.paths.root).flag('maximized'))
        w=self.create_window();self.assertFalse(w.isMaximized());self.finish(w)

    def test_startup_does_not_suppress_native_maximization(self):
        w=self.create_window();self.assertFalse(w.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating));self.finish(w)

    @unittest.skipUnless(os.name=='nt' and os.environ.get('QT_QPA_PLATFORM','').lower()=='windows','Native Windows platform required')
    def test_native_maximized_and_normal_restart(self):
        import ctypes
        from ctypes import wintypes
        from PySide6.QtTest import QTest
        is_zoomed=ctypes.windll.user32.IsZoomed
        is_zoomed.argtypes=[wintypes.HWND];is_zoomed.restype=wintypes.BOOL
        def native(w):return bool(is_zoomed(int(w.winId())))
        w=self.create_window();w.showMaximized();QTest.qWait(500)
        self.assertTrue(native(w));self.finish(w)
        w=self.create_window();QTest.qWait(600)
        self.assertTrue(w.isMaximized());self.assertTrue(native(w));self.assertIs(w.native_maximized(),True)
        w.showNormal();QTest.qWait(300);self.assertFalse(native(w));self.finish(w)
        w=self.create_window();QTest.qWait(600);self.assertFalse(native(w));self.assertFalse(w.isMaximized());self.finish(w)

    def test_remember_window_disabled(self):
        Settings(self.paths.root).update(remember_window='no',maximized='yes')
        w=self.create_window();self.assertFalse(w.isMaximized());self.finish(w)

    def test_topmost_change_preserves_maximized_state(self):
        w=self.create_window();w.showMaximized();self.app.processEvents()
        w.settings.update(always_on_top='yes');w.apply_topmost();self.app.processEvents()
        self.assertTrue(w.isMaximized());self.finish(w)
