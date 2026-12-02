import os,time,tempfile,unittest
from pathlib import Path
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
try:
    from PySide6.QtWidgets import QApplication,QTabWidget
    from PySide6.QtTest import QTest
except ImportError:QApplication=None
from src.core.foundation import Paths,Settings,Tasks,Events
from src.core.diagnostics import Diagnostics
from src.core.health import Health

@unittest.skipIf(QApplication is None,'PySide6 not installed')
class BackupUI(unittest.TestCase):
    def test_tab_style_and_initial_backup(self):
        from src.ui.window import Window,STYLE
        app=QApplication.instance() or QApplication([]);app.setQuitOnLastWindowClosed(False)
        with tempfile.TemporaryDirectory() as d:
            p=Paths(Path(d)/'alpha').prepare();settings=Settings(p.root);log=Diagnostics(p.root/'logs');tasks=Tasks(log)
            try:
                w=Window(p,settings,log,tasks,Events(log),Health(log,tasks))
                try:
                    w.show();w.navigate('Data Manager');tabs=w.data_tabs
                    self.assertEqual([tabs.tabText(i) for i in range(tabs.count())],['Databases','Backups','Diagnostics','Connector'])
                    for style in ('QTabBar::tab {background:#30363c;color:#e2e5e8','QTabBar::tab:selected {background:#46505b;color:#ffffff','QTabBar::tab:disabled'):
                        self.assertIn(style,STYLE)
                    tabs.setCurrentIndex(1);app.processEvents()
                    # Pixel samples inside each tab, away from labels and borders.
                    bar=tabs.tabBar();image=bar.grab().toImage()
                    for i in range(bar.count()):
                        r=bar.tabRect(i);c=image.pixelColor(r.left()+4,r.top()+4)
                        self.assertLess(max(c.red(),c.green(),c.blue()),150)
                    end=time.monotonic()+10
                    while time.monotonic()<end:
                        QTest.qWait(30);w.refresh()
                        if w.backup_scanned and w.backup_job is None:break
                    self.assertIn('Protected',w.backup_label.text())
                    self.assertEqual(len(w.backup_rows),1)
                finally:w.close()
            finally:tasks.close();log.close()
