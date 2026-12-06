from __future__ import annotations
import argparse
from pathlib import Path
import sys
import time
from .core.foundation import Paths,Settings,Tasks,Events,default_root,atomic_text
from .core.diagnostics import Diagnostics
from .core.health import Health
from .core.modules import ModuleStore,Runtime
from .core.database import DataServices
from .core.backups import apply_pending,startup_record
from .core import updater


def main(argv=None):
    started=time.monotonic()
    from PySide6.QtWidgets import QApplication,QMessageBox,QProgressDialog
    from PySide6.QtCore import QLockFile,QTimer,Qt
    from .ui.window import Window
    parser=argparse.ArgumentParser(); parser.add_argument('--root',type=Path,default=default_root()); parser.add_argument('--smoke-test',action='store_true',help='Launch and close for isolated build verification'); parser.add_argument('--safe-modules',action='store_true',help='Start with external modules disabled'); parser.add_argument('--update-helper');parser.add_argument('--update-health');parser.add_argument('--recover-update',action='store_true'); args=parser.parse_args(argv)
    if args.update_helper:return updater.helper(args.root,args.update_helper,args.recover_update)
    if args.smoke_test and (args.root.exists() or '--root' not in (argv if argv is not None else sys.argv[1:])):return 2
    app=QApplication([]); app.setApplicationName('WoTQuartermaster Alpha')
    root=args.root.resolve(); root.mkdir(parents=True,exist_ok=True)
    try:
        if (root/'updates').exists() and not updater.startup_gate(root,args.update_health):return 0
    except Exception as e:
        if args.smoke_test:raise
        QMessageBox.critical(None,'Update recovery required',str(e));return 2
    if (root/'.instance.lock').is_symlink():return 2
    lock=QLockFile(str(root/'.instance.lock'))
    if not lock.tryLock(0):
        if not args.smoke_test:QMessageBox.information(None,'WoTQuartermaster','This installation is already running or cannot be locked.')
        return 2
    log=tasks=runtime=None; marker=root/'.running'; clean=False; result=1
    try:
        paths=Paths(root).prepare(); recovery_messages=[];progress=None
        if (root/'backups'/'.restore').exists():
            progress=QProgressDialog('Checking pending restoration…','',0,0)
            progress.setWindowTitle('Quartermaster — restoring backup');progress.setCancelButton(None)
            progress.setWindowModality(Qt.WindowModality.ApplicationModal);progress.setMinimumDuration(0)
            progress.setWindowFlag(Qt.WindowType.WindowCloseButtonHint,False);progress.show();app.processEvents()
        def recovery_progress(message):
            recovery_messages.append(message)
            if progress:
                progress.setLabelText(message);progress.repaint();app.processEvents()
        try:restored=apply_pending(root,recovery_progress)
        except Exception as exc:
            startup_record(root/'backups','RESTORE_STARTUP_FAILED',str(exc));raise
        finally:
            if progress:progress.close()
        settings=Settings(root); log=Diagnostics(root/'logs',settings.values['log_mode']); tasks=Tasks(log); events=Events(log); health=Health(log,tasks)
        for message in recovery_messages:log.debug('Recovery','RESTORE_PROGRESS',message)
        if restored:log.record('Normal' if restored=='restored' else 'Error','Recovery','RESTORE_'+restored.replace('-','_').upper(),'Pending restore '+restored)
        unclean=marker.exists()
        if unclean:log.error('Recovery','UNCLEAN_SHUTDOWN','Previous session did not finish cleanly')
        atomic_text(marker,log.session+'\n'); log.normal('Core','STARTUP','Application startup',force=True)
        phase_started=time.monotonic()
        runtime=Runtime(ModuleStore(root),log,tasks,events,allow_third_party=settings.flag('third_party_modules'),safe=unclean or restored in ('abandoned','rolled-back') or args.safe_modules or settings.flag('safe_modules'))
        runtime.settings=settings
        runtime.data=DataServices(root,log)
        runtime.load()
        log.debug('Performance','STARTUP_SERVICES','Database and module service construction',duration_ms=round((time.monotonic()-phase_started)*1000,1))
        def unhandled(typ,exc,tb):
            log.crash(exc); app.exit(1)
        previous_hook=sys.excepthook; sys.excepthook=unhandled
        try:
            phase_started=time.monotonic()
            window=Window(paths,settings,log,tasks,events,health,runtime,update_health_pending=bool(args.update_health)); window.update_auto_enabled=not (args.smoke_test or args.update_health); window.show_restored()
            log.debug('Performance','STARTUP_WINDOW','Window construction and display request',duration_ms=round((time.monotonic()-phase_started)*1000,1))
            QTimer.singleShot(0,lambda:log.debug('Performance','STARTUP_EVENT_LOOP','First event-loop dispatch',duration_ms=round((time.monotonic()-started)*1000,1)))
            if args.update_health:
                window.setEnabled(False)
                def update_health():
                    if window.db_job is not None or window.backup_job is not None or not window.backup_scanned:
                        QTimer.singleShot(100,update_health);return
                    try:
                        if runtime.active('garage') and 'Garage' in runtime.pages:window.ensure_module_page('Garage')
                        if runtime.active('crew') and 'Crew' in runtime.pages:window.ensure_module_page('Crew')
                        if runtime.active('inventory') and 'Depot' in runtime.pages:window.ensure_module_page('Depot')
                        if runtime.active('research') and 'Research' in runtime.pages:window.ensure_module_page('Research')
                        if runtime.active('playstyles') and 'Playstyles' in runtime.pages:window.ensure_module_page('Playstyles')
                        if runtime.active('battle_performance') and 'Performance' in runtime.pages:window.ensure_module_page('Performance')
                        updater.confirm_health(root,args.update_health,window)
                    except Exception as e:log.error('Updater','HEALTH_FAILED','Update health failed',exception=e);app.exit(1);return
                    def committed():
                        state=updater.phase(updater.transaction(root,args.update_health))
                        if state=='committed':window.update_health_pending=False;window.update_auto_enabled=True;window.update_next=__import__('time').monotonic()+3600;window.setEnabled(True);window.navigate('Updates');window.update_status.setText('Update installed and verified.');log.normal('Updater','HEALTH_CONFIRMED','Update successful')
                        elif state in ('rolled-back','abandoned'):app.exit(1)
                        else:
                            guard=QLockFile(str(root/'updates'/'.update.lock'))
                            if guard.tryLock(0):guard.unlock();app.exit(1);return
                            QTimer.singleShot(200,committed)
                    committed()
                QTimer.singleShot(500,update_health)
            if restored and not args.smoke_test:QTimer.singleShot(0,lambda:window.notify_restore_result(restored))
            if args.smoke_test:
                def finish_smoke():
                    # Navigation can schedule staging maintenance. The normal
                    # close guard correctly refuses while an updater job is
                    # present; retry after polling instead of stranding CI.
                    if window.db_job is not None or window.backup_job is not None or window.update_job is not None or window.connector_installing:
                        QTimer.singleShot(100,finish_smoke);return
                    if not window.close():QTimer.singleShot(100,finish_smoke)
                def smoke():
                    if window.db_job is not None or window.backup_job is not None or not window.backup_scanned:
                        QTimer.singleShot(100,smoke); return
                    window.navigate('General Settings'); window.navigate('Settings'); window.navigate('Modules'); window.navigate('Updates'); window.navigate('Data Manager'); window.navigate('Overview'); window.refresh(); log.normal('Core','SMOKE_READY','Window constructed and navigation exercised',force=True)
                    finish_smoke()
                QTimer.singleShot(500,smoke)
            result=app.exec(); clean=result==0
        finally:sys.excepthook=previous_hook
    except Exception as e:
        if log:log.crash(e)
        if args.smoke_test:raise
        if not args.update_health:QMessageBox.critical(None,'Quartermaster startup failed',str(e))
    finally:
        phase_started=time.monotonic()
        if runtime:runtime.begin_shutdown()
        drained=tasks is None or tasks.close()
        if log:log.debug('Performance','SHUTDOWN_DRAIN','Cooperative task drain',duration_ms=round((time.monotonic()-phase_started)*1000,1))
        if not drained:
            clean=False; log.error('Tasks','SHUTDOWN_TIMEOUT','A task did not stop cooperatively; module stop hooks deferred to recovery')
        phase_started=time.monotonic()
        if runtime and drained and not runtime.shutdown():clean=False
        if log:
            log.debug('Performance','SHUTDOWN_MODULES','Module shutdown',duration_ms=round((time.monotonic()-phase_started)*1000,1))
            log.normal('Core','SHUTDOWN','Application shutdown',force=True)
            clean=log.close() and clean
        if clean:marker.unlink(missing_ok=True)
        lock.unlock()
    return result

if __name__=='__main__':sys.exit(main())
