from __future__ import annotations
from pathlib import Path
import sys
from datetime import date
from queue import Full
from PySide6.QtCore import Qt, QTimer, QByteArray
from PySide6.QtGui import QDesktopServices
from PySide6.QtCore import QUrl
from PySide6.QtWidgets import (QMainWindow,QWidget,QVBoxLayout,QHBoxLayout,QLabel,QPushButton,QStackedWidget,QButtonGroup,QScrollArea,QFrame,QLineEdit,QCheckBox,QComboBox,QFileDialog,QMessageBox,QPlainTextEdit,QDialog,QDialogButtonBox,QInputDialog,QApplication)
from ..core.foundation import VERSION,MODES,detect_game,game_candidate,atomic_text

GROUPS=(('',('Overview','General Settings')),('PLAYER',('Garage','Crew','Depot','Research')),('ADVISORS',('Playstyles','Performance','Finance','Progression','Configuration','Tactics')),('BATTLE',('Map atlas','Battle')),('SYSTEM',('Data Manager','Settings','Updates')))
MILESTONES={'General Settings':'A-v0.1.2 / A-v0.2.x','Garage':'A-v0.3.x','Crew':'A-v0.3.x','Depot':'A-v0.3.x','Research':'A-v0.3.x','Playstyles':'Separate design review','Performance':'A-v0.4.x','Finance':'A-v0.5.x','Progression':'A-v0.6.x','Configuration':'A-v0.7.x','Tactics':'A-v0.8.x','Map atlas':'A-v0.8.x','Battle':'A-v0.8.x','Updates':'A-v0.1.4'}
STYLE='''QWidget {background:#191c20;color:#e2e5e8;font-size:13px;} QFrame#header,QFrame#sidebar {background:#25292d;} QLabel#heading {font-size:20px;font-weight:600;} QLabel#muted {color:#a7afb7;} QPushButton {background:#30363c;border:1px solid #424951;border-radius:4px;padding:6px 10px;} QPushButton:checked {background:#52533e;color:#fff1be;} QPushButton:hover {background:#3e454c;} QPushButton:disabled {color:#767c83;} QLineEdit,QComboBox,QPlainTextEdit {background:#111417;border:1px solid #49515a;border-radius:3px;padding:4px;}'''

def label(text, name=None):
    l=QLabel(text); l.setWordWrap(True)
    if name:l.setObjectName(name)
    return l

