from __future__ import annotations
import argparse
from pathlib import Path
import sys
from .core.foundation import Paths,Settings,Tasks,Events,default_root,atomic_text
from .core.diagnostics import Diagnostics
from .core.health import Health


def main(argv=None):
    from PySide6.QtWidgets import QApplication,QMessageBox
    from PySide6.QtCore import QLockFile,QTimer
    from .ui.window import Window
    parser=argparse.ArgumentParser(); parser.add_argument('--root',type=Path,default=default_root()); parser.add_argument('--smoke-test',action='store_true',help='Launch and close for isolated build verification'); args=parser.parse_args(argv)
    if args.smoke_test and (args.root.exists() or '--root' not in (argv if argv is not None else sys.argv[1:])):return 2
    app=QApplication([]); app.setApplicationName('WoTQuartermaster Alpha')
    root=args.root.resolve(); root.mkdir(parents=True,exist_ok=True)
    if (root/'.instance.lock').is_symlink():return 2
    lock=QLockFile(str(root/'.instance.lock'))
    if not lock.tryLock(0): QMessageBox.information(None,'WoTQuartermaster','This installation is already running or cannot be locked.'); return 2
    log=tasks=None; marker=root/'.running'; clean=False; result=1
    try:
        paths=Paths(root).prepare(); settings=Settings(root); log=Diagnostics(root/'logs',settings.values['log_mode']); tasks=Tasks(log); events=Events(log); health=Health(log,tasks)
        if marker.exists():log.error('Recovery','UNCLEAN_SHUTDOWN','Previous session did not finish cleanly')
        atomic_text(marker,log.session+'\n'); log.normal('Core','STARTUP','Application startup',force=True)
        def unhandled(typ,exc,tb):
            log.crash(exc); app.exit(1)
        previous_hook=sys.excepthook; sys.excepthook=unhandled
        try:
            window=Window(paths,settings,log,tasks,events,health); window.show_restored()
            if args.smoke_test:
                def smoke():
                    window.navigate('Settings'); window.navigate('Data Manager'); window.navigate('Overview'); window.refresh(); log.normal('Core','SMOKE_READY','Window constructed and navigation exercised',force=True); window.close()
                QTimer.singleShot(500,smoke)
            result=app.exec(); clean=result==0
        finally:sys.excepthook=previous_hook
    except Exception as e:
        if log:log.crash(e)
        QMessageBox.critical(None,'Quartermaster startup failed',str(e))
    finally:
        if tasks and not tasks.close():
            clean=False; log.error('Tasks','SHUTDOWN_TIMEOUT','A task did not stop cooperatively')
        if log:
            log.normal('Core','SHUTDOWN','Application shutdown',force=True)
            clean=log.close() and clean
        if clean:marker.unlink(missing_ok=True)
        lock.unlock()
    return result

if __name__=='__main__':sys.exit(main())