class Window(QMainWindow):
    def __init__(self, paths, settings, log, tasks, events, health):
        super().__init__(); self.paths,self.settings,self.log,self.tasks,self.events,self.health=paths,settings,log,tasks,events,health
        self.setWindowTitle('WoTQuartermaster · '+VERSION); self.resize(1160,760); self.setMinimumSize(720,480); self.setStyleSheet(STYLE)
        # This is a user-launched main window. On Windows, WA_ShowWithoutActivating
        # overrides SW_SHOWMAXIMIZED with SW_SHOWNOACTIVATE in Qt's show_sys().
        # Background refreshes must never raise or activate this window.
        root=QWidget(); self.setCentralWidget(root); layout=QVBoxLayout(root); layout.setContentsMargins(0,0,0,0); layout.setSpacing(0)
        header=QFrame(); header.setObjectName('header'); h=QHBoxLayout(header); h.addWidget(label('WoTQuartermaster','heading')); h.addWidget(label(VERSION,'muted')); h.addStretch(); h.addWidget(label('Connector not installed','muted')); layout.addWidget(header)
        body=QHBoxLayout(); layout.addLayout(body,1); scroll=QScrollArea(); scroll.setWidgetResizable(True); scroll.setFixedWidth(172); sidebar=QFrame(); sidebar.setObjectName('sidebar'); sl=QVBoxLayout(sidebar); self.nav={}; self.pages={}; self.group=QButtonGroup(self); self.group.setExclusive(True)
        self.stack=QStackedWidget(); body.addWidget(scroll); body.addWidget(self.stack,1); scroll.setWidget(sidebar)
        for group,names in GROUPS:
            if group:sl.addWidget(label(group,'muted'))
            for name in names:
                b=QPushButton(name); b.setCheckable(True); self.group.addButton(b); sl.addWidget(b); self.nav[name]=b; b.clicked.connect(lambda _,n=name:self.navigate(n))
                page=QWidget(); pl=QVBoxLayout(page); pl.setContentsMargins(20,16,20,16); pl.addWidget(label(name,'heading')); self.pages[name]=page; self.stack.addWidget(page)
                if name=='Overview': self.overview(pl)
                elif name=='Settings': self.app_settings(pl)
                elif name=='Data Manager': self.diagnostics(pl)
                else: pl.addWidget(label('Unavailable — planned for '+MILESTONES[name],'muted')); pl.addStretch()
        sl.addStretch(); layout.addWidget(label('ALPHA · Local data only','muted')); self.navigate('Overview'); self.restore_window()
        self.latency=QTimer(self); self.latency.setTimerType(Qt.TimerType.PreciseTimer); self.latency.timeout.connect(health.tick); self.latency.start(100)
        self.timer=QTimer(self); self.timer.timeout.connect(self.refresh); self.timer.start(2000)
        if not settings.values['game_path']:
            self.detection=tasks.submit('game-detection',lambda cancel:None if cancel.is_set() else detect_game())
        else:self.detection=None
        self.refresh()
        for warning in settings.warnings: self.statusBar().showMessage(warning); log.error('Core','SETTINGS_INVALID',warning)
    def navigate(self,name):
        self.stack.setCurrentWidget(self.pages[name]); self.nav[name].setChecked(True); self.log.debug('UI','NAVIGATION',name)
        if name=='Data Manager': self.refresh_logs()
    def overview(self,l):
        l.addWidget(label('No account connected','heading')); l.addWidget(label('Credits —    Free XP —    Gold —    Bonds —','muted')); l.addWidget(label('Next action: Application setup. Advisor functionality not installed.'))
        l.addWidget(label('Application health','heading')); self.health_label=label('Measuring…'); l.addWidget(self.health_label)
        l.addWidget(label('Modules: not installed\nDatabase: not initialised\nConnector: not installed\nBackups: not available','muted'))
        b=QPushButton('Open diagnostics'); b.clicked.connect(lambda:self.navigate('Data Manager')); l.addWidget(b); l.addStretch()
    def app_settings(self,l):
        l.addWidget(label('World of Tanks installation (optional)')); row=QHBoxLayout(); self.game=QLineEdit(self.settings.values['game_path']); row.addWidget(self.game); browse=QPushButton('Browse…'); row.addWidget(browse); browse.clicked.connect(self.browse); l.addLayout(row)
        self.checks={}
        for key,title,available in [('remember_window','Remember window size and position',True),('always_on_top','Always on top',True),('auto_switch','Follow game state (A-v0.2.x)',False),('follow_vehicle','Follow selected vehicle (A-v0.2.x)',False),('update_checks','Automatic update checks (A-v0.1.4)',False),('third_party_modules','Third-party modules (A-v0.1.1)',False)]:
            c=QCheckBox(title); c.setChecked(self.settings.flag(key)); c.setEnabled(available); self.checks[key]=c; l.addWidget(c)
        l.addWidget(label('Logging mode')); self.mode=QComboBox(); self.mode.addItems(MODES); self.mode.setCurrentText(self.log.mode); self.mode.currentTextChanged.connect(self.change_mode); l.addWidget(self.mode)
        save=QPushButton('Save application settings'); save.clicked.connect(self.save_settings); l.addWidget(save); l.addStretch()
    def browse(self):
        p=QFileDialog.getExistingDirectory(self,'Select World of Tanks installation',self.game.text());
        if p:self.game.setText(p)
    def change_mode(self,mode):
        try:
            if mode!='Trace': self.settings.update(log_mode=mode)
            self.log.set_mode(mode); self.statusBar().showMessage('Logging mode: '+mode,3000)
        except (OSError,ValueError) as e:self.log.error('Core','SETTINGS_SAVE_FAILED','Could not save log mode',exception=e); QMessageBox.warning(self,'Settings not saved',str(e))
    def save_settings(self):
        p=self.game.text().strip()
        if p and game_candidate(p) is None: QMessageBox.warning(self,'Game folder','Select a folder containing WorldOfTanks.exe and version.xml, or leave empty.'); return
        try:
            self.settings.update(game_path=p,**{k:'yes' if v.isChecked() else 'no' for k,v in self.checks.items() if v.isEnabled()}); self.log.normal('Core','SETTINGS_SAVED','Application settings saved'); self.events.emit('settings_changed',None); self.apply_topmost(); self.statusBar().showMessage('Settings saved',3000)
        except (OSError,ValueError) as e:self.log.error('Core','SETTINGS_SAVE_FAILED','Settings not saved',exception=e); QMessageBox.warning(self,'Settings not saved',str(e))
    def diagnostics(self,l):
        l.addWidget(label('Diagnostics · local log viewer','muted'))
        self.history_job=None; self.clear_job=None; self.historical=False; self.history_records=[]; self.rendered_logs=None
        row=QHBoxLayout(); self.filter=QComboBox(); self.filter.addItems(['All',*MODES]); row.addWidget(self.filter)
        self.search=QLineEdit(); self.search.setPlaceholderText('Search event or message…'); row.addWidget(self.search)
        self.pause=QCheckBox('Pause live view'); row.addWidget(self.pause); l.addLayout(row)
        filters=QHBoxLayout()
        self.component=QLineEdit(); self.component.setPlaceholderText('Component (exact)'); filters.addWidget(self.component)
        self.session_filter=QLineEdit(); self.session_filter.setPlaceholderText('Session ID prefix'); filters.addWidget(self.session_filter)
        self.date_start=QLineEdit(); self.date_start.setPlaceholderText('From YYYY-MM-DD'); filters.addWidget(self.date_start)
        self.date_end=QLineEdit(); self.date_end.setPlaceholderText('To YYYY-MM-DD'); filters.addWidget(self.date_end); l.addLayout(filters)
        row=QHBoxLayout(); self.history_button=QPushButton('Search retained logs'); self.history_button.clicked.connect(self.search_history); row.addWidget(self.history_button)
        live=QPushButton('Return to live'); live.clicked.connect(self.live_logs); row.addWidget(live)
        self.clear_button=QPushButton('Clear routine logs'); self.clear_button.clicked.connect(self.clear_logs); row.addWidget(self.clear_button); l.addLayout(row)
        self.log_status=label('Current session · latest 1,000 matching entries','muted'); l.addWidget(self.log_status)
        self.view=QPlainTextEdit(); self.view.setReadOnly(True); self.view.setMaximumBlockCount(4000); l.addWidget(self.view,1)
        row=QHBoxLayout()
        for title,fn in [('Record Problem',self.problem),('Export Diagnostic Report',self.export),('Open log folder',lambda:QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.log.root)))),('Refresh',lambda:self.refresh_logs(force=True))]:
            b=QPushButton(title); b.clicked.connect(fn); row.addWidget(b)
        l.addLayout(row)
    def log_filters(self):
        start,end=self.date_start.text().strip(),self.date_end.text().strip()
        try:
            if start: start=date.fromisoformat(start).isoformat()
            if end: end=date.fromisoformat(end).isoformat()
            if start and end and start>end:raise ValueError('Invalid range')
        except ValueError: raise ValueError('Enter a valid UTC date range (YYYY-MM-DD).')
        return dict(level=self.filter.currentText(),component=self.component.text().strip(),session=self.session_filter.text().strip(),start=start,end=end,query=self.search.text().strip())
    def search_history(self):
        if self.history_job is not None or self.clear_job is not None:return
        try:
            filters=self.log_filters()
            self.history_job=self.tasks.submit('log-history',lambda cancel:self.log.read_history(cancel=cancel,**filters),priority=20)
            self.historical=True; self.history_button.setEnabled(False); self.clear_button.setEnabled(False); self.log_status.setText('Searching retained logs…')
        except (ValueError,RuntimeError,Full) as e:self.log_status.setText(str(e))
    def live_logs(self):
        if self.history_job is not None:self.tasks.cancel('log-history')
        self.historical=False; self.history_records=[]; self.rendered_logs=None; self.refresh_logs(force=True)
    def clear_logs(self):
        if self.history_job is not None or self.clear_job is not None:return
        if QMessageBox.question(self,'Clear routine logs','Delete the active and archived routine logs? Crash reports, exported reports and other application data will be retained.')!=QMessageBox.StandardButton.Yes:return
        try:
            self.clear_job=self.log.clear_routine(); self.clear_button.setEnabled(False); self.history_button.setEnabled(False); self.log_status.setText('Clearing routine logs…')
        except (RuntimeError,Full) as e:QMessageBox.warning(self,'Clear unavailable',str(e) or 'Logging queue busy; retry later.')
    def poll_log_jobs(self):
        if self.history_job is not None and self.history_job.done():
            try:
                records=self.history_job.result()
                if self.historical:self.history_records=records; self.refresh_logs(force=True)
            except Exception as e:
                if self.historical:self.log_status.setText('History search failed; see Debug log.'); self.log.error('UI','LOG_HISTORY_FAILED','History search failed',exception=e)
            self.history_job=None; self.history_button.setEnabled(True); self.clear_button.setEnabled(True)
        if self.clear_job is not None and self.clear_job.done():
            try:self.clear_job.result(); self.live_logs(); self.statusBar().showMessage('Routine logs cleared',4000)
            except Exception:QMessageBox.warning(self,'Clear incomplete','Some logs could not be cleared. See diagnostics.')
            self.clear_job=None; self.history_button.setEnabled(True); self.clear_button.setEnabled(True)
    def refresh_logs(self,*_,force=False):
        if not hasattr(self,'view') or (self.pause.isChecked() and not force):return
        if self.clear_job is not None and not self.clear_job.done():return
        if self.historical:
            if self.history_job is not None and not self.history_job.done():return
            records=self.history_records
            self.log_status.setText(f'Retained history · {len(records)} latest matching entries (maximum 1,000); search again to change filters')
        else:
            try:filters=self.log_filters()
            except ValueError as e:self.log_status.setText(str(e));return
            records=[r for r in self.log.records() if self.log.matches(r,**filters)][-1000:]
            self.log_status.setText(f'Current session · {len(records)} latest matching entries (maximum 1,000)')
        lines=[]
        for r in records:
            lines.append(' | '.join(str(r.get(k,'')) for k in ('time','level','component','session','event','operation','message','exception'))[:2000])
        text='\n'.join(lines)
        if text!=self.rendered_logs:
            sb=self.view.verticalScrollBar(); at_end=sb.value()>=sb.maximum()-2; previous=sb.value(); self.view.setPlainText(text); self.rendered_logs=text; sb.setValue(sb.maximum() if at_end else previous)
    def problem(self):
        desc,ok=QInputDialog.getText(self,'Record Problem','Optional description (avoid personal information):')
        if ok:
            try:self.log.problem(desc); self.statusBar().showMessage('Problem marker and report saved',4000); self.refresh_logs()
            except OSError as e:self.log.error('Core','REPORT_FAILED','Problem report failed',exception=e); QMessageBox.warning(self,'Report failed',str(e))
    def export(self):
        dialog=QDialog(self); dialog.setWindowTitle('Preview diagnostic report'); dialog.resize(760,540); l=QVBoxLayout(dialog); preview=QPlainTextEdit(self.log.report(records=self.history_records if self.historical else None,health=self.health.latest)); preview.setReadOnly(True); l.addWidget(label('Review the local report before sharing.')); l.addWidget(preview); buttons=QDialogButtonBox(QDialogButtonBox.StandardButton.Save|QDialogButtonBox.StandardButton.Cancel); buttons.accepted.connect(dialog.accept); buttons.rejected.connect(dialog.reject); l.addWidget(buttons)
        if dialog.exec()==QDialog.DialogCode.Accepted:
            path,_=QFileDialog.getSaveFileName(self,'Save diagnostic report',str(self.log.root/'reports'/'diagnostic.txt'),'Text files (*.txt)')
            if path:
                try:atomic_text(Path(path),preview.toPlainText()); self.statusBar().showMessage('Report saved',3000)
                except OSError as e:self.log.error('Core','REPORT_FAILED','Report export failed',exception=e); QMessageBox.warning(self,'Report failed',str(e))
    def refresh(self):
        self.log.expire_trace(); self.poll_log_jobs()
        if self.mode.currentText()!=self.log.mode:
            self.mode.blockSignals(True); self.mode.setCurrentText(self.log.mode); self.mode.blockSignals(False)
        if self.detection is not None and self.detection.done():
            try:
                p=self.detection.result()
                if p and not self.game.text():self.game.setText(str(p)); self.settings.update(game_path=str(p)); self.log.normal('Core','GAME_DETECTED','Game candidate found')
            except Exception as e:self.log.error('Core','GAME_DETECTION_FAILED','Game detection failed',exception=e)
            self.detection=None
        d=self.health.sample(); cpu='Unavailable' if d['cpu_percent'] is None else f"{d['cpu_percent']}%"; ram='Unavailable' if d['ram_mib'] is None else f"{d['ram_mib']} MiB"
        delay='Measuring…' if d['ui_delay_ms'] is None else f"{d['ui_delay_ms']} ms"
        self.health_label.setText(f"Core running · Logging {d['logging']}\nCPU {cpu}    RAM {ram}    UI delay {delay}\nBackground tasks: {d['tasks']}")
        if self.stack.currentWidget()==self.pages['Data Manager']:self.refresh_logs()
    def apply_topmost(self):
        flag=Qt.WindowType.WindowStaysOnTopHint
        desired=self.settings.flag('always_on_top')
        if bool(self.windowFlags() & flag)==desired:return
        state=self.windowState()
        self.setWindowFlag(flag,desired)
        self.setWindowState(state)
        self.show()
    def restore_window(self):
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint,self.settings.flag('always_on_top'))
        restored=False
        if self.settings.flag('remember_window'):
            geometry=self.settings.values['geometry']
            if geometry:restored=self.restoreGeometry(QByteArray.fromBase64(geometry.encode('ascii',errors='ignore')))
            if not any(self.frameGeometry().intersects(s.availableGeometry()) for s in QApplication.screens()): self.move(QApplication.primaryScreen().availableGeometry().topLeft())
        self.log.debug('UI','WINDOW_GEOMETRY_RESTORED',f'Geometry restored={restored}')
    def native_maximized(self):
        # Qt's requested state is not proof of the native window placement.
        if sys.platform != 'win32' or QApplication.platformName().lower() != 'windows':return None
        try:
            import ctypes
            from ctypes import wintypes
            is_zoomed=ctypes.windll.user32.IsZoomed
            is_zoomed.argtypes=[wintypes.HWND]; is_zoomed.restype=wintypes.BOOL
            return bool(is_zoomed(int(self.winId())))
        except (OSError,AttributeError,ValueError):return None
    def log_window_state(self,event,requested=None):
        screen=self.screen(); frame=self.frameGeometry(); available=screen.availableGeometry() if screen else None
        rect=lambda r: (r.x(),r.y(),r.width(),r.height()) if r is not None else None
        self.log.debug('UI',event,f'Requested maximized={requested}; Qt maximized={self.isMaximized()}; Windows maximized={self.native_maximized()}; frame={rect(frame)}; screen={rect(available)}')
    def show_restored(self):
        maximized=self.settings.flag('remember_window') and self.settings.flag('maximized')
        if maximized:self.showMaximized()
        else:self.showNormal()
        QTimer.singleShot(0,self,lambda:self.log_window_state('WINDOW_STATE_RESTORED',maximized))
        QTimer.singleShot(500,self,lambda:self.log_window_state('WINDOW_STATE_SETTLED',maximized) if self.isVisible() else None)
    def closeEvent(self,event):
        try:
            if self.settings.flag('remember_window'):
                maximized=bool(self.windowState() & Qt.WindowState.WindowMaximized)
                self.settings.update(geometry=bytes(self.saveGeometry().toBase64()).decode('ascii'),maximized='yes' if maximized else 'no')
                self.log_window_state('WINDOW_STATE_SAVED',maximized)
        except (OSError,ValueError) as e:self.log.error('Core','WINDOW_SAVE_FAILED','Window settings not saved',exception=e)
        self.timer.stop(); self.latency.stop(); event.accept()
